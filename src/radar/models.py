"""Plain data types passed between sources, storage and scoring."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

EXCERPT_MAX = 2000


@dataclass
class Item:
    source: str
    source_item_id: str
    url: str
    title: str
    author: str | None = None
    published_at: datetime | None = None  # always timezone-aware UTC
    summary_raw: str | None = None
    content_excerpt: str | None = None
    engagement: dict[str, Any] = field(default_factory=dict)
    tags: list[str] = field(default_factory=list)
    # For aggregator items (HN) the discussion URL; `url` is the linked article.
    discussion_url: str | None = None

    def __post_init__(self) -> None:
        self.title = (self.title or "").strip()
        if self.content_excerpt:
            self.content_excerpt = self.content_excerpt[:EXCERPT_MAX]


@dataclass
class FetchResult:
    items: list[Item] = field(default_factory=list)
    # Sources that are diffed (OpenRouter, HF trending, job boards) return a snapshot payload.
    snapshot: Any | None = None
    not_modified: bool = False
    requests: int = 0
    # Non-fatal problems (e.g. 1 of 8 Google News queries failed).
    warnings: list[str] = field(default_factory=list)
