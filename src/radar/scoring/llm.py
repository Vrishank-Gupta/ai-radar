"""Batched relevance scoring with the cheap model. Output validated with Pydantic."""

from __future__ import annotations

import json
from typing import Literal

import anthropic
from pydantic import BaseModel, ValidationError

from radar.config import Profile
from radar.llm_cost import Usage

Category = Literal[
    "model_release", "product_launch", "research", "funding_market",
    "policy", "tooling_dev", "competitor", "opinion",
]
CATEGORIES: tuple[str, ...] = Category.__args__  # type: ignore[attr-defined]


class ItemScore(BaseModel):
    id: int
    relevance_score: int
    category: Category
    relevance_reason: str


class ScoreBatch(BaseModel):
    results: list[ItemScore]


def profile_block(profile: Profile) -> str:
    p = profile
    lines = [
        f"Role: {p.role}",
        f"Product area: {p.product_area or '(not specified)'}",
        f"Users: {p.users or '(not specified)'}",
        f"Competitors: {', '.join(p.competitors) or '(none listed)'}",
        f"Companies to watch: {', '.join(p.companies_to_watch) or '(none listed)'}",
        f"Tech stack: {', '.join(p.tech_stack) or '(not specified)'}",
        f"Always-relevant terms: {', '.join(p.keywords.high) or '(none)'}",
        f"Interesting topics: {', '.join(p.keywords.medium) or '(none)'}",
        f"Never relevant: {', '.join(p.keywords.exclude) or '(none)'}",
    ]
    return "\n".join(lines)


def system_prompt(profile: Profile, feedback_examples: list[dict]) -> str:
    fb = ""
    if feedback_examples:
        rows = "\n".join(f"- [{'UP' if f['rating'] > 0 else 'DOWN'}] {f['title']} ({f['source']})"
                         for f in feedback_examples)
        fb = ("\n\n## The reader's recent ratings\nCalibrate to these: items like UP ones deserve higher "
              f"scores, items like DOWN ones lower.\n{rows}")
    return f"""You score news items for one reader's personal AI-industry radar.

## The reader
{profile_block(profile)}

## Task
For every item you are given, return:
- relevance_score: integer 0-100. How much this item matters to *this reader's work*, not how popular it is.
  90-100: directly affects their product, competitors or stack this week.
  60-89: a meaningful shift they should know about (new capability, price move, notable launch in their area).
  30-59: general industry context.
  0-29: not relevant to them.
- category: exactly one of {", ".join(CATEGORIES)}.
- relevance_reason: one plain sentence that refers to the reader's context (their product, users, competitors or
  stack). No hype adjectives. If it is not relevant, say why briefly.

Judge only from the given title/excerpt; do not invent details. Return one result per item id, every id exactly once.{fb}"""


def _item_payload(rows: list[dict]) -> str:
    return json.dumps([{
        "id": r["id"],
        "title": r["title"],
        "source": r["source"],
        "published": r.get("published_at"),
        "excerpt": (r.get("content_excerpt") or r.get("summary_raw") or "")[:600],
        "engagement": r.get("engagement") or {},
        "covered_by_sources": r.get("n_sources", 1),
    } for r in rows], ensure_ascii=False)


class LLMScorer:
    def __init__(self, model: str, profile: Profile, feedback_examples: list[dict],
                 client: anthropic.Anthropic | None = None) -> None:
        self.model = model
        self.system = system_prompt(profile, feedback_examples)
        self.client = client or anthropic.Anthropic()
        self.usage = Usage(model)

    def request_preview(self, rows: list[dict]) -> tuple[str, str]:
        return self.system, _item_payload(rows)

    def _call(self, rows: list[dict]) -> ScoreBatch | None:
        resp = self.client.messages.parse(
            model=self.model,
            max_tokens=8000,
            output_config={"effort": "low"},
            system=[{"type": "text", "text": self.system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": "Score these items:\n" + _item_payload(rows)}],
            output_format=ScoreBatch,
        )
        self.usage.add(resp.usage)
        if resp.stop_reason == "refusal":
            return None
        return resp.parsed_output

    def score(self, rows: list[dict]) -> dict[int, ItemScore]:
        """Score one batch; retry once on invalid output. Returns {item_id: score} for ids it got back."""
        wanted = {r["id"] for r in rows}
        for _attempt in range(2):
            try:
                batch = self._call(rows)
            except (ValidationError, json.JSONDecodeError, ValueError):
                batch = None
            if batch is not None:
                out = {}
                for s in batch.results:
                    if s.id in wanted:
                        s.relevance_score = max(0, min(100, s.relevance_score))
                        out[s.id] = s
                if out:
                    return out
        return {}
