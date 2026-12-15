"""Call every configured source once and report status, item count and one sample.

    uv run python scripts/smoke_test_sources.py            # all sources (incl. disabled ones with a URL)
    uv run python scripts/smoke_test_sources.py hn_top arxiv
    uv run python scripts/smoke_test_sources.py --record   # also save raw responses to tests/fixtures/recorded/

Queries are capped (2 per keyword-driven source) to stay polite. Exit code 1 if any enabled source fails.
"""

from __future__ import annotations

import argparse
import asyncio
import re
import sys
import time
from pathlib import Path

from radar.config import PROJECT_ROOT, Profile, SourceConfig, load_profile, load_settings, load_sources
from radar.http import Http, Response
from radar.sources import build_source
from radar.sources.base import BufferedCache, SourceContext

RECORD_DIR = PROJECT_ROOT / "tests" / "fixtures" / "recorded"


class RecordingHttp(Http):
    def __init__(self, *a, record: bool, **kw) -> None:  # noqa: ANN002, ANN003
        super().__init__(*a, **kw)
        self.record = record
        self.current: str = ""
        self.saved: dict[str, int] = {}

    async def get(self, url: str, **kw) -> Response:  # noqa: ANN003
        resp = await super().get(url, **kw)
        if self.record and resp.text:
            n = self.saved.get(self.current, 0)
            if n < 2:  # first two responses per source are plenty for fixtures
                ext = "json" if resp.text.lstrip()[:1] in "[{" else "xml"
                RECORD_DIR.mkdir(parents=True, exist_ok=True)
                (RECORD_DIR / f"{self.current}_{n}.{ext}").write_text(resp.text, encoding="utf-8")
                self.saved[self.current] = n + 1
        return resp


def smoke_profile(p: Profile) -> Profile:
    """Cap query fan-out for the smoke test; fall back to sample values if the profile is empty."""
    q = p.model_copy(deep=True)
    q.keywords.high = []
    q.keywords.medium = (p.keywords.high + p.keywords.medium)[:2] or ["LLM", "agents"]
    q.competitors = []
    q.companies_to_watch = (p.competitors + p.companies_to_watch)[:2] or ["OpenAI", "Anthropic"]
    q.github_repos_to_watch = p.github_repos_to_watch[:1]
    return q


def short(s: str | None, n: int = 90) -> str:
    s = re.sub(r"\s+", " ", s or "")
    return s if len(s) <= n else s[: n - 1] + "…"


async def run_one(http: RecordingHttp, cfg: SourceConfig, profile: Profile) -> dict:
    t0 = time.monotonic()
    row = {"id": cfg.id, "type": cfg.type, "enabled": cfg.enabled}
    if cfg.type == "rss" and not cfg.params.get("url"):
        row.update(status="NO FEED", detail="no URL configured (no official feed)")
        return row
    src = build_source(cfg, profile)
    ctx = SourceContext(http, http.limiter(cfg.id, cfg.rate_per_sec), BufferedCache(None))
    http.current = cfg.id
    try:
        res = await src.fetch(ctx, since=None)
    except Exception as e:  # report, never crash the smoke test
        row.update(status="FAIL", detail=f"{type(e).__name__}: {short(str(e), 160)}",
                   secs=time.monotonic() - t0, requests=ctx.requests)
        return row
    row.update(status="OK", secs=time.monotonic() - t0, requests=ctx.requests)
    if res.warnings:
        row["warnings"] = res.warnings
    if res.snapshot is not None:
        snap = res.snapshot
        sample = next(iter(snap.items())) if isinstance(snap, dict) else (snap[0] if snap else None)
        row.update(count=len(snap), kind="snapshot", sample=short(str(sample), 140))
    else:
        row.update(count=len(res.items), kind="items")
        if res.items:
            it = res.items[0]
            date = it.published_at.date().isoformat() if it.published_at else "no-date"
            row["sample"] = f"[{date}] {short(it.title, 80)} <{short(it.url, 70)}>"
        if not res.items:
            row["status"] = "EMPTY"
    return row


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("only", nargs="*", help="source ids to test (default: all)")
    ap.add_argument("--record", action="store_true", help="save raw responses as fixtures")
    args = ap.parse_args()

    settings = load_settings()
    profile = smoke_profile(load_profile())
    sources = [s for s in load_sources() if not args.only or s.id in args.only]
    http = RecordingHttp(settings.user_agent, record=args.record)
    print(f"User-Agent: {settings.user_agent}\nTesting {len(sources)} sources…\n")

    # Sequential across sources: simplest way to keep the recorder's attribution correct.
    rows = []
    for cfg in sources:
        row = await run_one(http, cfg, profile)
        rows.append(row)
        flag = "" if row["enabled"] else " (disabled)"
        count = f"{row.get('count', '-')} {row.get('kind', '')}".strip()
        secs = f"{row['secs']:.1f}s" if "secs" in row else ""
        print(f"{row['status']:<8} {cfg.id:<20}{flag} {count:<14} reqs={row.get('requests', 0):<3} {secs}")
        for key in ("sample", "detail"):
            if row.get(key):
                print(f"         {key}: {row[key]}")
        for w in row.get("warnings", []):
            print(f"         warn: {short(w, 150)}")
    await http.aclose()

    bad = [r for r in rows if r["enabled"] and r["status"] in {"FAIL", "EMPTY"}]
    ok = sum(r["status"] == "OK" for r in rows)
    print(f"\n{ok}/{len(rows)} OK. Failing enabled sources: {', '.join(r['id'] for r in bad) or 'none'}")
    if args.record:
        print(f"Fixtures written to {RECORD_DIR}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
