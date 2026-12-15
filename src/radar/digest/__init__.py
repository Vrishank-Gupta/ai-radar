"""`radar digest`: one call to the stronger model (or the free template) -> digests/YYYY-MM-DD.md."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from radar.config import Profile, Settings
from radar.digest.render import SYSTEM, render_template, resolve_refs, user_prompt
from radar.digest.select import select
from radar.llm_cost import Usage, estimate_cost


@dataclass
class DigestReport:
    path: Path | None
    clusters: int
    events: int
    mode: str               # llm | template | dry_run
    usage_summary: str = ""
    cost_usd: float = 0.0
    warnings: list[str] | None = None


def _llm_digest(settings: Settings, system: str, prompt: str, client=None) -> tuple[str, Usage]:  # noqa: ANN001
    import anthropic

    client = client or anthropic.Anthropic()
    usage = Usage(settings.digest_model)
    kwargs = dict(model=settings.digest_model, max_tokens=16000, system=system,
                  messages=[{"role": "user", "content": prompt}])
    # Server-side refusal fallback where the model supports it (Sonnet/Opus 5.5 family);
    # Haiku has none, so a declined request there just fails cleanly.
    if not settings.digest_model.startswith("claude-haiku"):
        kwargs |= dict(betas=["server-side-fallback-2026-07-01"], fallbacks="default")
        stream_cm = client.beta.messages.stream(**kwargs)
    else:
        stream_cm = client.messages.stream(**kwargs)
    with stream_cm as stream:
        msg = stream.get_final_message()
    usage.add(msg.usage)
    if msg.stop_reason == "refusal":
        raise RuntimeError("digest request was declined by the model")
    text = "".join(b.text for b in msg.content if b.type == "text")
    if msg.stop_reason == "max_tokens":
        text += "\n\n_(digest truncated at max_tokens)_"
    return text, usage


def run_digest(
    conn: sqlite3.Connection,
    settings: Settings,
    profile: Profile,
    *,
    dry_run: bool = False,
    use_llm: bool | None = None,
    now: datetime | None = None,
    client=None,  # noqa: ANN001 - injectable for tests
) -> DigestReport:
    use_llm = settings.anthropic_enabled if use_llm is None else use_llm
    d = select(conn, profile, now=now)
    prompt = user_prompt(d, profile)

    if dry_run:
        est_in = (len(SYSTEM) + len(prompt)) // 4
        cost = estimate_cost(settings.digest_model, est_in, 2500) if use_llm else 0.0
        print(f"[dry-run] {len(d.clusters)} clusters + {len(d.extra)} notable + {len(d.events)} events "
              f"for {d.start.date()}..{d.end.date()}.")
        if use_llm:
            print(f"[dry-run] would send ~{est_in:,} input tokens to {settings.digest_model} (~${cost:.4f}).")
            print("\n--- prompt (truncated) ---\n" + prompt[:3000])
        else:
            print("[dry-run] free mode: template digest, no LLM call.")
        return DigestReport(None, len(d.clusters), len(d.events), "dry_run", cost_usd=cost)

    warnings: list[str] = []
    if use_llm and (d.clusters or d.events):
        raw, usage = _llm_digest(settings, SYSTEM, prompt, client)
        usage.record(conn, "digest")
        md, warnings = resolve_refs(raw, d)
        mode, usage_summary, cost = "llm", usage.summary(), usage.cost_usd
    else:
        md, mode, usage_summary, cost = render_template(d), "template", "", 0.0

    settings.digests_dir.mkdir(parents=True, exist_ok=True)
    path = settings.digests_dir / f"{d.label_date}.md"
    path.write_text(md.rstrip() + "\n", encoding="utf-8")
    return DigestReport(path, len(d.clusters), len(d.events), mode, usage_summary, cost, warnings)
