"""Pick what goes into a digest: top clusters by score for the period, plus snapshot events."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from radar.config import Profile

EVENT_CAP = 40
EVENT_PRIORITY = {"price_change": 0, "new_model": 1, "context_change": 2, "removed_model": 3, "entered_trending": 4}


@dataclass
class SourceLink:
    source: str
    url: str


@dataclass
class Cluster:
    ref: str                       # "I12": what the LLM cites
    item_id: int
    title: str
    url: str
    score: int
    category: str | None
    reason: str | None
    excerpt: str
    published_at: str | None
    sources: list[SourceLink] = field(default_factory=list)
    titles: list[str] = field(default_factory=list)


@dataclass
class Event:
    ref: str                       # "E3"
    source: str
    kind: str
    key: str
    url: str | None
    data: dict


@dataclass
class DigestInput:
    start: datetime
    end: datetime
    label_date: str
    cadence: str
    clusters: list[Cluster]
    extra: list[Cluster]           # next-best clusters for "Skipped but notable"
    events: list[Event]

    def refs(self) -> dict[str, str]:
        out = {c.ref: c.url for c in [*self.clusters, *self.extra]}
        out.update({e.ref: e.url for e in self.events if e.url})
        return out


def period(profile: Profile, now: datetime | None = None, days: float | None = None) -> tuple[datetime, datetime, str]:
    tz = ZoneInfo(profile.digest.timezone)
    end_local = (now or datetime.now(UTC)).astimezone(tz)
    if days is None:
        days = 1 if profile.digest.cadence == "daily" else 7
    start_local = end_local - timedelta(days=days)
    return start_local.astimezone(UTC), end_local.astimezone(UTC), end_local.date().isoformat()


def select(conn: sqlite3.Connection, profile: Profile, now: datetime | None = None,
           max_items: int | None = None, extra_items: int = 8, days: float | None = None) -> DigestInput:
    start, end, label = period(profile, now, days)
    n = max_items or profile.digest.max_items
    s, e = start.isoformat(timespec="seconds"), end.isoformat(timespec="seconds")
    rows = conn.execute(
        """SELECT i.id, i.title, i.url, i.relevance_score, i.category, i.relevance_reason, i.published_at,
                  COALESCE(i.cluster_id, i.id) AS cid, COALESCE(i.content_excerpt, i.summary_raw, '') AS excerpt
           FROM items i
           WHERE i.score_status IN ('llm','rules_only') AND i.relevance_score IS NOT NULL
             AND COALESCE(i.published_at, i.fetched_at) BETWEEN ? AND ?
           ORDER BY i.relevance_score DESC, i.id""", (s, e)).fetchall()

    clusters: dict[int, Cluster] = {}
    for r in rows:
        c = clusters.get(r["cid"])
        if c is None:  # rows are score-ordered, so the first row is the representative
            c = clusters[r["cid"]] = Cluster(
                ref="", item_id=r["id"], title=r["title"], url=r["url"], score=r["relevance_score"],
                category=r["category"], reason=r["relevance_reason"], excerpt=(r["excerpt"] or "")[:500],
                published_at=r["published_at"])
        c.titles.append(r["title"])
        for src in conn.execute("SELECT source, url, discussion_url FROM item_sources WHERE item_id=?", (r["id"],)):
            for u in filter(None, [src["url"], src["discussion_url"]]):
                if all(l.url != u for l in c.sources):
                    c.sources.append(SourceLink(src["source"], u))

    def rank(c: Cluster) -> float:  # coverage is a signal: +3 per extra distinct source, capped
        distinct = len({l.source for l in c.sources})
        return c.score + min(3 * (distinct - 1), 12)

    ordered = sorted(clusters.values(), key=rank, reverse=True)
    top, extra = ordered[:n], ordered[n:n + extra_items]
    for i, c in enumerate([*top, *extra], start=1):
        c.ref = f"I{i}"

    ev_rows = conn.execute(
        "SELECT source, kind, key, url, data FROM events WHERE created_at BETWEEN ? AND ?", (s, e)).fetchall()
    ev_rows = sorted(ev_rows, key=lambda r: (EVENT_PRIORITY.get(r["kind"], 9), r["key"]))[:EVENT_CAP]
    events = [Event(f"E{i}", r["source"], r["kind"], r["key"], r["url"], json.loads(r["data"]))
              for i, r in enumerate(ev_rows, start=1)]
    return DigestInput(start, end, label, profile.digest.cadence, top, extra, events)
