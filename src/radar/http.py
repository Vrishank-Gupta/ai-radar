"""Shared async HTTP layer: descriptive User-Agent, per-source rate limits,
backoff on 429/5xx, and ETag / Last-Modified conditional requests."""

from __future__ import annotations

import asyncio
import email.utils
import time
from dataclasses import dataclass
from typing import Protocol

import httpx

RETRY_STATUSES = {429, 500, 502, 503, 504}
MAX_ATTEMPTS = 3
MAX_BACKOFF_S = 60.0


class ConditionalCache(Protocol):
    def get(self, url: str) -> tuple[str | None, str | None]: ...
    def put(self, url: str, etag: str | None, last_modified: str | None) -> None: ...


class RateLimiter:
    """Enforces a minimum gap between requests (one limiter per source)."""

    def __init__(self, rate_per_sec: float) -> None:
        self.min_gap = 1.0 / rate_per_sec if rate_per_sec > 0 else 0.0
        self._lock = asyncio.Lock()
        self._last = 0.0

    async def wait(self) -> None:
        async with self._lock:
            now = time.monotonic()
            delay = self._last + self.min_gap - now
            if delay > 0:
                await asyncio.sleep(delay)
            self._last = time.monotonic()


@dataclass
class Response:
    status: int
    text: str
    url: str
    not_modified: bool = False

    def json(self):  # noqa: ANN201
        import json

        return json.loads(self.text)


class HttpError(Exception):
    def __init__(self, status: int, url: str, body: str = "") -> None:
        super().__init__(f"HTTP {status} for {url}")
        self.status = status
        self.url = url
        self.body = body[:300]


def _retry_after(resp: httpx.Response, attempt: int) -> float:
    header = resp.headers.get("Retry-After")
    if header:
        if header.isdigit():
            return min(float(header), MAX_BACKOFF_S)
        parsed = email.utils.parsedate_to_datetime(header)
        if parsed:
            return max(0.0, min(parsed.timestamp() - time.time(), MAX_BACKOFF_S))
    return min(2.0 ** (attempt + 1), MAX_BACKOFF_S)


class Http:
    """One instance per `radar fetch` run. `client` is injectable for tests."""

    def __init__(
        self,
        user_agent: str,
        client: httpx.AsyncClient | None = None,
        timeout: float = 25.0,
    ) -> None:
        self.client = client or httpx.AsyncClient(
            headers={"User-Agent": user_agent},
            timeout=timeout,
            follow_redirects=True,
        )
        self._limiters: dict[str, RateLimiter] = {}

    def limiter(self, source_id: str, rate_per_sec: float) -> RateLimiter:
        if source_id not in self._limiters:
            self._limiters[source_id] = RateLimiter(rate_per_sec)
        return self._limiters[source_id]

    async def get(
        self,
        url: str,
        *,
        limiter: RateLimiter | None = None,
        cache: ConditionalCache | None = None,
        params: dict | None = None,
        headers: dict | None = None,
        conditional: bool = True,
    ) -> Response:
        req_headers = dict(headers or {})
        cache_key = str(httpx.URL(url, params=params))
        if conditional and cache:
            etag, last_mod = cache.get(cache_key)
            if etag:
                req_headers["If-None-Match"] = etag
            if last_mod:
                req_headers["If-Modified-Since"] = last_mod

        for attempt in range(MAX_ATTEMPTS):
            if limiter:
                await limiter.wait()
            try:
                resp = await self.client.get(url, params=params, headers=req_headers)
            except (httpx.TimeoutException, httpx.TransportError):
                if attempt == MAX_ATTEMPTS - 1:
                    raise
                await asyncio.sleep(2.0 ** (attempt + 1))
                continue

            if resp.status_code == 304:
                return Response(304, "", str(resp.url), not_modified=True)
            if resp.status_code in RETRY_STATUSES and attempt < MAX_ATTEMPTS - 1:
                await asyncio.sleep(_retry_after(resp, attempt))
                continue
            if resp.status_code >= 400:
                raise HttpError(resp.status_code, str(resp.url), resp.text)

            if conditional and cache:
                etag = resp.headers.get("ETag")
                last_mod = resp.headers.get("Last-Modified")
                if etag or last_mod:
                    cache.put(cache_key, etag, last_mod)
            return Response(resp.status_code, resp.text, str(resp.url))
        raise RuntimeError("unreachable")

    async def aclose(self) -> None:
        await self.client.aclose()
