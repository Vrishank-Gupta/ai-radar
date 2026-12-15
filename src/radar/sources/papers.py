"""Research: arXiv API (#3) and Hugging Face Daily Papers (#4)."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

import feedparser

from radar.models import FetchResult, Item
from radar.sources.base import Source, SourceContext, parse_dt, strip_html

ARXIV = "https://export.arxiv.org/api/query"
HF_PAPERS = "https://huggingface.co/api/daily_papers"

_ARXIV_ID = re.compile(r"arxiv\.org/abs/([^v\s]+?)(v\d+)?$")


def arxiv_id(entry_id: str) -> str:
    m = _ARXIV_ID.search(entry_id.strip())
    return m.group(1) if m else entry_id.rsplit("/", 1)[-1]


def parse_arxiv(xml: str, source: str) -> list[Item]:
    feed = feedparser.parse(xml)
    items = []
    for e in feed.entries:
        aid = arxiv_id(e.get("id", ""))
        if not aid or not e.get("title"):
            continue
        authors = [a.get("name", "") for a in e.get("authors", [])]
        cats = [t.get("term") for t in e.get("tags", []) if t.get("term")]
        summary = strip_html(e.get("summary"))
        items.append(Item(
            source=source,
            source_item_id=aid,
            url=f"https://arxiv.org/abs/{aid}",
            title=" ".join(e.title.split()),
            author=", ".join(authors[:5]) + (" et al." if len(authors) > 5 else ""),
            published_at=parse_dt(e.get("published")),
            summary_raw=summary,
            content_excerpt=summary,
            tags=["paper", *cats],
        ))
    return items


def parse_hf_papers(payload: list[dict[str, Any]], source: str) -> list[Item]:
    items = []
    for row in payload:
        paper = row.get("paper") or {}
        pid = paper.get("id")
        title = paper.get("title") or row.get("title")
        if not pid or not title:
            continue
        authors = [a.get("name", "") for a in paper.get("authors", []) if a.get("name")]
        summary = strip_html(paper.get("summary") or row.get("summary"))
        items.append(Item(
            source=source,
            source_item_id=pid,
            url=f"https://huggingface.co/papers/{pid}",
            title=" ".join(title.split()),
            author=", ".join(authors[:5]) + (" et al." if len(authors) > 5 else ""),
            published_at=parse_dt(row.get("publishedAt") or paper.get("publishedAt")),
            summary_raw=summary,
            content_excerpt=summary,
            engagement={"upvotes": paper.get("upvotes", 0), "comments": row.get("numComments", 0)},
            tags=["paper", "hf_daily"],
        ))
    return items


class Arxiv(Source):
    type_name = "arxiv"

    async def fetch(self, ctx: SourceContext, since: datetime | None) -> FetchResult:
        cats = self.params.get("categories", ["cs.CL", "cs.AI", "cs.LG"])
        resp = await ctx.get(ARXIV, params={
            "search_query": " OR ".join(f"cat:{c}" for c in cats),
            "sortBy": "submittedDate", "sortOrder": "descending",
            "max_results": int(self.params.get("max_results", 100)),
        })
        if resp.not_modified:
            return FetchResult(not_modified=True)
        return FetchResult(items=parse_arxiv(resp.text, self.id))


class HFPapers(Source):
    type_name = "hf_papers"

    async def fetch(self, ctx: SourceContext, since: datetime | None) -> FetchResult:
        resp = await ctx.get(HF_PAPERS)
        if resp.not_modified:
            return FetchResult(not_modified=True)
        return FetchResult(items=parse_hf_papers(resp.json(), self.id))
