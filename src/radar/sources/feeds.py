"""RSS/Atom sources: blogs, newsletters, YouTube, changelogs (#7, #8, #10, #20),
Google News search (#9) and GitHub release feeds (#11)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from urllib.parse import quote_plus

import feedparser

from radar.models import FetchResult, Item
from radar.sources.base import Source, SourceContext, parse_dt, profile_companies, strip_html


def _entry_dt(e) -> datetime | None:  # noqa: ANN001
    for key in ("published_parsed", "updated_parsed"):
        if e.get(key):
            return parse_dt(e[key])
    return parse_dt(e.get("published") or e.get("updated"))


def parse_feed(xml: str, source: str, tags: list[str] | None = None, max_age_days: int | None = None) -> list[Item]:
    feed = feedparser.parse(xml)
    cutoff = datetime.now(UTC) - timedelta(days=max_age_days) if max_age_days is not None else None
    items = []
    for e in feed.entries:
        link = e.get("link")
        title = e.get("title")
        if not link or not title:
            continue
        published = _entry_dt(e)
        if cutoff and published and published < cutoff:
            continue
        content = None
        if e.get("content"):
            content = strip_html(e.content[0].get("value"))
        summary = strip_html(e.get("summary"), 1000)
        items.append(Item(
            source=source,
            source_item_id=e.get("id") or e.get("guid") or link,
            url=link,
            title=strip_html(title) or title,
            author=e.get("author"),
            published_at=published,
            summary_raw=summary,
            content_excerpt=content or summary,
            tags=list(tags or []),
        ))
    return items


def feed_is_valid(xml: str) -> bool:
    f = feedparser.parse(xml)
    return bool(f.entries) or bool(f.feed.get("title"))


class RSS(Source):
    type_name = "rss"

    async def fetch(self, ctx: SourceContext, since: datetime | None) -> FetchResult:
        url = self.params.get("url")
        if not url:
            raise ValueError("no feed URL configured")
        resp = await ctx.get(url)
        if resp.not_modified:
            return FetchResult(not_modified=True)
        if not feed_is_valid(resp.text):
            raise ValueError("response is not a valid RSS/Atom feed")
        group = self.params.get("group")
        return FetchResult(items=parse_feed(
            resp.text, self.id, [group] if group else [], self.params.get("max_age_days", 45)
        ))


def parse_google_news(xml: str, source: str, query: str) -> list[Item]:
    items = parse_feed(xml, source, [f"q:{query}", "google_news"], max_age_days=14)
    feed = feedparser.parse(xml)
    publishers = {(e.get("link")): (e.get("source") or {}).get("title") for e in feed.entries}
    for it in items:
        pub = publishers.get(it.url)
        if pub:
            it.author = pub
            suffix = f" - {pub}"
            if it.title.endswith(suffix):  # "Headline - Publisher" -> "Headline"
                it.title = it.title[: -len(suffix)].strip()
        it.summary_raw = None  # Google's summary is just the headline + link HTML
        it.content_excerpt = None
    return items


class GoogleNews(Source):
    type_name = "google_news"
    BASE = "https://news.google.com/rss/search"

    def queries(self) -> list[str]:
        qs = profile_companies(self.profile) if self.params.get("use_profile_companies", True) else []
        return list(dict.fromkeys([*qs, *self.params.get("extra_queries", [])]))

    def url_for(self, q: str) -> str:
        p = self.params
        return (f"{self.BASE}?q={quote_plus(q + ' when:7d')}&hl={p.get('hl', 'en-IN')}"
                f"&gl={p.get('gl', 'IN')}&ceid={quote_plus(p.get('ceid', 'IN:en'))}")

    async def fetch(self, ctx: SourceContext, since: datetime | None) -> FetchResult:
        result = FetchResult()
        seen: dict[str, Item] = {}
        for q in self.queries():
            try:
                resp = await ctx.get(self.url_for(q))
            except Exception as e:  # best-effort: unofficial endpoint
                result.warnings.append(f"query {q!r}: {e}")
                continue
            if resp.not_modified:
                continue
            for it in parse_google_news(resp.text, self.id, q):
                if it.source_item_id in seen:
                    seen[it.source_item_id].tags.extend(t for t in it.tags if t not in seen[it.source_item_id].tags)
                else:
                    seen[it.source_item_id] = it
        if result.warnings and not seen and len(result.warnings) == len(self.queries()):
            raise RuntimeError("all Google News queries failed: " + "; ".join(result.warnings[:3]))
        result.items = list(seen.values())
        return result


def parse_github_releases(xml: str, source: str, repo: str) -> list[Item]:
    items = parse_feed(xml, source, ["release", f"repo:{repo}"], max_age_days=60)
    for it in items:
        if not it.title.lower().startswith(repo.split("/")[-1].lower()):
            it.title = f"{repo} {it.title}"
    return items


class GitHubReleases(Source):
    type_name = "github_releases"

    def repos(self) -> list[str]:
        rs = self.profile.github_repos_to_watch if self.params.get("use_profile_repos", True) else []
        return list(dict.fromkeys([*rs, *self.params.get("extra_repos", [])]))

    async def fetch(self, ctx: SourceContext, since: datetime | None) -> FetchResult:
        result = FetchResult()
        for repo in self.repos():
            try:
                resp = await ctx.get(f"https://github.com/{repo}/releases.atom")
            except Exception as e:
                result.warnings.append(f"{repo}: {e}")
                continue
            if not resp.not_modified:
                result.items.extend(parse_github_releases(resp.text, self.id, repo))
        if self.repos() and len(result.warnings) == len(self.repos()):
            raise RuntimeError("all release feeds failed: " + "; ".join(result.warnings[:3]))
        return result
