"""Podcast script, ID3 tags, synthesis (fake voice), and the web UI. No network, no real TTS."""

import json
import struct
import xml.etree.ElementTree as ET
from datetime import UTC, datetime

import numpy as np
import pytest
from fastapi.testclient import TestClient

from radar import db
from radar.config import Profile, Settings
from radar.models import Item
from radar.podcast import list_episodes, make_episode
from radar.podcast.id3 import build_tag, strip_existing
from radar.podcast.script import build_script, first_sentences, for_voice, model_name, speakable
from radar.scoring import run_score

NOW = datetime.now(UTC)


def profile():
    return Profile.model_validate({"competitors": ["Acme"], "companies_to_watch": ["OpenAI"],
                                   "keywords": {"medium": ["agents"]}})


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("RADAR_DB_PATH", str(tmp_path / "r.db"))
    monkeypatch.setenv("RADAR_DIGESTS_DIR", str(tmp_path / "digests"))
    monkeypatch.setenv("RADAR_LLM", "off")
    settings = Settings(contact_email="t@e.com", db_path=tmp_path / "r.db", digests_dir=tmp_path / "digests",
                        score_model="x", digest_model="y", anthropic_enabled=False)
    conn = db.connect(settings.db_path)
    for i, t in enumerate(["Acme launches agents platform", "OpenAI ships new API for agents",
                           "Acme raises $40M for support copilots"]):
        db.upsert_item(conn, Item(source="openai_news", source_item_id=str(i), url=f"https://e.com/{i}", title=t,
                                  published_at=NOW, content_excerpt=f"{t}. It does useful things. More detail here."))
    db.upsert_item(conn, Item(source="hn_top", source_item_id="h", url="https://e.com/0", title="Acme launches agents platform",
                              published_at=NOW, discussion_url="https://news.ycombinator.com/item?id=1",
                              engagement={"points": 200, "comments": 80}))
    run_score(conn, settings, profile(), [])
    db.save_events(conn, "openrouter_models", [{"kind": "new_model", "key": "acme/m1", "url": "https://openrouter.ai/acme/m1",
                                                "data": {"name": "Acme: M1", "prompt_per_m": 0.5, "completion_per_m": 2}}])
    conn.commit()
    return settings, conn


# ---------- spoken text ----------

def test_speakable():
    assert speakable("Show HN: An LLM API for $5M") == "An LLM API for 5 million dollars"   # transcript keeps acronyms
    assert speakable("see https://x.com/a now") == "see now"
    assert speakable("input/output and openai/openai-python") == "input or output and openai python"
    assert model_name("DeepSeek: DeepSeek V4") == "DeepSeek V4"
    assert first_sentences("One. Two. Three.", 2) == "One. Two."


def test_script_structure(env):
    settings, conn = env
    s = build_script(conn, profile(), days=1)
    kinds = [seg.kind for seg in s.segments]
    assert kinds[0] == "intro" and kinds[-1] == "outro"
    assert "story" in kinds and "event" in kinds
    assert "covered by 2 sources" in s.transcript       # same URL from openai_news + hn_top
    assert "M1" in s.transcript and "Acme: M1" not in s.transcript
    assert all(seg.url for seg in s.segments if seg.kind == "story")   # provenance per story
    assert "http" not in s.transcript


def test_empty_day_script(tmp_path):
    conn = db.connect(":memory:")
    s = build_script(conn, profile(), days=1)
    assert len(s.segments) == 1 and "nothing new" in s.transcript


# ---------- ID3 ----------

def test_id3_chapters_roundtrip():
    tag = build_tag(title="T", artist="A", album="B", year="2026", total_ms=10_000, cover_png=b"\x89PNG",
                    chapters=[{"start_s": 0, "title": "One", "url": "https://e.com"}, {"start_s": 4.5, "title": "Two"}])
    assert tag[:3] == b"ID3" and tag[3] == 3
    size = (tag[6] << 21) | (tag[7] << 14) | (tag[8] << 7) | tag[9]
    assert size == len(tag) - 10
    i = tag.rindex(b"CHAP") + 10 + len(b"ch1\x00")  # last CHAP frame = chapter 2
    start, end = struct.unpack(">II", tag[i:i + 8])
    assert (start, end) == (4500, 10_000)
    assert b"CTOC" in tag and b"APIC" in tag and b"WXXX" in tag
    assert strip_existing(tag + b"AUDIO") == b"AUDIO"


# ---------- episode synthesis with a fake voice ----------

class FakeSpeaker:
    sample_rate = 24000
    voice = "fake"

    def say(self, text):
        return np.full(int(self.sample_rate * 0.05 * max(1, len(text.split()))), 0.1, dtype=np.float32)


def test_make_episode(env):
    settings, conn = env
    ep = make_episode(conn, settings, profile(), speaker=FakeSpeaker(), log=lambda *_: None)
    data = ep.mp3.read_bytes()
    assert data[:3] == b"ID3" and len(data) > 5000
    meta = json.loads(ep.meta.read_text(encoding="utf-8"))
    starts = [c["start_s"] for c in meta["chapters"]]
    assert starts == sorted(starts) and meta["duration_s"] > starts[-1]
    assert list_episodes(settings)[0]["file"] == ep.mp3.name
    # Car-first chapter plan: rundown first, stories by title, all model moves in one chapter.
    titles = [c["title"] for c in meta["chapters"]]
    assert titles[0] == "Today's rundown" and starts[0] == 0
    assert titles.count("Model & pricing moves") == 1
    assert "Acme launches agents platform" in titles
    # One playable, tagged track per chapter, numbered in listening order, short enough for a car screen.
    clips = meta["clips"]
    assert len(clips) == len(meta["chapters"])
    assert [c["n"] for c in clips] == list(range(1, len(clips) + 1))
    assert all(len(c["title"]) <= 66 and c["title"].startswith(f"{c['n']:02d} · ") for c in clips)
    first = settings.digests_dir / "audio" / clips[0]["file"]
    assert first.read_bytes()[:3] == b"ID3"
    assert abs(sum(c["duration_s"] for c in clips) - meta["duration_s"]) < 0.5   # nothing lost between tracks


def test_car_title():
    from radar.podcast import car_title
    long = "OpenAI and NORAD bring more holiday magic to NORAD Tracks Santa with three new activities"
    t = car_title(long)
    assert len(t) <= 60 and t.endswith("…") and not t[:-1].endswith(" ")
    assert car_title("Short") == "Short"


# ---------- web ----------

@pytest.fixture
def client(env):
    from radar.web.app import app
    return TestClient(app)


def test_feed_page_and_actions(client, env):
    _, conn = env
    r = client.get("/?days=1")
    assert r.status_code == 200 and "Acme launches agents platform" in r.text
    assert 'name="viewport"' in r.text and "+1 sources" in r.text
    item_id = conn.execute("SELECT id FROM items WHERE url='https://e.com/0'").fetchone()[0]
    r = client.post(f"/items/{item_id}/star")
    assert r.status_code == 200 and "starred" in r.text
    r = client.post(f"/items/{item_id}/feedback/up")
    assert "on up" in r.text
    assert "on up" not in client.post(f"/items/{item_id}/feedback/up").text   # tap again clears
    assert "read" in client.post(f"/items/{item_id}/read?toggle=1").text.split('"')[1]
    assert client.get("/?days=1&view=starred").text.count('class="card') == 1
    assert client.get("/?days=1&cat=competitor&partial=1").status_code == 200


def test_listen_audio_and_podcast_feed(client, env):
    settings, conn = env
    make_episode(conn, settings, profile(), speaker=FakeSpeaker(), log=lambda *_: None)
    r = client.get("/listen")
    assert r.status_code == 200 and 'id="audio"' in r.text and "In this episode" in r.text
    name = list_episodes(settings)[0]["file"]
    full = client.get(f"/audio/{name}")
    assert full.headers["content-type"] == "audio/mpeg"
    part = client.get(f"/audio/{name}", headers={"Range": "bytes=0-99"})
    assert part.status_code == 206 and len(part.content) == 100      # iOS/Android need Range
    assert client.get("/audio/../../etc.mp3").status_code == 404

    feed = client.get("/podcast.xml")
    root = ET.fromstring(feed.content)
    ns = {"psc": "http://podlove.org/simple-chapters", "itunes": "http://www.itunes.com/dtds/podcast-1.0.dtd"}
    item = root.find("channel/item")
    assert item.find("enclosure").get("type") == "audio/mpeg"
    assert item.find("itunes:image", ns).get("href").endswith("cover-1400.png")
    chapters = item.findall("psc:chapters/psc:chapter", ns)
    assert chapters and chapters[0].get("start").startswith("00:00:00")
    assert chapters[0].get("title") == "Today's rundown"

    # Android Auto stories feed: one item per story, in listening order (oldest first).
    stories = ET.fromstring(client.get("/podcast/stories.xml").content).findall("channel/item")
    titles = [i.find("title").text for i in stories]
    assert titles[0].startswith("01 · ") and len(titles) > 3
    from email.utils import parsedate_to_datetime
    dates = [parsedate_to_datetime(i.find("pubDate").text) for i in stories]
    assert len(set(dates)) == len(dates)
    # "Newest first" queue order must equal listening order: 01 is newest within the day.
    assert dates == sorted(dates, reverse=True)
    url = stories[1].find("enclosure").get("url")
    clip = client.get(url.replace("http://testserver", ""))
    assert clip.status_code == 200 and clip.content[:3] == b"ID3"
    assert client.get("/audio/clips/2026-12-15/../x.mp3").status_code == 404
    assert "podcast/stories.xml" in client.get("/listen").text


def test_digests_page_renders_markdown(client, env):
    settings, _ = env
    settings.digests_dir.mkdir(parents=True, exist_ok=True)
    (settings.digests_dir / "2026-12-14.md").write_text(
        "# AI Radar\n\n## What shipped\n- **Thing**: x [src](https://e.com/a)\n", encoding="utf-8")
    r = client.get("/digests")
    assert "<h2>What shipped</h2>" in r.text and '<a href="https://e.com/a"' in r.text and "<strong>Thing</strong>" in r.text


def test_manifest_and_sw(client):
    assert client.get("/manifest.webmanifest").json()["display"] == "standalone"
    assert "fetch" in client.get("/sw.js").text


# ---------- static site (cloud) ----------

def test_publish_static_site(env, tmp_path):
    from radar.publish import build_site, prune_audio

    settings, conn = env
    make_episode(conn, settings, profile(), speaker=FakeSpeaker(), log=lambda *_: None)
    out = tmp_path / "site"
    info = build_site(settings, out, "https://me.github.io/ai-radar/")
    assert info["episodes"] == 1
    html = (out / "index.html").read_text(encoding="utf-8")
    # Relative links only, so it works under /<repo>/ on GitHub Pages.
    assert 'href="/static' not in html and 'src="/static' not in html and 'src="/audio' not in html
    assert "https://me.github.io/ai-radar/podcast/stories.xml" in html
    stories = ET.fromstring((out / "podcast" / "stories.xml").read_bytes()).findall("channel/item")
    enc = stories[0].find("enclosure").get("url")
    assert enc.startswith("https://me.github.io/ai-radar/audio/clips/")
    assert (out / enc.removeprefix("https://me.github.io/ai-radar/")).exists()
    assert (out / ".nojekyll").exists() and (out / "static" / "cover-1400.png").exists()
    assert prune_audio(settings, keep_days=7) == 0


def test_voice_pronunciation():
    v = lambda s: for_voice(speakable(s))  # noqa: E731
    assert v("ChatGPT see") == "Chat G P T see"                       # no "GPTsee" run-on
    assert v("the API and AWS") == "the eh P I and eh W S"              # a bare "A" would read as "uh"
    assert v("LLMs on GPUs") == "L L M's on G P U's"
    assert v("Qwen3.5-27B on MATH-500") == "Kwen3.5 27 billion on Math 500"
    assert v("from 2025-2026") == "from 2025 to 2026"
    assert v("NASA uses JSON with RAG") == "NASA uses JSON with rag"
    assert v("GPT-6") == "G P T 6"
    assert v("GPT‑6 is 10x faster at /search") == "G P T 6 is 10 times faster at search"
