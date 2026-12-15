"""Source base class and per-source request context."""

from __future__ import annotations

import html
import re
from abc import ABC, abstractmethod
from datetime import UTC, datetime
from typing import Any, ClassVar

from radar.config import Profile, SourceConfig
from radar.http import ConditionalCache, Http, RateLimiter, Response
from radar.models import FetchResult


class BufferedCache:
    """Wraps the DB ETag cache for one source: writes are held until the source
    finishes successfully, so a failed parse never leaves a stale ETag behind."""

    def __init__(self, inner: ConditionalCache | None) -> None:
        self.inner = inner
        self.pending: dict[str, tuple[str | None, str | None]] = {}

    def get(self, url: str) -> tuple[str | None, str | None]:
        return self.inner.get(url) if self.inner else (None, None)

    def put(self, url: str, etag: str | None, last_modified: str | None) -> None:
        self.pending[url] = (etag, last_modified)

    def commit(self) -> None:
        if self.inner:
            for url, (etag, lm) in self.pending.items():
                self.inner.put(url, etag, lm)
        self.pending.clear()


class SourceContext:
    """Everything a source needs to make polite requests."""

    def __init__(self, http: Http, limiter: RateLimiter, cache: BufferedCache) -> None:
        self.http = http
        self.limiter = limiter
        self.cache = cache
        self.requests = 0

    async def get(self, url: str, *, conditional: bool = True, **kw: Any) -> Response:
        self.requests += 1
        return await self.http.get(
            url, limiter=self.limiter, cache=self.cache if conditional else None,
            conditional=conditional, **kw,
        )


class Source(ABC):
    type_name: ClassVar[str]
    #: Snapshot sources are diffed rather than (only) stored as items.
    snapshot: ClassVar[bool] = False

    def __init__(self, cfg: SourceConfig, profile: Profile) -> None:
        self.cfg = cfg
        self.profile = profile

    @property
    def id(self) -> str:
        return self.cfg.id

    @property
    def params(self) -> dict[str, Any]:
        return self.cfg.params

    @abstractmethod
    async def fetch(self, ctx: SourceContext, since: datetime | None) -> FetchResult: ...


# ---------- small parsing helpers shared by sources ----------

_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")


def strip_html(text: str | None, limit: int | None = None) -> str | None:
    if not text:
        return None
    out = _WS.sub(" ", html.unescape(_TAG.sub(" ", text))).strip()
    return out[:limit] if limit else out


def parse_dt(value: Any) -> datetime | None:
    """Accepts unix seconds, ISO 8601 strings, or time.struct_time; returns aware UTC."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, tz=UTC)
    if hasattr(value, "tm_year"):  # feedparser struct_time (already UTC)
        return datetime(*value[:6], tzinfo=UTC)
    if isinstance(value, str):
        s = value.strip().replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            return None
        return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    return None


def profile_terms(profile: Profile) -> list[str]:
    seen: dict[str, None] = {}
    for t in [*profile.keywords.high, *profile.keywords.medium]:
        seen.setdefault(t.strip(), None)
    return [t for t in seen if t]


def profile_companies(profile: Profile) -> list[str]:
    seen: dict[str, None] = {}
    for t in [*profile.competitors, *profile.companies_to_watch]:
        seen.setdefault(t.strip(), None)
    return [t for t in seen if t]
