"""Near-duplicate clustering: one launch covered by 8 sources shows up once with 8 sources attached.

Items with the same canonical URL are already one row; this groups *different* URLs whose titles
are near-identical (e.g. a Google News article and an HN post about the same launch)."""

from __future__ import annotations

import re
import sqlite3
from datetime import UTC, datetime, timedelta

from rapidfuzz import fuzz, process

THRESHOLD = 90
WINDOW_DAYS = 14
MIN_TITLE_CHARS = 20  # short titles ("Release v1.2") are too generic to cluster on

_PREFIX = re.compile(r"^(show hn|ask hn|launch hn|tell hn)\s*:\s*", re.I)
_NON_WORD = re.compile(r"[^\w\s]")


def normalize_title(title: str) -> str:
    t = _PREFIX.sub("", title.strip())
    t = re.sub(r"\s+[|\-–—]\s+[^|\-–—]{2,40}$", "", t)  # trailing " - Publisher" / " | Site"
    return re.sub(r"\s+", " ", _NON_WORD.sub(" ", t.lower())).strip()


def assign_clusters(conn: sqlite3.Connection, threshold: int = THRESHOLD) -> int:
    """Give every recent unclustered item a cluster_id. Returns the number of items merged into
    an existing cluster. Idempotent: clustered items are never revisited."""
    since = (datetime.now(UTC) - timedelta(days=WINDOW_DAYS)).isoformat(timespec="seconds")
    rows = conn.execute(
        """SELECT id, title, cluster_id FROM items
           WHERE COALESCE(published_at, fetched_at) >= ? ORDER BY id""", (since,)).fetchall()
    known: dict[int, str] = {}       # item id -> normalized title (clustered items)
    cluster_of: dict[int, int] = {}
    merged = 0
    for r in rows:
        if r["cluster_id"] is not None:
            known[r["id"]] = normalize_title(r["title"])
            cluster_of[r["id"]] = r["cluster_id"]
    for r in rows:
        if r["cluster_id"] is not None:
            continue
        norm = normalize_title(r["title"])
        cid = r["id"]
        if len(norm) >= MIN_TITLE_CHARS and known:
            match = process.extractOne(norm, known, scorer=fuzz.token_sort_ratio, score_cutoff=threshold)
            if match:
                cid = cluster_of[match[2]]
                merged += 1
        conn.execute("UPDATE items SET cluster_id=? WHERE id=?", (cid, r["id"]))
        known[r["id"]] = norm
        cluster_of[r["id"]] = cid
    conn.commit()
    return merged
