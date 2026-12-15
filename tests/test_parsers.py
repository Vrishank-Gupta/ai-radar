"""Parser tests against recorded fixtures. No network."""

import json
from pathlib import Path

from radar.sources.catalogs import parse_hf_trending, parse_openrouter
from radar.sources.feeds import parse_feed, parse_github_releases, parse_google_news
from radar.sources.hn import parse_algolia, parse_hn_item
from radar.sources.papers import arxiv_id, parse_arxiv, parse_hf_papers

FX = Path(__file__).parent / "fixtures"


def load_json(name):
    return json.loads((FX / name).read_text(encoding="utf-8"))


def text(name):
    return (FX / name).read_text(encoding="utf-8")


def test_hn_algolia():
    items = parse_algolia(load_json("hn_algolia.json"), "hn_algolia", "agents")
    assert len(items) == 5
    it = items[0]
    assert it.source_item_id and it.title and it.url.startswith("http")
    assert it.discussion_url.startswith("https://news.ycombinator.com/item?id=")
    assert {"points", "comments"} <= it.engagement.keys()
    assert it.published_at is not None and it.published_at.tzinfo is not None
    assert "q:agents" in it.tags


def test_hn_item():
    it = parse_hn_item(load_json("hn_item.json"), "hn_top")
    assert it is not None and it.title
    assert parse_hn_item({"type": "comment", "id": 1}, "hn_top") is None
    assert parse_hn_item(None, "hn_top") is None


def test_hn_ask_without_url_uses_discussion():
    it = parse_hn_item({"type": "story", "id": 7, "title": "Ask HN: x", "time": 1}, "hn_top")
    assert it.url == "https://news.ycombinator.com/item?id=7"


def test_arxiv():
    items = parse_arxiv(text("arxiv.xml"), "arxiv")
    assert len(items) == 3
    assert all(i.url.startswith("https://arxiv.org/abs/") and "v" not in i.source_item_id[-3:] for i in items)
    assert all(i.summary_raw and i.published_at for i in items)
    assert arxiv_id("http://arxiv.org/abs/2612.19037v2") == "2612.19037"


def test_hf_papers():
    items = parse_hf_papers(load_json("hf_daily_papers.json"), "hf_daily_papers")
    assert len(items) == 4
    assert all(i.url.startswith("https://huggingface.co/papers/") for i in items)
    assert all("upvotes" in i.engagement for i in items)


def test_rss_and_atom():
    rss = parse_feed(text("rss_feed.xml"), "openai_news", ["lab_blog"])
    atom = parse_feed(text("atom_feed.xml"), "simon_willison")
    yt = parse_feed(text("youtube.xml"), "yt_openai")
    for items in (rss, atom, yt):
        assert items and all(i.title and i.url.startswith("http") and i.published_at for i in items)
    assert rss[0].tags == ["lab_blog"]
    assert all(len(i.content_excerpt or "") <= 2000 for i in atom)


def test_rss_max_age_filters_old_entries():
    assert parse_feed(text("rss_feed.xml"), "x", max_age_days=0) == []


def test_google_news_strips_publisher():
    items = parse_google_news(text("google_news.xml"), "google_news", "OpenAI")
    assert items
    for i in items:
        assert i.author  # publisher name
        assert not i.title.endswith(f" - {i.author}")
        assert "q:OpenAI" in i.tags


def test_github_releases():
    items = parse_github_releases(text("github_releases.xml"), "github_releases", "anthropics/anthropic-sdk-python")
    assert len(items) == 3
    assert all("release" in i.tags and "repo:anthropics/anthropic-sdk-python" in i.tags for i in items)


def test_hf_trending_snapshot():
    snap = parse_hf_trending(load_json("hf_trending.json"))
    assert [m["rank"] for m in snap] == list(range(1, len(snap) + 1))
    assert all("/" in m["id"] for m in snap)


def test_openrouter_snapshot():
    snap = parse_openrouter(load_json("openrouter_models.json"))
    assert len(snap) == 6
    m = next(iter(snap.values()))
    assert {"name", "context_length", "prompt", "completion"} <= m.keys()
    assert m["prompt"] is None or isinstance(m["prompt"], float)
