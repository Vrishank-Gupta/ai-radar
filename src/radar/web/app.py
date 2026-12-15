"""Local web UI: mobile-first feed, digests and a podcast player. FastAPI + Jinja + HTMX, no build step.

    uv run radar serve          # http://localhost:8000 (this computer only)
    uv run radar serve --lan    # also reachable from your phone on the same Wi-Fi
"""

from __future__ import annotations

import html
import json
import re
import threading
import traceback
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs
from xml.sax.saxutils import escape

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from radar import db
from radar.config import load_profile, load_settings, load_sources
from radar.podcast import audio_dir, feeds, list_episodes
from radar.podcast.script import source_name
from radar.scoring.llm import CATEGORIES

HERE = Path(__file__).parent
CATEGORY_LABELS = {
    "model_release": "Models", "product_launch": "Launches", "research": "Research",
    "funding_market": "Market", "policy": "Policy", "tooling_dev": "Dev tools",
    "competitor": "Competitors", "opinion": "Opinion",
}

app = FastAPI(title="AI Radar", docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
templates = Jinja2Templates(directory=HERE / "templates")


# ---------------- helpers ----------------

def conn():  # noqa: ANN201
    c = db.connect(load_settings().db_path)
    return c


def time_ago(iso: str | None) -> str:
    if not iso:
        return ""
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return ""
    s = (datetime.now(UTC) - dt).total_seconds()
    if s < 3600:
        return f"{max(1, int(s // 60))}m ago"
    if s < 86400:
        return f"{int(s // 3600)}h ago"
    if s < 86400 * 30:
        return f"{int(s // 86400)}d ago"
    return dt.strftime("%d %b")


def fmt_duration(seconds: float | None) -> str:
    if not seconds:
        return ""
    m, s = divmod(int(seconds), 60)
    return f"{m}:{s:02d}"


def reason_parts(reason: str | None) -> dict[str, Any]:
    """LLM reasons are prose; free-mode reasons ('Rules: company: OpenAI; topic: agents') become chips."""
    if not reason:
        return {"prose": None, "chips": []}
    if reason.startswith("Rules:"):
        chips = [c.strip() for c in reason[6:].split(";") if c.strip()]
        return {"prose": None, "chips": chips[:4]}
    return {"prose": reason, "chips": []}


templates.env.filters["ago"] = time_ago
templates.env.filters["duration"] = fmt_duration
templates.env.filters["source_name"] = lambda s: source_name(s).removeprefix("the ").strip()
templates.env.globals["CATEGORY_LABELS"] = CATEGORY_LABELS


def card_query(where: str = "", params: tuple = ()) -> str:
    return f"""
        SELECT i.*, COALESCE(i.cluster_id, i.id) AS cid,
               (SELECT COUNT(DISTINCT s.source) FROM item_sources s
                  JOIN items j ON j.id = s.item_id
                 WHERE COALESCE(j.cluster_id, j.id) = COALESCE(i.cluster_id, i.id)) AS n_sources,
               (SELECT rating FROM feedback f WHERE f.item_id = i.id ORDER BY f.id DESC LIMIT 1) AS rating
          FROM items i
         WHERE i.score_status IN ('llm','rules_only') {where}"""


def to_card(r: Any) -> dict:
    d = dict(r)
    d["engagement"] = json.loads(d.get("engagement") or "{}")
    d["reason_parts"] = reason_parts(d.get("relevance_reason"))
    d["excerpt"] = (d.get("content_excerpt") or d.get("summary_raw") or "")[:600]
    d["when"] = d.get("published_at") or d.get("fetched_at")
    return d


def get_card(c: Any, item_id: int) -> dict:
    row = c.execute(card_query("AND i.id = ?"), (item_id,)).fetchone()
    if not row:  # allow actions on filtered items too
        row = c.execute(card_query().replace("WHERE i.score_status IN ('llm','rules_only')", "WHERE 1=1")
                        + " AND i.id = ?", (item_id,)).fetchone()
    if not row:
        raise HTTPException(404, "no such item")
    return to_card(row)


# ---------------- background jobs (refresh news, make episode) ----------------

class Jobs:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.state: dict[str, dict] = {}

    def start(self, name: str, fn) -> bool:  # noqa: ANN001
        with self.lock:
            if self.state.get(name, {}).get("running"):
                return False
            self.state[name] = {"running": True, "log": [], "error": None, "started": datetime.now(UTC)}

        def log(msg: str) -> None:
            with self.lock:
                self.state[name]["log"] = (self.state[name]["log"] + [msg])[-6:]

        def run() -> None:
            try:
                fn(log)
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                with self.lock:
                    self.state[name]["error"] = f"{type(e).__name__}: {e}"
            finally:
                with self.lock:
                    self.state[name]["running"] = False
                    self.state[name]["finished"] = datetime.now(UTC)

        threading.Thread(target=run, daemon=True).start()
        return True

    def get(self, name: str) -> dict:
        with self.lock:
            return dict(self.state.get(name, {}))


jobs = Jobs()


def job_refresh(log) -> None:  # noqa: ANN001
    import asyncio

    from radar.cluster import assign_clusters
    from radar.fetch import run_fetch
    from radar.scoring import run_score

    settings, profile, sources = load_settings(), load_profile(), load_sources()
    c = db.connect(settings.db_path)
    log("Fetching sources…")
    reports = asyncio.run(run_fetch(c, settings, profile, sources))
    new = sum(r.new for r in reports)
    log(f"Fetched: {new} new items. Scoring…")
    assign_clusters(c)
    rep = run_score(c, settings, profile, sources)
    log(f"Done: {new} new, {rep.rules_only + rep.llm_scored} scored.")


def job_episode(log, days: float = 1) -> None:  # noqa: ANN001
    from radar.podcast import make_episode

    settings, profile = load_settings(), load_profile()
    c = db.connect(settings.db_path)
    log("Writing the script…")
    make_episode(c, settings, profile, days=days, log=log)
    log("Episode ready.")


# ---------------- pages ----------------

FEED_LIMIT = 60


@app.get("/", response_class=HTMLResponse)
def feed(request: Request, cat: str = "all", days: int = 3, view: str = "all", q: str = "", partial: int = 0):
    days = days if days in (1, 3, 7, 30) else 3
    where, params = ["AND COALESCE(i.published_at, i.fetched_at) >= strftime('%Y-%m-%dT%H:%M:%S', 'now', ?)"], [f"-{days} days"]
    if cat in CATEGORIES:
        where.append("AND i.category = ?")
        params.append(cat)
    if view == "unread":
        where.append("AND i.read_at IS NULL")
    elif view == "starred":
        where = ["AND i.starred = 1"]
        params = []
    if q.strip():
        where.append("AND (i.title LIKE ? OR i.content_excerpt LIKE ?)")
        params += [f"%{q.strip()}%"] * 2
    c = conn()
    rows = c.execute(card_query(" ".join(where)) + " ORDER BY i.relevance_score DESC, i.published_at DESC LIMIT 400",
                     tuple(params)).fetchall()
    seen, cards = set(), []
    for r in rows:  # one card per cluster (highest score wins)
        if r["cid"] in seen:
            continue
        seen.add(r["cid"])
        cards.append(to_card(r))
        if len(cards) >= FEED_LIMIT:
            break
    counts = {r["category"]: r["n"] for r in c.execute(
        "SELECT category, COUNT(*) n FROM items WHERE score_status IN ('llm','rules_only') "
        "AND COALESCE(published_at, fetched_at) >= strftime('%Y-%m-%dT%H:%M:%S', 'now', ?) GROUP BY category", (f"-{days} days",))}
    ctx = {"request": request, "cards": cards, "cat": cat, "days": days, "view": view, "q": q,
           "counts": counts, "total": sum(counts.values()), "categories": CATEGORIES, "tab": "feed",
           "refresh": jobs.get("refresh"), "latest_episode": (list_episodes(load_settings()) or [None])[0]}
    return templates.TemplateResponse(request, "_feed_list.html" if partial else "feed.html", ctx)


@app.post("/items/{item_id}/star", response_class=HTMLResponse)
def star(request: Request, item_id: int):
    c = conn()
    c.execute("UPDATE items SET starred = 1 - starred WHERE id = ?", (item_id,))
    c.commit()
    return templates.TemplateResponse(request, "_card.html", {"c": get_card(c, item_id)})


@app.post("/items/{item_id}/read", response_class=HTMLResponse)
def mark_read(request: Request, item_id: int, toggle: int = 0):
    c = conn()
    if toggle:
        c.execute("UPDATE items SET read_at = CASE WHEN read_at IS NULL THEN ? ELSE NULL END WHERE id = ?",
                  (db.now_iso(), item_id))
    else:
        c.execute("UPDATE items SET read_at = COALESCE(read_at, ?) WHERE id = ?", (db.now_iso(), item_id))
    c.commit()
    return templates.TemplateResponse(request, "_card.html", {"c": get_card(c, item_id)})


@app.post("/items/{item_id}/feedback/{rating}", response_class=HTMLResponse)
def feedback(request: Request, item_id: int, rating: str):
    if rating not in ("up", "down"):
        raise HTTPException(400)
    c = conn()
    value = 1 if rating == "up" else -1
    last = c.execute("SELECT rating FROM feedback WHERE item_id=? ORDER BY id DESC LIMIT 1", (item_id,)).fetchone()
    if last and last["rating"] == value:  # tapping again clears it
        c.execute("DELETE FROM feedback WHERE item_id=?", (item_id,))
    else:
        c.execute("INSERT INTO feedback (item_id, rating, created_at) VALUES (?,?,?)", (item_id, value, db.now_iso()))
    c.commit()
    return templates.TemplateResponse(request, "_card.html", {"c": get_card(c, item_id)})


@app.post("/jobs/refresh", response_class=HTMLResponse)
def start_refresh(request: Request):
    jobs.start("refresh", job_refresh)
    return templates.TemplateResponse(request, "_job.html", {"name": "refresh", "job": jobs.get("refresh")})


@app.post("/jobs/episode", response_class=HTMLResponse)
async def start_episode(request: Request):
    form = parse_qs((await request.body()).decode())  # urlencoded; avoids the python-multipart dependency
    try:
        days = min(max(float(form.get("days", ["1"])[0]), 1), 7)
    except ValueError:
        days = 1
    jobs.start("episode", lambda log: job_episode(log, days))
    return templates.TemplateResponse(request, "_job.html", {"name": "episode", "job": jobs.get("episode")})


@app.get("/jobs/{name}", response_class=HTMLResponse)
def job_status(request: Request, name: str):
    if name not in ("refresh", "episode"):
        raise HTTPException(404)
    job = jobs.get(name)
    resp = templates.TemplateResponse(request, "_job.html", {"name": name, "job": job})
    if job and not job.get("running") and not job.get("error"):
        resp.headers["HX-Refresh"] = "true"  # reload the page to show new items / episode
    return resp


# ---------------- listen ----------------

@app.get("/listen", response_class=HTMLResponse)
def listen(request: Request, ep: str | None = None):
    settings = load_settings()
    episodes = list_episodes(settings)
    current = next((e for e in episodes if e["date"] == ep), episodes[0] if episodes else None)
    return templates.TemplateResponse(request, "listen.html", {
        "request": request, "tab": "listen", "episodes": episodes, "current": current,
        "job": jobs.get("episode"), "feed_url": str(request.base_url) + "podcast.xml",
        "stories_url": str(request.base_url) + "podcast/stories.xml"})


_EP_FILE = re.compile(r"^\d{4}-\d{2}-\d{2}\.mp3$")


@app.get("/audio/{name}")
def audio(name: str):
    if not _EP_FILE.match(name):
        raise HTTPException(404)
    path = audio_dir(load_settings()) / name
    if not path.exists():
        raise HTTPException(404)
    return FileResponse(path, media_type="audio/mpeg", filename=f"AI Radar {name}",
                        content_disposition_type="inline")  # Range requests supported (needed by iOS)


_CLIP = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@app.get("/audio/clips/{day}/{name}")
def clip_audio(day: str, name: str):
    if not _CLIP.match(day) or not re.fullmatch(r"\d{2}\.mp3", name):
        raise HTTPException(404)
    path = audio_dir(load_settings()) / "clips" / day / name
    if not path.exists():
        raise HTTPException(404)
    return FileResponse(path, media_type="audio/mpeg", content_disposition_type="inline")


@app.get("/podcast/stories.xml")
def stories_feed(request: Request):
    return Response(feeds.stories_xml(list_episodes(load_settings()), str(request.base_url).rstrip("/")),
                    media_type="application/rss+xml")


@app.get("/podcast.xml")
def podcast_feed(request: Request):
    return Response(feeds.episodes_xml(list_episodes(load_settings()), str(request.base_url).rstrip("/")),
                    media_type="application/rss+xml")


# ---------------- digests ----------------

def render_markdown(md: str) -> str:
    """Tiny renderer for the digest format we generate (headings, bullets, bold/italic, links)."""
    out, in_list = [], False

    def inline(t: str) -> str:
        t = html.escape(t, quote=False)
        t = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)",
                   lambda m: f'<a href="{html.escape(m.group(2))}" target="_blank" rel="noopener">{m.group(1)}</a>', t)
        t = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", t)
        t = re.sub(r"(?<![\w*])[*_](?!\s)(.+?)(?<!\s)[*_](?![\w*])", r"<em>\1</em>", t)
        return t

    for line in md.splitlines():
        s = line.strip()
        if s.startswith("- "):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{inline(s[2:])}</li>")
            continue
        if in_list:
            out.append("</ul>")
            in_list = False
        if s.startswith("## "):
            out.append(f"<h2>{inline(s[3:])}</h2>")
        elif s.startswith("# "):
            out.append(f"<h1>{inline(s[2:])}</h1>")
        elif s:
            out.append(f"<p>{inline(s)}</p>")
    if in_list:
        out.append("</ul>")
    return "\n".join(out)


@app.get("/digests", response_class=HTMLResponse)
def digests(request: Request, d: str | None = None):
    folder = load_settings().digests_dir
    files = sorted(folder.glob("*.md"), reverse=True) if folder.exists() else []
    current = next((f for f in files if f.stem == d), files[0] if files else None)
    body = render_markdown(current.read_text(encoding="utf-8")) if current else None
    return templates.TemplateResponse(request, "digests.html", {
        "request": request, "tab": "digests", "files": [f.stem for f in files],
        "current": current.stem if current else None, "body": body})


@app.get("/sw.js")
def service_worker():
    # Served from the root so its scope covers the whole app.
    return FileResponse(HERE / "static" / "sw.js", media_type="text/javascript",
                        headers={"Cache-Control": "no-cache"})


@app.get("/manifest.webmanifest")
def manifest():
    return FileResponse(HERE / "static" / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/healthz", response_class=PlainTextResponse)
def health():
    return "ok"
