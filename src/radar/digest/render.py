"""Turn a DigestInput into Markdown: via the stronger LLM, or a free template fallback.
Either way every line links back to fetched source URLs."""

from __future__ import annotations

import json
import re

from radar.config import Profile
from radar.digest.select import Cluster, DigestInput, Event
from radar.scoring.llm import profile_block

REF = re.compile(r"\[((?:I|E)\d+)\]")


def heading(d: DigestInput) -> str:
    return f"AI Radar: {'week of' if d.cadence == 'weekly' else 'day of'} {d.label_date}"


def source_links(c: Cluster, limit: int = 4) -> str:
    seen, out = set(), []
    for l in c.sources:
        if l.source in seen:
            continue
        seen.add(l.source)
        out.append(f"[{l.source}]({l.url})")
    extra = f" (+{len(seen) - limit} more)" if len(seen) > limit else ""
    covered = f" · covered by {len(seen)} sources" if len(seen) > 1 else ""
    return " ".join(out[:limit]) + extra + covered


def describe_event(e: Event) -> str:
    d = e.data
    name = d.get("name") or e.key
    if e.kind == "new_model":
        price = ""
        if d.get("prompt_per_m") is not None:
            price = f", ${d['prompt_per_m']}/M in · ${d.get('completion_per_m')}/M out"
        ctx = f", {d['context_length']:,} ctx" if d.get("context_length") else ""
        return f"New on OpenRouter: **{name}**{ctx}{price}"
    if e.kind == "removed_model":
        return f"Removed from OpenRouter: {name}"
    if e.kind == "price_change":
        parts = [f"{k} ${v['old_per_m']}→${v['new_per_m']}/M" for k, v in d.items()
                 if isinstance(v, dict) and "old_per_m" in v]
        return f"Price change: **{name}** ({', '.join(parts)})"
    if e.kind == "context_change":
        return f"Context window change: **{name}** {d.get('old')}→{d.get('new')}"
    if e.kind == "entered_trending":
        return f"Entered HF trending: **{e.key}** (#{d.get('rank')}, {d.get('pipeline_tag') or 'n/a'})"
    return f"{e.kind}: {e.key}"


# ---------------- free template ----------------

def render_template(d: DigestInput) -> str:
    lines = [f"# {heading(d)}", "", "_Free mode: rules-based selection, no LLM summary._", ""]

    def item_line(c: Cluster) -> str:
        why = f" *Why it matters to me:* {c.reason}" if c.reason else ""
        return f"- **{c.title}**.{why} {source_links(c)}"

    lines += ["## TL;DR", *([f"- {c.title} ({source_links(c, 1)})" for c in d.clusters[:3]] or ["- Nothing scored this period."]), ""]
    shipped = [c for c in d.clusters if c.category in {"model_release", "product_launch", "tooling_dev", "policy", "funding_market", "opinion", None}]
    lines += ["## What shipped", *([item_line(c) for c in shipped] or ["- Nothing this period."]), ""]
    lines += ["## Model & pricing moves",
              *([f"- {describe_event(e)} [{e.source}]({e.url})" for e in d.events] or ["- No catalogue changes detected."]), ""]
    comp = [c for c in d.clusters if c.category == "competitor"]
    lines += ["## Competitor watch", *([item_line(c) for c in comp] or ["- No competitor mentions."]), ""]
    research = [c for c in d.clusters if c.category == "research"][:3]
    lines += ["## Research worth knowing", *([item_line(c) for c in research] or ["- None selected."]), ""]
    lines += ["## Try this week", "- _(Needs the LLM digest: set ANTHROPIC_API_KEY.)_", ""]
    lines += ["## Skipped but notable", *([f"- {c.title} {source_links(c, 1)}" for c in d.extra] or ["- Nothing."]), ""]
    return "\n".join(lines)


# ---------------- LLM ----------------

SYSTEM = """You write a short, plain-language AI-industry digest for one product manager.
Answer three questions: What shipped? Why does it matter to me? What should I try?

Hard rules:
- Use ONLY the items and events provided. Nothing else goes in: no outside knowledge, no guesses about
  details that are not in an item.
- Every bullet must cite at least one reference in square brackets exactly as given, e.g. [I3] or [E2].
  Cite several when several items cover it, e.g. [I3] [I7].
- No hype adjectives (no "groundbreaking", "game-changing", "massive", "huge"). Be concrete and calm.
- When an item matters, say plainly why, in the reader's product context. If it doesn't, leave it out.
- Keep it short: one line per bullet."""


def _payload(d: DigestInput) -> str:
    items = [{
        "ref": c.ref, "title": c.title, "category": c.category, "score": c.score,
        "relevance_reason": c.reason, "excerpt": c.excerpt[:400],
        "sources": sorted({l.source for l in c.sources}), "other_titles": c.titles[1:4],
    } for c in d.clusters]
    extra = [{"ref": c.ref, "title": c.title, "category": c.category} for c in d.extra]
    events = [{"ref": e.ref, "kind": e.kind, "summary": describe_event(e).replace("**", "")} for e in d.events]
    return json.dumps({"items": items, "also_seen": extra, "events": events}, ensure_ascii=False, indent=1)


def user_prompt(d: DigestInput, profile: Profile) -> str:
    return f"""## Reader
{profile_block(profile)}

## Period
{d.start.date()} to {d.end.date()} ({d.cadence})

## Data
{_payload(d)}

Write the digest in exactly this Markdown structure (omit a section's bullets only if nothing fits; then write "- Nothing this period."):

# {heading(d)}

## TL;DR
(exactly 3 bullets)

## What shipped
- **Title**: one-line what. *Why it matters to me:* … [I1]

## Model & pricing moves
(from events; group similar ones; cite [E…])

## Competitor watch

## Research worth knowing
(max 3 papers, explained in PM language)

## Try this week
(1–3 concrete experiments the reader could run, each tied to a cited item)

## Skipped but notable
(one line each, from also_seen)"""


def resolve_refs(markdown: str, d: DigestInput) -> tuple[str, list[str]]:
    """Replace [I3] with real source links. Unknown refs are removed and reported."""
    by_ref = {c.ref: c for c in [*d.clusters, *d.extra]}
    events = {e.ref: e for e in d.events}
    unknown: list[str] = []

    def sub(m: re.Match[str]) -> str:
        ref = m.group(1)
        if ref in by_ref:
            return source_links(by_ref[ref], 3)
        if ref in events and events[ref].url:
            return f"[{events[ref].source}]({events[ref].url})"
        unknown.append(ref)
        return ""

    out = REF.sub(sub, markdown)
    # Provenance check: drop bullets that ended up with no link at all.
    kept = []
    for line in out.splitlines():
        if line.lstrip().startswith("- ") and "](" not in line and "Nothing this period" not in line:
            unknown.append(f"uncited bullet dropped: {line.strip()[:80]}")
            continue
        kept.append(line)
    return "\n".join(kept), unknown
