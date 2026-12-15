"""`radar score`: rules first, then the cheap LLM in batches (or rules-only in free mode)."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from radar.config import Profile, Settings, SourceConfig
from radar.db import now_iso
from radar.llm_cost import estimate_cost
from radar.scoring.rules import rule_score

BATCH_SIZE = 20
STALE_DAYS = 10            # older items are never sent to the LLM
DEFAULT_MAX_LLM_ITEMS = 300  # hard cap per run (cost guardrail)

GROUP_CATEGORY = {"lab_blog": "product_launch", "newsletter": "opinion", "youtube": "product_launch",
                  "engineering": "tooling_dev", "news": "product_launch"}


@dataclass
class ScoreReport:
    considered: int = 0
    filtered: int = 0
    stale: int = 0
    llm_scored: int = 0
    rules_only: int = 0
    llm_failed: int = 0
    deferred: int = 0
    usage_summary: str = ""
    cost_usd: float = 0.0


def recent_feedback(conn: sqlite3.Connection, limit: int = 30) -> list[dict]:
    rows = conn.execute(
        """SELECT f.rating, i.title, i.source FROM feedback f JOIN items i ON i.id = f.item_id
           ORDER BY f.created_at DESC, f.id DESC LIMIT ?""", (limit,)).fetchall()
    return [dict(r) for r in rows]


def _pending(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        """SELECT i.*, (SELECT COUNT(*) FROM item_sources s WHERE s.item_id = i.id) AS n_sources
           FROM items i WHERE score_status = 'pending' ORDER BY COALESCE(published_at, fetched_at) DESC"""
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["engagement"] = json.loads(d["engagement"])
        d["tags"] = json.loads(d["tags"])
        out.append(d)
    return out


def _is_stale(row: dict) -> bool:
    ts = row.get("published_at") or row.get("fetched_at")
    return bool(ts) and datetime.fromisoformat(ts) < datetime.now(UTC) - timedelta(days=STALE_DAYS)


def _set(conn: sqlite3.Connection, item_id: int, *, status: str, rule: float, score: int | None,
         reason: str | None, category: str | None) -> None:
    conn.execute(
        """UPDATE items SET score_status=?, rule_score=?, relevance_score=?, relevance_reason=?,
               category=?, scored_at=? WHERE id=?""",
        (status, rule, score, reason, category, now_iso(), item_id),
    )


def run_score(
    conn: sqlite3.Connection,
    settings: Settings,
    profile: Profile,
    sources: list[SourceConfig],
    *,
    dry_run: bool = False,
    max_llm_items: int = DEFAULT_MAX_LLM_ITEMS,
    use_llm: bool | None = None,
    scorer=None,  # noqa: ANN001 - injectable LLMScorer for tests
) -> ScoreReport:
    use_llm = settings.anthropic_enabled if use_llm is None else use_llm
    by_id = {s.id: s for s in sources}
    rep = ScoreReport()
    candidates: list[tuple[dict, object]] = []

    for row in _pending(conn):
        rep.considered += 1
        cfg = by_id.get(row["source"])
        text = " ".join(filter(None, [row.get("summary_raw"), row.get("content_excerpt")]))[:3000]
        res = rule_score(title=row["title"], text=text, engagement=row["engagement"], tags=row["tags"],
                         source_cfg=cfg, n_sources=row["n_sources"], profile=profile)
        if _is_stale(row):
            rep.stale += 1
            if not dry_run:
                _set(conn, row["id"], status="filtered", rule=res.score, score=int(res.score),
                     reason="older than scoring window", category=res.category_hint)
            continue
        if not res.passes:
            rep.filtered += 1
            if not dry_run:
                _set(conn, row["id"], status="filtered", rule=res.score, score=int(res.score),
                     reason="; ".join(res.reasons) or "no profile match", category=res.category_hint)
            continue
        candidates.append((row, res))

    # Highest rule score first, so the cap drops the least promising items.
    candidates.sort(key=lambda c: c[1].score, reverse=True)

    if not use_llm:
        for row, res in candidates:
            rep.rules_only += 1
            if not dry_run:
                group = by_id[row["source"]].params.get("group") if row["source"] in by_id else None
                cat = res.category_hint or GROUP_CATEGORY.get(group, "opinion")
                _set(conn, row["id"], status="rules_only", rule=res.score, score=int(res.score),
                     reason="Rules: " + ("; ".join(res.reasons) or "primary source"), category=cat)
        if not dry_run:
            conn.commit()
        if dry_run:
            print(f"[dry-run] free mode: {len(candidates)} items would be rules-scored; no LLM calls.")
        return rep

    send, rep.deferred = candidates[:max_llm_items], max(0, len(candidates) - max_llm_items)
    batches = [send[i:i + BATCH_SIZE] for i in range(0, len(send), BATCH_SIZE)]

    if scorer is None:
        from radar.scoring.llm import LLMScorer
        scorer = LLMScorer(settings.score_model, profile, recent_feedback(conn))

    if dry_run:
        system, _ = scorer.request_preview([])
        est_in = sum(len(system) // 4 + len(scorer.request_preview([r for r, _ in b])[1]) // 4 for b in batches)
        est_out = len(send) * 70
        print(f"[dry-run] {len(send)} items in {len(batches)} batches to {settings.score_model} "
              f"(deferred by cap: {rep.deferred}). Est. ~{est_in:,} in / ~{est_out:,} out tokens "
              f"= ~${estimate_cost(settings.score_model, est_in, est_out):.4f}")
        for row, res in send[:40]:
            print(f"  rule={res.score:>5}  [{row['source']}] {row['title'][:90]}")
        if len(send) > 40:
            print(f"  … and {len(send) - 40} more")
        if batches:
            print("\n--- first batch payload (truncated) ---\n" + scorer.request_preview([r for r, _ in batches[0]])[1][:1500])
        return rep

    for batch in batches:
        results = scorer.score([r for r, _ in batch])
        for row, res in batch:
            s = results.get(row["id"])
            if s is None:
                rep.llm_failed += 1  # stays pending; retried next run
                continue
            rep.llm_scored += 1
            _set(conn, row["id"], status="llm", rule=res.score, score=s.relevance_score,
                 reason=s.relevance_reason, category=s.category)
        conn.commit()

    scorer.usage.record(conn, "score")
    rep.usage_summary = scorer.usage.summary()
    rep.cost_usd = scorer.usage.cost_usd
    return rep
