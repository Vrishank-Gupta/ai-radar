"""SQLite storage (stdlib sqlite3). One file; schema created on first connect."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from radar.canonical import canonical_url
from radar.models import Item

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id               INTEGER PRIMARY KEY,
    source           TEXT NOT NULL,            -- first source that reported it
    source_item_id   TEXT NOT NULL,
    url              TEXT NOT NULL,
    canonical_url    TEXT NOT NULL UNIQUE,
    discussion_url   TEXT,
    title            TEXT NOT NULL,
    author           TEXT,
    published_at     TEXT,                     -- ISO 8601 UTC
    fetched_at       TEXT NOT NULL,
    summary_raw      TEXT,
    content_excerpt  TEXT,
    engagement       TEXT NOT NULL DEFAULT '{}',   -- JSON, max across sources
    tags             TEXT NOT NULL DEFAULT '[]',   -- JSON
    rule_score       REAL,
    score_status     TEXT NOT NULL DEFAULT 'pending', -- pending | filtered | rules_only | llm
    relevance_score  INTEGER,                  -- 0-100
    relevance_reason TEXT,
    category         TEXT,
    scored_at        TEXT,
    cluster_id       INTEGER,
    read_at          TEXT,
    starred          INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_items_published ON items(published_at);
CREATE INDEX IF NOT EXISTS ix_items_status ON items(score_status);
CREATE INDEX IF NOT EXISTS ix_items_cluster ON items(cluster_id);

-- Every source that reported an item (the count of sources is itself a signal).
CREATE TABLE IF NOT EXISTS item_sources (
    item_id         INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    source          TEXT NOT NULL,
    source_item_id  TEXT NOT NULL,
    url             TEXT NOT NULL,
    discussion_url  TEXT,
    engagement      TEXT NOT NULL DEFAULT '{}',
    first_seen      TEXT NOT NULL,
    UNIQUE(source, source_item_id)
);
CREATE INDEX IF NOT EXISTS ix_item_sources_item ON item_sources(item_id);

CREATE TABLE IF NOT EXISTS snapshots (
    id        INTEGER PRIMARY KEY,
    source    TEXT NOT NULL,
    taken_at  TEXT NOT NULL,
    payload   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_snapshots_source ON snapshots(source, taken_at);

CREATE TABLE IF NOT EXISTS events (
    id          INTEGER PRIMARY KEY,
    source      TEXT NOT NULL,
    kind        TEXT NOT NULL,        -- new_model | removed_model | price_change | context_change | entered_trending | ...
    key         TEXT NOT NULL,        -- e.g. model id
    data        TEXT NOT NULL,        -- JSON details
    url         TEXT,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_events_created ON events(created_at);

CREATE TABLE IF NOT EXISTS fetch_log (
    id           INTEGER PRIMARY KEY,
    source       TEXT NOT NULL,
    started_at   TEXT NOT NULL,
    finished_at  TEXT,
    status       TEXT NOT NULL,       -- ok | not_modified | skipped | error
    http_status  INTEGER,
    items_seen   INTEGER DEFAULT 0,
    items_new    INTEGER DEFAULT 0,
    error        TEXT
);
CREATE INDEX IF NOT EXISTS ix_fetch_log_source ON fetch_log(source, started_at);

CREATE TABLE IF NOT EXISTS http_cache (
    url            TEXT PRIMARY KEY,
    etag           TEXT,
    last_modified  TEXT,
    updated_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS feedback (
    id          INTEGER PRIMARY KEY,
    item_id     INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    rating      INTEGER NOT NULL,     -- +1 / -1
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS llm_runs (
    id             INTEGER PRIMARY KEY,
    kind           TEXT NOT NULL,     -- score | digest
    model          TEXT NOT NULL,
    input_tokens   INTEGER NOT NULL,
    output_tokens  INTEGER NOT NULL,
    cache_read_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd       REAL NOT NULL,
    created_at     TEXT NOT NULL
);

-- Article text for podcast stories (fetched in the cloud job; the phone only gets audio).
CREATE TABLE IF NOT EXISTS articles (
    item_id     INTEGER PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
    url         TEXT NOT NULL,
    fetched_at  TEXT NOT NULL,
    status      TEXT NOT NULL,     -- ok | skipped | robots | no_text | error
    text        TEXT,
    version     INTEGER NOT NULL DEFAULT 1   -- extraction version; older rows are re-read
);
"""


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def iso(dt: datetime | None) -> str | None:
    return dt.astimezone(UTC).isoformat(timespec="seconds") if dt else None


def connect(path: Path | str) -> sqlite3.Connection:
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """Additive column changes for databases created by an earlier version."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(articles)")}
    if "version" not in cols:
        conn.execute("ALTER TABLE articles ADD COLUMN version INTEGER NOT NULL DEFAULT 1")
        conn.commit()


def _merge_engagement(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    out = dict(a)
    for k, v in b.items():
        if isinstance(v, (int, float)) and isinstance(out.get(k), (int, float)):
            out[k] = max(out[k], v)
        elif v is not None:
            out[k] = v
    return out


def upsert_item(conn: sqlite3.Connection, it: Item) -> bool:
    """Insert or merge one item. Returns True only if a brand-new item row was created.

    Idempotent: (source, source_item_id) already seen -> refresh engagement only.
    Same canonical URL from another source -> attach as an extra source, no new item."""
    ts = now_iso()
    eng = json.dumps(it.engagement)
    row = conn.execute(
        "SELECT item_id FROM item_sources WHERE source=? AND source_item_id=?",
        (it.source, it.source_item_id),
    ).fetchone()
    if row:
        conn.execute(
            "UPDATE item_sources SET engagement=? WHERE source=? AND source_item_id=?",
            (eng, it.source, it.source_item_id),
        )
        _refresh_item(conn, row["item_id"], it)
        return False

    canon = canonical_url(it.url)
    existing = conn.execute("SELECT id FROM items WHERE canonical_url=?", (canon,)).fetchone()
    if existing:
        item_id = existing["id"]
        _refresh_item(conn, item_id, it)
        new = False
    else:
        cur = conn.execute(
            """INSERT INTO items (source, source_item_id, url, canonical_url, discussion_url, title,
                   author, published_at, fetched_at, summary_raw, content_excerpt, engagement, tags)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (it.source, it.source_item_id, it.url, canon, it.discussion_url, it.title, it.author,
             iso(it.published_at), ts, it.summary_raw, it.content_excerpt, eng, json.dumps(it.tags)),
        )
        item_id = cur.lastrowid
        new = True
    conn.execute(
        """INSERT INTO item_sources (item_id, source, source_item_id, url, discussion_url, engagement, first_seen)
           VALUES (?,?,?,?,?,?,?)""",
        (item_id, it.source, it.source_item_id, it.url, it.discussion_url, eng, ts),
    )
    return new


def _refresh_item(conn: sqlite3.Connection, item_id: int, it: Item) -> None:
    row = conn.execute(
        "SELECT engagement, tags, discussion_url, content_excerpt, summary_raw FROM items WHERE id=?", (item_id,)
    ).fetchone()
    eng = _merge_engagement(json.loads(row["engagement"]), it.engagement)
    tags = json.loads(row["tags"])
    tags.extend(t for t in it.tags if t not in tags)
    conn.execute(
        """UPDATE items SET engagement=?, tags=?, discussion_url=COALESCE(discussion_url, ?),
               content_excerpt=COALESCE(content_excerpt, ?), summary_raw=COALESCE(summary_raw, ?)
           WHERE id=?""",
        (json.dumps(eng), json.dumps(tags), it.discussion_url, it.content_excerpt, it.summary_raw, item_id),
    )


class DBCache:
    """ETag / Last-Modified cache backed by the http_cache table."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def get(self, url: str) -> tuple[str | None, str | None]:
        row = self.conn.execute("SELECT etag, last_modified FROM http_cache WHERE url=?", (url,)).fetchone()
        return (row["etag"], row["last_modified"]) if row else (None, None)

    def put(self, url: str, etag: str | None, last_modified: str | None) -> None:
        self.conn.execute(
            """INSERT INTO http_cache (url, etag, last_modified, updated_at) VALUES (?,?,?,?)
               ON CONFLICT(url) DO UPDATE SET etag=excluded.etag, last_modified=excluded.last_modified,
               updated_at=excluded.updated_at""",
            (url, etag, last_modified, now_iso()),
        )


def last_snapshot(conn: sqlite3.Connection, source: str) -> Any | None:
    row = conn.execute(
        "SELECT payload FROM snapshots WHERE source=? ORDER BY taken_at DESC, id DESC LIMIT 1", (source,)
    ).fetchone()
    return json.loads(row["payload"]) if row else None


def save_snapshot(conn: sqlite3.Connection, source: str, payload: Any) -> None:
    conn.execute(
        "INSERT INTO snapshots (source, taken_at, payload) VALUES (?,?,?)",
        (source, now_iso(), json.dumps(payload, sort_keys=True)),
    )


def save_events(conn: sqlite3.Connection, source: str, events: list[dict[str, Any]]) -> None:
    ts = now_iso()
    conn.executemany(
        "INSERT INTO events (source, kind, key, data, url, created_at) VALUES (?,?,?,?,?,?)",
        [(source, e["kind"], e["key"], json.dumps(e.get("data", {})), e.get("url"), ts) for e in events],
    )


def last_success(conn: sqlite3.Connection, source: str) -> datetime | None:
    row = conn.execute(
        "SELECT MAX(started_at) AS t FROM fetch_log WHERE source=? AND status IN ('ok','not_modified')",
        (source,),
    ).fetchone()
    return datetime.fromisoformat(row["t"]) if row and row["t"] else None
