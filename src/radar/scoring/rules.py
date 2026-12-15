"""Cheap rules-based pre-filter. Decides which items are worth an LLM call, and
doubles as the scorer in free mode (no API key)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache

from radar.config import Profile, SourceConfig

# Items from these sources/groups skip the keyword gate: primary or curated, low volume.
ALWAYS_REVIEW_TYPES = {"hn_top"}
ALWAYS_REVIEW_GROUPS = {"lab_blog"}

PASS_THRESHOLD = 20
LOW_HN_POINTS = 10


@dataclass
class RuleResult:
    score: float
    passes: bool
    excluded: bool = False
    reasons: list[str] = field(default_factory=list)
    category_hint: str | None = None


@lru_cache(maxsize=512)
def _pattern(term: str) -> re.Pattern[str]:
    # Word-boundary, case-insensitive; short ALL-CAPS acronyms (RAG, MCP) match case-sensitively.
    flags = 0 if (term.isupper() and len(term) <= 4) else re.IGNORECASE
    return re.compile(rf"(?<![\w-]){re.escape(term)}(?![\w-])", flags)


def _hits(terms: list[str], text: str) -> list[str]:
    return [t for t in terms if _pattern(t).search(text)]


def rule_score(
    *,
    title: str,
    text: str,
    engagement: dict,
    tags: list[str],
    source_cfg: SourceConfig | None,
    n_sources: int,
    profile: Profile,
) -> RuleResult:
    hay = f"{title}\n{text}"
    reasons: list[str] = []

    if excl := _hits(profile.keywords.exclude, hay):
        return RuleResult(0, False, excluded=True, reasons=[f"excluded: {', '.join(excl)}"])

    score = 0.0
    category: str | None = None
    group = (source_cfg.params.get("group") if source_cfg else None)

    if comp := _hits(profile.competitors, hay):
        score += 35
        reasons.append(f"competitor: {', '.join(comp)}")
        category = "competitor"
    # A lab blog names its own company in nearly every post: that is not a signal.
    if group != "lab_blog" and (watch := _hits(profile.companies_to_watch, hay)):
        score += min(15 * len(watch), 25)
        reasons.append(f"company: {', '.join(watch)}")
    if high := _hits(profile.keywords.high, hay):
        score += min(25 * len(high), 50)
        reasons.append(f"keyword: {', '.join(high)}")
    if med := _hits(profile.keywords.medium, hay):
        score += min(10 * len(med), 25)
        reasons.append(f"topic: {', '.join(med)}")
    if stack := _hits(profile.tech_stack, hay):
        score += min(15 * len(stack), 30)
        reasons.append(f"stack: {', '.join(stack)}")

    points = engagement.get("points") or 0
    comments = engagement.get("comments") or 0
    upvotes = engagement.get("upvotes") or 0
    if points >= 300 or comments >= 200:
        score += 25
        reasons.append(f"HN {points} pts")
    elif points >= 100:
        score += 15
        reasons.append(f"HN {points} pts")
    if upvotes >= 30:
        score += 15
        reasons.append(f"{upvotes} upvotes")
    elif upvotes >= 10:
        score += 8

    if n_sources > 1:
        score += min(10 * (n_sources - 1), 30)
        reasons.append(f"covered by {n_sources} sources")

    # HN keyword search returns every fresh post; one nobody upvoted is usually noise.
    if source_cfg and source_cfg.type == "hn_algolia" and points < LOW_HN_POINTS and n_sources == 1:
        score *= 0.5
        reasons.append(f"only {points} HN pts")

    always =bool(source_cfg and (source_cfg.type in ALWAYS_REVIEW_TYPES or group in ALWAYS_REVIEW_GROUPS))
    if group == "lab_blog":
        score += 15
    if "release" in tags:
        score += 10
        category = category or "tooling_dev"
    if "paper" in tags:
        category = category or "research"

    weight = source_cfg.weight if source_cfg else 1.0
    score = round(min(score * weight, 100), 1)
    return RuleResult(score, always or score >= PASS_THRESHOLD, reasons=reasons, category_hint=category)
