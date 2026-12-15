"""Storage, idempotent fetch (mocked HTTP), clustering, scoring and digest provenance. No network."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from radar import db
from radar.canonical import canonical_url
from radar.cluster import assign_clusters, normalize_title
from radar.config import Profile, Settings, SourceConfig
from radar.digest import run_digest
from radar.digest.render import resolve_refs
from radar.digest.select import select
from radar.fetch import run_fetch
from radar.http import Http
from radar.models import Item
from radar.scoring import run_score
from radar.scoring.llm import ItemScore
from radar.scoring.rules import rule_score

FX = Path(__file__).parent / "fixtures"
NOW = datetime.now(UTC)


@pytest.fixture
def conn():
    return db.connect(":memory:")


@pytest.fixture
def settings(tmp_path):
    return Settings(contact_email="t@example.com", db_path=tmp_path / "t.db", digests_dir=tmp_path / "digests",
                    score_model="claude-haiku-5-5", digest_model="claude-sonnet-5-5", anthropic_enabled=False)


def profile(**kw):
    base = dict(competitors=["Acme"], companies_to_watch=["OpenAI"], keywords={"high": ["support copilot"],
                "medium": ["agents"], "exclude": ["crypto"]}, digest={"cadence": "weekly", "max_items": 5})
    base.update(kw)
    return Profile.model_validate(base)


def item(i, url, title, source="s", **kw):
    return Item(source=source, source_item_id=str(i), url=url, title=title, published_at=NOW, **kw)


# ---------- canonical URLs ----------

@pytest.mark.parametrize("a,b", [
    ("https://www.example.com/post/?utm_source=x&utm_medium=y#frag", "https://example.com/post"),
    ("http://example.com/a?ref=hn&id=3", "https://example.com/a?id=3"),
    ("https://huggingface.co/papers/2612.15773", "https://arxiv.org/abs/2612.15773"),
    ("https://arxiv.org/pdf/2612.15773v2", "https://arxiv.org/abs/2612.15773"),
    ("https://youtu.be/abc123", "https://youtube.com/watch?v=abc123"),
    ("https://www.youtube.com/watch?v=abc123&t=30s", "https://youtube.com/watch?v=abc123"),
])
def test_canonical(a, b):
    assert canonical_url(a) == b


# ---------- upsert / idempotency ----------

def test_upsert_idempotent_and_merges_sources(conn):
    assert db.upsert_item(conn, item(1, "https://x.com/a?utm_source=hn", "Launch", "hn", engagement={"points": 5}))
    assert not db.upsert_item(conn, item(1, "https://x.com/a", "Launch", "hn", engagement={"points": 50}))
    assert not db.upsert_item(conn, item("g1", "https://www.x.com/a/", "Launch", "rss"))
    assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM item_sources").fetchone()[0] == 2
    eng = json.loads(conn.execute("SELECT engagement FROM items").fetchone()[0])
    assert eng["points"] == 50


def _mock_transport():
    feed = (FX / "rss_feed.xml").read_text(encoding="utf-8")
    hf = (FX / "hf_trending.json").read_text(encoding="utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        if "feed" in request.url.path:
            if request.headers.get("If-None-Match") == '"v1"':
                return httpx.Response(304)
            return httpx.Response(200, text=feed, headers={"ETag": '"v1"'})
        if "api/models" in request.url.path:
            return httpx.Response(200, text=hf)
        return httpx.Response(500)
    return httpx.MockTransport(handler)


def test_fetch_twice_is_idempotent_and_isolates_failures(conn, settings):
    sources = [
        SourceConfig(id="blog", type="rss", params={"url": "https://e.com/feed", "max_age_days": 3650}),
        SourceConfig(id="trend", type="hf_trending"),
        SourceConfig(id="broken", type="rss", params={"url": "https://e.com/boom"}),
    ]

    async def go():
        http = Http("test", client=httpx.AsyncClient(transport=_mock_transport()))
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("radar.http.asyncio.sleep", lambda *_: asyncio.sleep(0))
            return await run_fetch(conn, settings, profile(), sources, force=True, http=http)

    first = {r.id: r for r in asyncio.run(go())}
    assert first["blog"].status == "ok" and first["blog"].new == 3
    assert first["broken"].status == "error"          # one failing source...
    assert first["trend"].status == "ok"              # ...never breaks the others
    second = {r.id: r for r in asyncio.run(go())}
    assert second["blog"].status == "not_modified" and second["blog"].new == 0   # ETag honoured
    assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 3
    assert conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0] == 1   # unchanged snapshot not re-saved
    statuses = [r[0] for r in conn.execute("SELECT status FROM fetch_log ORDER BY id")]
    assert statuses.count("error") == 2


# ---------- clustering ----------

def test_normalize_title():
    assert normalize_title("Show HN: Foo bar - The Verge") == "foo bar"


def test_clustering_groups_near_duplicates(conn):
    db.upsert_item(conn, item(1, "https://a.com/1", "OpenAI releases GPT-6.3 Astra with lower prices"))
    db.upsert_item(conn, item(2, "https://b.com/2", "OpenAI releases GPT-6.3 Astra, with lower prices"))
    db.upsert_item(conn, item(3, "https://c.com/3", "Completely unrelated story about databases"))
    assert assign_clusters(conn) == 1
    cids = [r[0] for r in conn.execute("SELECT cluster_id FROM items ORDER BY id")]
    assert cids[0] == cids[1] != cids[2]
    assert assign_clusters(conn) == 0  # idempotent


# ---------- rules ----------

def test_rules():
    p = profile()
    cfg = SourceConfig(id="x", type="rss")
    hit = rule_score(title="Acme ships a support copilot", text="", engagement={}, tags=[], source_cfg=cfg,
                     n_sources=2, profile=p)
    assert hit.passes and hit.category_hint == "competitor" and hit.score >= 60
    miss = rule_score(title="Gardening tips", text="", engagement={}, tags=[], source_cfg=cfg, n_sources=1, profile=p)
    assert not miss.passes
    excl = rule_score(title="Acme crypto token", text="", engagement={}, tags=[], source_cfg=cfg, n_sources=1, profile=p)
    assert excl.excluded and not excl.passes
    front = rule_score(title="Gardening tips", text="", engagement={}, tags=[],
                       source_cfg=SourceConfig(id="hn_top", type="hn_top"), n_sources=1, profile=p)
    assert front.passes  # HN front page always goes to the LLM


def test_lab_blog_gets_no_bonus_for_naming_its_own_company():
    p = profile(companies_to_watch=["OpenAI"])
    lab = SourceConfig(id="openai_news", type="rss", params={"group": "lab_blog"})
    news = SourceConfig(id="n", type="rss")
    kw = dict(title="OpenAI holiday activities", text="", engagement={}, tags=[], n_sources=1, profile=p)
    assert not any(r.startswith("company") for r in rule_score(source_cfg=lab, **kw).reasons)
    assert any(r.startswith("company") for r in rule_score(source_cfg=news, **kw).reasons)


def test_unupvoted_hn_search_hits_are_halved():
    p = profile(keywords={"high": ["AI agents"]})
    cfg = SourceConfig(id="hn_algolia", type="hn_algolia")
    kw = dict(title="Thoughts on AI agents?", text="", tags=[], source_cfg=cfg, profile=p)
    quiet = rule_score(engagement={"points": 2}, n_sources=1, **kw)
    liked = rule_score(engagement={"points": 50}, n_sources=1, **kw)
    assert quiet.score * 2 <= liked.score and any("HN pts" in r for r in quiet.reasons)


def test_acronym_matching_is_case_sensitive():
    p = profile(keywords={"medium": ["RAG"]})
    cfg = SourceConfig(id="x", type="rss")
    assert rule_score(title="Better RAG pipelines", text="", engagement={}, tags=[], source_cfg=cfg,
                      n_sources=1, profile=p).reasons
    assert not rule_score(title="A rag doll", text="", engagement={}, tags=[], source_cfg=cfg,
                          n_sources=1, profile=p).reasons


# ---------- scoring with a fake LLM ----------

class FakeScorer:
    def __init__(self):
        self.calls = 0
        self.usage = SimpleNamespace(record=lambda *a: None, summary=lambda: "fake", cost_usd=0.0)

    def request_preview(self, rows):
        return "system", json.dumps([r["id"] for r in rows])

    def score(self, rows):
        self.calls += 1
        return {r["id"]: ItemScore(id=r["id"], relevance_score=80, category="competitor",
                                   relevance_reason="Acme is a competitor.") for r in rows}


def test_score_llm_path_batches_and_filters(conn, settings):
    for i in range(25):
        db.upsert_item(conn, item(i, f"https://a.com/{i}", f"Acme launches thing number {i}"))
    db.upsert_item(conn, item(99, "https://a.com/x", "Gardening tips"))
    db.upsert_item(conn, Item(source="s", source_item_id="old", url="https://a.com/old", title="Acme old news",
                              published_at=NOW - timedelta(days=60)))
    fake = FakeScorer()
    rep = run_score(conn, settings, profile(), [], use_llm=True, scorer=fake)
    assert rep.llm_scored == 25 and fake.calls == 2   # 20 + 5
    assert rep.filtered == 1 and rep.stale == 1
    # dry run sends nothing and writes nothing
    db.upsert_item(conn, item(200, "https://a.com/new", "Acme again"))
    fake2 = FakeScorer()
    run_score(conn, settings, profile(), [], use_llm=True, scorer=fake2, dry_run=True)
    assert fake2.calls == 0
    assert conn.execute("SELECT score_status FROM items WHERE url='https://a.com/new'").fetchone()[0] == "pending"


def test_free_mode_scores_with_rules(conn, settings):
    db.upsert_item(conn, item(1, "https://a.com/1", "Acme launches support copilot"))
    rep = run_score(conn, settings, profile(), [])
    assert rep.rules_only == 1
    row = conn.execute("SELECT score_status, relevance_score, category FROM items").fetchone()
    assert row[0] == "rules_only" and row[1] > 0 and row[2] == "competitor"


# ---------- digest provenance ----------

def _scored_db(conn, settings):
    db.upsert_item(conn, item(1, "https://a.com/1", "Acme launches support copilot", "hn",
                              discussion_url="https://news.ycombinator.com/item?id=1"))
    db.upsert_item(conn, item(2, "https://a.com/1?utm_source=x", "Acme launches support copilot", "rss"))
    run_score(conn, settings, profile(), [])


def test_template_digest_links_every_bullet(conn, settings):
    _scored_db(conn, settings)
    rep = run_digest(conn, settings, profile())
    md = rep.path.read_text(encoding="utf-8")
    assert md.startswith("# AI Radar: week of")
    assert "covered by 2 sources" in md
    for line in md.splitlines():
        if line.startswith("- **"):
            assert "](http" in line


def test_resolve_refs_links_and_drops_unbacked(conn, settings):
    _scored_db(conn, settings)
    d = select(conn, profile())
    md, warnings = resolve_refs("## What shipped\n- **Acme**: x [I1]\n- **Made up**: y [I99]\n- uncited claim", d)
    assert "https://a.com/1" in md
    assert "Made up" not in md and "uncited claim" not in md
    assert "I99" in warnings


def test_llm_digest_with_fake_client(conn, settings):
    _scored_db(conn, settings)

    class Stream:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get_final_message(self):
            return SimpleNamespace(
                stop_reason="end_turn",
                content=[SimpleNamespace(type="text", text="# AI Radar\n\n## What shipped\n- **Acme**: x [I1]")],
                usage=SimpleNamespace(input_tokens=1000, output_tokens=200,
                                      cache_read_input_tokens=0, cache_creation_input_tokens=0))

    sent = {}

    def stream(**kw):
        sent.update(kw)
        return Stream()

    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(stream=stream)))
    rep = run_digest(conn, settings, profile(), use_llm=True, client=client)
    assert rep.mode == "llm" and rep.cost_usd > 0
    assert sent["fallbacks"] == "default" and sent["model"] == "claude-sonnet-5-5"
    assert "https://a.com/1" in rep.path.read_text(encoding="utf-8")
