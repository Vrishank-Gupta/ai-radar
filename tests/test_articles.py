"""Article reading for the podcast: extraction, politeness, caching, and how much gets read."""

import asyncio
from datetime import UTC, datetime

import httpx

from radar import db
from radar.articles import article_text, extract, fetch_articles, looks_english, skip_reason
from radar.config import Profile
from radar.http import Http
from radar.models import Item
from radar.podcast.script import article_url, build_script, lead_words, top_stories

PARA = ("Agents are moving from demos to production, and the teams that ship them are learning "
        "that evaluation matters more than the choice of model. ")
ARTICLE = f"""<html><head><title>Agents in production</title></head><body>
<nav>Home · Blog · Pricing · Docs</nav>
<article><h1>Agents in production</h1>
<p>{PARA * 3}</p>
<figure><figcaption>Figure 1. A diagram.</figcaption></figure>
<p>{PARA * 3}</p>
<p>Subscribe to our newsletter</p>
<p>{PARA * 3}</p>
</article><footer>© 2026 Example · Privacy · Terms</footer></body></html>"""
PORTUGUESE = ("<html><body><article><p>" + "Com a conexão autorizada pelo app, você consulta conta e cartão "
              "e inicia pagamentos com sua IA. Cada pagamento chega ao app e só acontece depois da sua aprovação. " * 6
              + "</p></article></body></html>")


def test_extract_keeps_the_article_and_drops_page_furniture():
    text = extract(ARTICLE, "https://blog.example.com/agents")
    assert text and "evaluation matters" in text
    for junk in ("Figure 1", "Subscribe", "Privacy", "Pricing"):
        assert junk not in text


def test_non_english_pages_fall_back():
    assert not looks_english("Com a conexão autorizada pelo app, você consulta conta e cartão " * 10)
    assert extract(PORTUGUESE, "https://nubank.com.br/ia") is None
    assert looks_english(PARA * 5)


def test_skip_hosts():
    assert skip_reason("https://news.google.com/rss/articles/abc")
    assert skip_reason("https://arxiv.org/abs/2601.00001")
    assert skip_reason("https://example.com/report.pdf")
    assert skip_reason("https://blog.example.com/agents") is None


def test_lead_words_stops_at_a_sentence_end_and_skips_nav_strips():
    text = "One two three four. Five six seven eight.\nHome · Docs · Install now. Nine ten."
    assert lead_words(text, 3) == "One two three four."
    assert "Install" not in lead_words(text, 100)


def _client(pages: dict[str, tuple[int, str]], hits: list[str]) -> Http:
    def handler(req: httpx.Request) -> httpx.Response:
        hits.append(str(req.url))
        status, body = pages.get(str(req.url), (404, ""))
        return httpx.Response(status, text=body)
    return Http("AI-Radar/test", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def test_fetch_honours_robots_and_caches(tmp_path):
    conn = db.connect(":memory:")
    for i, url in enumerate(["https://ok.example/a", "https://private.example/b"]):
        db.upsert_item(conn, Item(source="x", source_item_id=str(i), url=url, title=f"t{i}"))
    ids = [r[0] for r in conn.execute("SELECT id FROM items ORDER BY id")]
    pages = {
        "https://ok.example/robots.txt": (200, "User-agent: *\nAllow: /\n"),
        "https://ok.example/a": (200, ARTICLE),
        "https://private.example/robots.txt": (200, "User-agent: *\nDisallow: /\n"),
        "https://private.example/b": (200, ARTICLE),
    }
    hits: list[str] = []
    targets = [(ids[0], "https://ok.example/a"), (ids[1], "https://private.example/b")]
    rep = asyncio.run(fetch_articles(conn, targets, user_agent="t", http=_client(pages, hits)))
    assert (rep.fetched, rep.blocked) == (1, 1)
    assert "https://private.example/b" not in hits                 # robots.txt said no: never requested
    assert "evaluation matters" in article_text(conn, ids[0])
    assert article_text(conn, ids[1]) is None

    hits.clear()
    rep = asyncio.run(fetch_articles(conn, targets, user_agent="t", http=_client(pages, hits)))
    assert rep.cached == 2 and hits == []                          # each page is read at most once


def test_story_reads_the_article_opening():
    conn = db.connect(":memory:")
    now = datetime.now(UTC)
    db.upsert_item(conn, Item(source="openai_news", source_item_id="1", url="https://e.com/1",
                              title="OpenAI ships agents", published_at=now, content_excerpt="Short blurb."))
    prof = Profile.model_validate({"companies_to_watch": ["OpenAI"], "keywords": {"medium": ["agents"]}})
    from radar.scoring import run_score
    from radar.config import Settings
    run_score(conn, Settings(contact_email="t@e.com", db_path=":memory:", digests_dir=".", score_model="x",
                             digest_model="y", anthropic_enabled=False), prof, [])
    (story,) = top_stories(conn, prof)
    assert article_url(story) == "https://e.com/1"
    conn.execute("INSERT INTO articles(item_id, url, fetched_at, status, text) VALUES (?,?,?,?,?)",
                 (story.item_id, story.url, "now", "ok", PARA * 20))
    long = build_script(conn, prof, story_words=60).transcript
    short = build_script(conn, prof, story_words=0).transcript
    assert "evaluation matters" in long and "evaluation matters" not in short
    assert 60 <= len(long.split()) - len(short.split()) <= 60 + len(PARA.split()) + 5


def test_full_article_stops_at_references_and_skips_code():
    from radar.articles import _clean
    paras = [PARA, "import numpy as np; x = np.zeros((3, 3)); print(x[0]) # {}", PARA, "References", "Smith et al. 2025."]
    out = _clean(paras)
    assert out == [PARA, PARA]


def test_story_words_setting():
    from radar.config import _story_words
    assert _story_words("full") is None and _story_words("") is None
    assert _story_words("800") == 800 and _story_words("0") == 0


def test_full_story_reads_everything():
    text = (PARA * 30).strip()
    assert lead_words(text, None).count("evaluation matters") == 30
    assert lead_words(text, 40).count("evaluation matters") < 30


def test_fair_cap_trims_only_outliers():
    from radar.podcast.script import fair_cap
    assert fair_cap([1000, 2000, 3000], 10_000) is None             # fits: everything read in full
    cap = fair_cap([1000, 2000, 20_000], 10_000)
    assert 1000 + 2000 + cap <= 10_000 and cap > 2000               # only the 20k-word outlier is cut


def test_episode_freeze(tmp_path, monkeypatch):
    from datetime import UTC, datetime
    from zoneinfo import ZoneInfo

    from radar import cli
    monkeypatch.setenv("RADAR_DIGESTS_DIR", str(tmp_path))
    today = datetime.now(UTC).astimezone(ZoneInfo("Asia/Kolkata")).date().isoformat()
    assert not cli._episode_frozen("00:00")                       # no episode yet: build it
    (tmp_path / "audio").mkdir()
    (tmp_path / "audio" / f"{today}.json").write_text("{}")
    assert cli._episode_frozen("00:00")                           # exists and past the freeze time: keep it
    assert not cli._episode_frozen("23:59") or datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%H:%M") >= "23:59"
