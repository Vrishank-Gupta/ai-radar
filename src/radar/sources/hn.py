"""Hacker News: Algolia keyword search (#1) and the official front page API (#2)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

from radar.models import FetchResult, Item
from radar.sources.base import Source, SourceContext, parse_dt, profile_terms, strip_html

ALGOLIA = "https://hn.algolia.com/api/v1/search_by_date"
FIREBASE = "https://hacker-news.firebaseio.com/v0"


def hn_discussion(item_id: str | int) -> str:
    return f"https://news.ycombinator.com/item?id={item_id}"


def parse_algolia(payload: dict[str, Any], source: str, query: str) -> list[Item]:
    items = []
    for hit in payload.get("hits", []):
        oid = str(hit.get("objectID") or "")
        title = hit.get("title") or hit.get("story_title")
        if not oid or not title:
            continue
        disc = hn_discussion(oid)
        items.append(Item(
            source=source,
            source_item_id=oid,
            url=hit.get("url") or disc,
            discussion_url=disc,
            title=title,
            author=hit.get("author"),
            published_at=parse_dt(hit.get("created_at_i")),
            summary_raw=strip_html(hit.get("story_text"), 1000),
            engagement={"points": hit.get("points") or 0, "comments": hit.get("num_comments") or 0},
            tags=[f"q:{query}"],
        ))
    return items


def parse_hn_item(data: dict[str, Any] | None, source: str) -> Item | None:
    if not data or data.get("type") != "story" or data.get("dead") or data.get("deleted"):
        return None
    if not data.get("title"):
        return None
    disc = hn_discussion(data["id"])
    return Item(
        source=source,
        source_item_id=str(data["id"]),
        url=data.get("url") or disc,
        discussion_url=disc,
        title=data["title"],
        author=data.get("by"),
        published_at=parse_dt(data.get("time")),
        summary_raw=strip_html(data.get("text"), 1000),
        engagement={"points": data.get("score") or 0, "comments": data.get("descendants") or 0},
        tags=["hn_front_page"],
    )


class HNAlgolia(Source):
    type_name = "hn_algolia"

    def queries(self) -> list[str]:
        qs = profile_terms(self.profile) if self.params.get("use_profile_keywords", True) else []
        return list(dict.fromkeys([*qs, *self.params.get("extra_queries", [])]))

    async def fetch(self, ctx: SourceContext, since: datetime | None) -> FetchResult:
        lookback = datetime.now(UTC) - timedelta(hours=self.params.get("lookback_hours", 48))
        start = max(since, lookback) if since else lookback
        ts = int(start.timestamp())
        result = FetchResult()
        merged: dict[str, Item] = {}
        for q in self.queries():
            try:
                resp = await ctx.get(ALGOLIA, conditional=False, params={
                    "query": q, "tags": "story",
                    "numericFilters": f"created_at_i>{ts}", "hitsPerPage": 50,
                })
            except Exception as e:  # one bad query must not sink the rest
                result.warnings.append(f"query {q!r}: {e}")
                continue
            for it in parse_algolia(resp.json(), self.id, q):
                if it.source_item_id in merged:
                    merged[it.source_item_id].tags.extend(t for t in it.tags if t not in merged[it.source_item_id].tags)
                else:
                    merged[it.source_item_id] = it
        result.items = list(merged.values())
        return result


class HNTop(Source):
    type_name = "hn_top"

    async def fetch(self, ctx: SourceContext, since: datetime | None) -> FetchResult:
        ids = (await ctx.get(f"{FIREBASE}/topstories.json", conditional=False)).json()
        ids = ids[: int(self.params.get("limit", 30))]

        async def one(i: int) -> Item | None:
            resp = await ctx.get(f"{FIREBASE}/item/{i}.json", conditional=False)
            return parse_hn_item(resp.json(), self.id)

        got = await asyncio.gather(*(one(i) for i in ids), return_exceptions=True)
        result = FetchResult(items=[g for g in got if isinstance(g, Item)])
        errors = [g for g in got if isinstance(g, Exception)]
        if errors:
            result.warnings.append(f"{len(errors)} item lookups failed (first: {errors[0]})")
        return result
