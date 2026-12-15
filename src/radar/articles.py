"""Full article text for the podcast's top stories.

Runs where the radar runs (the cloud job or your laptop), never on the phone: the phone only gets
the finished audio. About 10 page loads a day, with the same User-Agent and politeness rules as
the sources: robots.txt is honoured, one request per host every 2 seconds, nothing retried hard.
Text is cached in the `articles` table so a page is fetched at most once."""

from __future__ import annotations

import asyncio
import re
import sqlite3
from dataclasses import dataclass
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

from radar.db import now_iso
from radar.http import Http, HttpError, RateLimiter

# Hosts where the page is not the article (redirects, abstracts we already have, video, social).
SKIP_HOSTS = ("news.google.com", "arxiv.org", "youtube.com", "youtu.be", "x.com", "twitter.com",
              "github.com", "reddit.com", "openrouter.ai")
MIN_CHARS = 400          # less than this is a stub, paywall or cookie wall: fall back to the feed text
MAX_CHARS = 120_000      # about 20,000 words (2 hours of audio): enough for any article, not for a book
EXTRACT_VERSION = 2      # bump to re-read cached pages after changing extraction
PER_HOST_RATE = 0.5      # requests per second per host

_EN = set("the a an and or of to in on for with is are was were be it this that as by from at not you we they "
          "can will has have more your our their its but if about how what which".split())
_JUNK = re.compile(r"^(figure|fig\.|image|photo|source|credit|editor[’']s note|author[’']s note|related|read more|"
                   r"subscribe|share this|sign up|advertisement)\b", re.I)
# Where the article proper ends: everything after is references, bios, comments or links.
_END = re.compile(r"^(references|footnotes|notes|acknowledg(e)?ments?|about the authors?|related (posts|articles|reading)|"
                  r"further reading|comments|bibliography|citation|cite this)\b", re.I)
_CODE = re.compile(r"[{}();=<>\[\]$#]|^\s*(import|from|def|class|return|const|let|var|pip|npm|curl)\b")


def looks_english(text: str) -> bool:
    words = re.findall(r"[a-z]+", text.lower())[:400]
    return len(words) >= 40 and sum(w in _EN for w in words) / len(words) >= 0.12


def _clean(paras: list[str]) -> list[str]:
    out = []
    for p in paras:
        if out and _END.match(p) and len(p.split()) < 8:  # a closing section heading: the article is over
            break
        if len(_CODE.findall(p)) > max(3, len(p) / 25):    # code blocks don't survive being read aloud
            continue
        p = re.sub(r"^[-*•·]\s+", "", p)                 # list bullets
        if _JUNK.match(p) or p.count(" · ") >= 2:          # captions, notes, nav strips
            continue
        if len(p.split()) < 8 and not p.endswith((".", "!", "?", ":")):  # headings, button labels
            continue
        out.append(p)
    return out


@dataclass
class ArticleReport:
    fetched: int = 0
    cached: int = 0
    skipped: int = 0
    blocked: int = 0
    failed: int = 0

    def __str__(self) -> str:
        return (f"articles: fetched={self.fetched} cached={self.cached} skipped={self.skipped} "
                f"robots_blocked={self.blocked} failed={self.failed}")


def extract(html: str, url: str) -> str | None:
    import warnings

    warnings.filterwarnings("ignore", message="SOCKS support")  # urllib3 note via trafilatura; we use httpx
    import trafilatura

    text = trafilatura.extract(html, url=url, include_comments=False, include_tables=False,
                               include_links=False, include_images=False)
    if not text:
        return None
    kept, size = [], 0
    for p in _clean([p.strip() for p in text.split("\n") if p.strip()]):
        if size + len(p) > MAX_CHARS:
            break
        kept.append(p)
        size += len(p) + 1
    out = "\n".join(kept)
    # The voice is English-only: a page in another language falls back to the feed's text.
    return out if len(out) >= MIN_CHARS and looks_english(out) else None


def skip_reason(url: str) -> str | None:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        return "not http"
    host = parts.hostname or ""
    if any(host == h or host.endswith("." + h) for h in SKIP_HOSTS):
        return f"skipped host {host}"
    if re.search(r"\.(pdf|mp3|mp4|zip|png|jpe?g)$", parts.path, re.I):
        return "not a web page"
    return None


def article_text(conn: sqlite3.Connection, item_id: int) -> str | None:
    row = conn.execute("SELECT text FROM articles WHERE item_id=? AND status='ok'", (item_id,)).fetchone()
    return row[0] if row else None


class _Robots:
    def __init__(self, http: Http, agent: str) -> None:
        self.http, self.agent = http, agent
        self._cache: dict[str, RobotFileParser | None] = {}

    async def allowed(self, url: str, limiter: RateLimiter) -> bool:
        parts = urlsplit(url)
        base = f"{parts.scheme}://{parts.netloc}"
        if base not in self._cache:
            rp: RobotFileParser | None = RobotFileParser()
            try:
                resp = await self.http.get(f"{base}/robots.txt", limiter=limiter, conditional=False)
                rp.parse(resp.text.splitlines())
            except HttpError as e:
                rp = None if e.status in (404, 410) else rp  # no robots.txt: allowed
                if rp is not None:
                    rp.parse(["User-agent: *", "Disallow: /"])  # 401/403/5xx: stay away
            except Exception:  # noqa: BLE001 (network trouble: be conservative)
                rp.parse(["User-agent: *", "Disallow: /"])
            self._cache[base] = rp
        rp = self._cache[base]
        return True if rp is None else rp.can_fetch(self.agent, url)


async def fetch_articles(conn: sqlite3.Connection, targets: list[tuple[int, str]], *, user_agent: str,
                         http: Http | None = None) -> ArticleReport:
    """targets: (item_id, url) for the stories about to be read out."""
    rep = ArticleReport()
    own = http is None
    http = http or Http(user_agent, timeout=20.0)
    robots = _Robots(http, "AI-Radar")
    try:
        for item_id, url in targets:
            if conn.execute("SELECT 1 FROM articles WHERE item_id=? AND version>=?",
                            (item_id, EXTRACT_VERSION)).fetchone():
                rep.cached += 1
                continue
            status, text = "ok", None
            if reason := skip_reason(url):
                status, text = "skipped", reason
                rep.skipped += 1
            else:
                limiter = http.limiter(f"article:{urlsplit(url).hostname}", PER_HOST_RATE)
                try:
                    if not await robots.allowed(url, limiter):
                        status, text = "robots", None
                        rep.blocked += 1
                    else:
                        resp = await http.get(url, limiter=limiter, conditional=False,
                                              headers={"Accept": "text/html,application/xhtml+xml"})
                        text = await asyncio.to_thread(extract, resp.text, resp.url)
                        if text:
                            rep.fetched += 1
                        else:
                            status = "no_text"
                            rep.failed += 1
                except Exception as e:  # noqa: BLE001 (one bad page never blocks the episode)
                    status, text = "error", str(e)[:200]
                    rep.failed += 1
            conn.execute("INSERT OR REPLACE INTO articles(item_id, url, fetched_at, status, text, version) "
                         "VALUES (?,?,?,?,?,?)", (item_id, url, now_iso(), status, text, EXTRACT_VERSION))
            conn.commit()
    finally:
        if own:
            await http.aclose()
    return rep
