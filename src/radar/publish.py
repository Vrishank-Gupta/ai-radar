"""`radar publish`: build a static, read-only site for free hosting (GitHub Pages).

    site/
      index.html               player + car setup + today's top stories + latest digest
      podcast.xml              full daily episodes with chapters
      podcast/stories.xml      Android Auto feed: one track per story
      audio/...                MP3s for the last N days
      static/...               css, js, icons, cover art

All links are relative, so it works at https://<user>.github.io/<repo>/ as well as at a domain root.
"""

from __future__ import annotations

import shutil
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from radar import db
from radar.config import Settings
from radar.podcast import audio_dir, feeds, list_episodes
from radar.web.app import CATEGORY_LABELS, HERE, card_query, fmt_duration, render_markdown, time_ago, to_card
from radar.podcast.script import source_name

TOP_STORIES = 25


def prune_audio(settings: Settings, keep_days: int) -> int:
    """Delete episodes older than keep_days (the cloud cache only needs a week)."""
    cutoff = date.today() - timedelta(days=keep_days)
    removed = 0
    d = audio_dir(settings)
    for meta in d.glob("*.json"):
        try:
            day = date.fromisoformat(meta.stem)
        except ValueError:
            continue
        if day < cutoff:
            for p in (meta, meta.with_suffix(".mp3")):
                p.unlink(missing_ok=True)
            shutil.rmtree(d / "clips" / meta.stem, ignore_errors=True)
            removed += 1
    return removed


def _top_stories(settings: Settings, days: int = 2) -> list[dict]:
    conn = db.connect(settings.db_path)
    since = (datetime.now(UTC) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")
    rows = conn.execute(card_query("AND COALESCE(i.published_at, i.fetched_at) >= ?")
                        + " ORDER BY i.relevance_score DESC, i.published_at DESC LIMIT 300", (since,)).fetchall()
    seen, cards = set(), []
    for r in rows:
        if r["cid"] not in seen:
            seen.add(r["cid"])
            cards.append(to_card(r))
        if len(cards) >= TOP_STORIES:
            break
    return cards


def build_site(settings: Settings, out: Path, base_url: str, *, keep_days: int = 7) -> dict:
    base = base_url.rstrip("/")
    if out.exists():
        shutil.rmtree(out)
    (out / "podcast").mkdir(parents=True)
    shutil.copytree(HERE / "static", out / "static",
                    ignore=shutil.ignore_patterns("sw.js", "manifest.webmanifest"))
    (out / ".nojekyll").write_text("")  # serve files as-is

    cutoff = (date.today() - timedelta(days=keep_days)).isoformat()
    episodes = [e for e in list_episodes(settings) if e["date"] >= cutoff]
    src = audio_dir(settings)
    for e in episodes:
        (out / "audio").mkdir(exist_ok=True)
        shutil.copy2(src / e["file"], out / "audio" / e["file"])
        if (src / "clips" / e["date"]).exists():
            shutil.copytree(src / "clips" / e["date"], out / "audio" / "clips" / e["date"])

    (out / "podcast.xml").write_text(feeds.episodes_xml(episodes, base, home=f"{base}/"), encoding="utf-8")
    (out / "podcast" / "stories.xml").write_text(feeds.stories_xml(episodes, base, home=f"{base}/"),
                                                 encoding="utf-8")

    digests = sorted(settings.digests_dir.glob("*.md"), reverse=True) if settings.digests_dir.exists() else []
    env = Environment(loader=FileSystemLoader(HERE / "templates"), autoescape=select_autoescape(["html"]))
    env.filters.update(ago=time_ago, duration=fmt_duration,
                       source_name=lambda s: source_name(s).removeprefix("the ").strip())
    html = env.get_template("site.html").render(
        current=episodes[0] if episodes else None, episodes=episodes, cards=_top_stories(settings),
        CATEGORY_LABELS=CATEGORY_LABELS, digest_name=digests[0].stem if digests else None,
        digest_html=render_markdown(digests[0].read_text(encoding="utf-8")) if digests else None,
        stories_url=f"{base}/podcast/stories.xml", feed_url=f"{base}/podcast.xml",
        built_at=datetime.now(UTC).strftime("%d %b %Y, %H:%M UTC"))
    (out / "index.html").write_text(html, encoding="utf-8")
    return {"episodes": len(episodes), "out": str(out)}
