"""`radar fetch`: run every enabled source concurrently; one failure never breaks the run."""

from __future__ import annotations

import asyncio
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from radar import db
from radar.config import Profile, Settings, SourceConfig
from radar.http import Http, HttpError
from radar.snapshots import DIFFERS
from radar.sources import build_source
from radar.sources.base import BufferedCache, SourceContext

SOURCE_TIMEOUT_S = 300


@dataclass
class SourceReport:
    id: str
    status: str
    seen: int = 0
    new: int = 0
    events: int = 0
    error: str | None = None
    warnings: list[str] = field(default_factory=list)


def _due(conn: sqlite3.Connection, cfg: SourceConfig) -> bool:
    last = db.last_success(conn, cfg.id)
    return last is None or datetime.now(UTC) - last >= timedelta(minutes=cfg.min_interval_min)


async def _run_source(conn: sqlite3.Connection, http: Http, cfg: SourceConfig, profile: Profile) -> SourceReport:
    started = db.now_iso()
    report = SourceReport(cfg.id, "ok")
    http_status: int | None = None
    cache = BufferedCache(db.DBCache(conn))
    try:
        src = build_source(cfg, profile)
        ctx = SourceContext(http, http.limiter(cfg.id, cfg.rate_per_sec), cache)
        res = await asyncio.wait_for(src.fetch(ctx, db.last_success(conn, cfg.id)), SOURCE_TIMEOUT_S)
        report.warnings = res.warnings
        if res.not_modified:
            report.status = "not_modified"
        for it in res.items:
            report.seen += 1
            report.new += db.upsert_item(conn, it)
        if res.snapshot is not None:
            previous = db.last_snapshot(conn, cfg.id)
            if res.snapshot != previous:
                events = DIFFERS[cfg.type](previous, res.snapshot)
                db.save_snapshot(conn, cfg.id, res.snapshot)
                db.save_events(conn, cfg.id, events)
                report.events = len(events)
            report.seen = len(res.snapshot)
        cache.commit()
    except Exception as e:  # noqa: BLE001 - isolate every source
        conn.rollback()
        report.status = "error"
        report.error = f"{type(e).__name__}: {e}"[:500]
        http_status = e.status if isinstance(e, HttpError) else None
    conn.execute(
        """INSERT INTO fetch_log (source, started_at, finished_at, status, http_status, items_seen, items_new, error)
           VALUES (?,?,?,?,?,?,?,?)""",
        (cfg.id, started, db.now_iso(), report.status, http_status, report.seen, report.new, report.error),
    )
    conn.commit()
    return report


async def run_fetch(
    conn: sqlite3.Connection,
    settings: Settings,
    profile: Profile,
    sources: list[SourceConfig],
    *,
    force: bool = False,
    http: Http | None = None,
) -> list[SourceReport]:
    enabled = [s for s in sources if s.enabled]
    due = [s for s in enabled if force or _due(conn, s)]
    reports = [SourceReport(s.id, "skipped") for s in enabled if s not in due]
    own_http = http is None
    http = http or Http(settings.user_agent)
    try:
        reports += await asyncio.gather(*(_run_source(conn, http, s, profile) for s in due))
    finally:
        if own_http:
            await http.aclose()
    return reports
