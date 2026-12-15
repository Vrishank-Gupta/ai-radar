"""Podcast RSS feeds, shared by the live web app and the static (cloud) site.

- episodes_xml: one item per day, with Podlove chapters (each story is a named chapter).
- stories_xml:  Android Auto-first: one short track per story. With AntennaPod's queue sorted
  "newest first", playback goes today 01 -> 13, then older unplayed days 01 -> 13."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from xml.sax.saxutils import escape

STORIES_DAYS = 7     # a missed day still reaches the phone; played stories never come back
EPISODES_MAX = 30
_Q = {'"': "&quot;"}


def _tag(title: str) -> str:
    """Short content hash: if a day's episode is regenerated, changed stories get new guids,
    so podcast apps don't keep playing the stale audio they already downloaded."""
    return hashlib.sha1(title.encode("utf-8")).hexdigest()[:6]


def _mmss(seconds: float) -> str:
    m, s = divmod(int(seconds or 0), 60)
    return f"{m}:{s:02d}"


def _npt(seconds: float) -> str:
    h, rem = divmod(int(seconds), 3600)
    m, sec = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{sec:02d}.{int((seconds % 1) * 1000):03d}"


def _channel(base: str, title: str, description: str, items: list[str], home: str) -> str:
    cover = f"{base}/static/cover-1400.png"
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd" xmlns:psc="http://podlove.org/simple-chapters">
<channel>
  <title>{escape(title)}</title>
  <link>{escape(home)}</link>
  <description>{escape(description)}</description>
  <language>en</language>
  <itunes:author>AI Radar</itunes:author>
  <itunes:image href="{escape(cover)}"/>
  <itunes:explicit>false</itunes:explicit>
  <itunes:category text="Technology"/>
  <image><url>{escape(cover)}</url><title>{escape(title)}</title><link>{escape(home)}</link></image>
  {''.join(items)}
</channel>
</rss>"""


def stories_xml(episodes: list[dict], base: str, home: str | None = None) -> str:
    cover = f"{base}/static/cover-1400.png"
    items = []
    for e in episodes[:STORIES_DAYS]:
        day0 = datetime.fromisoformat(e["date"]).replace(hour=1, tzinfo=UTC)
        for c in e.get("clips", []):
            # Within a day story 01 gets the latest timestamp, and any later day is newer than all
            # of these, so "newest first" == today 01, 02, ... then yesterday 01, 02, ...
            pub = day0 + timedelta(minutes=500 - c["n"])
            link = f"<link>{escape(c['url'])}</link>" if c.get("url") else ""
            items.append(f"""<item>
  <title>{escape(c['title'])}</title>
  <guid isPermaLink="false">ai-radar-{e['date']}-{c['n']:02d}-{_tag(c['title'])}</guid>
  <pubDate>{format_datetime(pub)}</pubDate>
  <enclosure url="{escape(base)}/audio/{c['file']}" length="{c['bytes']}" type="audio/mpeg"/>
  <itunes:duration>{int(c['duration_s'])}</itunes:duration>
  <itunes:episode>{c['n']}</itunes:episode>
  <itunes:image href="{escape(cover)}"/>
  {link}
  <description>{escape(c['full_title'] + (' — ' + c['url'] if c.get('url') else ''))}</description>
</item>""")
    return _channel(base, "AI Radar · Stories", "Today's AI news, one story per track.", items,
                    home or f"{base}/listen")


def episodes_xml(episodes: list[dict], base: str, home: str | None = None) -> str:
    cover = f"{base}/static/cover-1400.png"
    items = []
    for e in episodes[:EPISODES_MAX]:
        pub = datetime.fromisoformat(e["date"]).replace(hour=1, tzinfo=UTC)
        chapters = e.get("chapters", [])
        notes = "\n".join(f"{_mmss(ch['start_s'])} {ch['title']}" + (f" {ch['url']}" if ch.get("url") else "")
                          for ch in chapters)
        psc = "".join(
            f'<psc:chapter start="{_npt(ch["start_s"])}" title="{escape(ch["title"][:120], _Q)}"'
            + (f' href="{escape(ch["url"], _Q)}"' if ch.get("url") else "") + "/>"
            for ch in chapters)
        items.append(f"""<item>
  <title>{escape(e['title'])}</title>
  <guid isPermaLink="false">ai-radar-{e['date']}</guid>
  <pubDate>{format_datetime(pub)}</pubDate>
  <enclosure url="{escape(base)}/audio/{e['file']}" length="{e['bytes']}" type="audio/mpeg"/>
  <itunes:duration>{int(e.get('duration_s') or 0)}</itunes:duration>
  <itunes:image href="{escape(cover)}"/>
  <itunes:episodeType>full</itunes:episodeType>
  <itunes:explicit>false</itunes:explicit>
  <description>{escape(notes)}</description>
  <psc:chapters version="1.2">{psc}</psc:chapters>
</item>""")
    return _channel(base, "AI Radar", "Your personal daily AI briefing.", items, home or f"{base}/listen")
