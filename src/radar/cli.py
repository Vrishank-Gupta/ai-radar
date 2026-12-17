"""radar fetch | score | digest | feedback | status"""

from __future__ import annotations

import argparse
import asyncio
import sys

from radar import db
from radar.config import load_profile, load_settings, load_sources


def _conn():  # noqa: ANN202
    return db.connect(load_settings().db_path)


def cmd_fetch(args: argparse.Namespace) -> int:
    from radar.fetch import run_fetch

    settings, profile = load_settings(), load_profile()
    sources = [s for s in load_sources() if not args.only or s.id in args.only]
    if args.only:
        for s in sources:
            s.enabled = True
    conn = db.connect(settings.db_path)
    reports = asyncio.run(run_fetch(conn, settings, profile, sources, force=args.force or bool(args.only)))
    total_new = 0
    for r in sorted(reports, key=lambda r: r.id):
        total_new += r.new
        extra = f" events={r.events}" if r.events else ""
        print(f"{r.status:<13} {r.id:<22} seen={r.seen:<4} new={r.new:<4}{extra}"
              + (f"  {r.error}" if r.error else ""))
        for w in r.warnings:
            print(f"{'':13} warn: {w[:160]}")
    errors = [r for r in reports if r.status == "error"]
    print(f"\n{total_new} new items; {len(errors)} source(s) failed; "
          f"{sum(r.status == 'skipped' for r in reports)} skipped (not due; use --force).")
    return 0  # a failing source never fails the run (see fetch_log)


def cmd_score(args: argparse.Namespace) -> int:
    from radar.cluster import assign_clusters
    from radar.scoring import run_score

    settings, profile = load_settings(), load_profile()
    conn = db.connect(settings.db_path)
    if getattr(args, "rescore", 0) and not args.dry_run:
        n = conn.execute("UPDATE items SET score_status='pending' WHERE fetched_at >= "
                         "strftime('%Y-%m-%dT%H:%M:%S', 'now', ?)", (f"-{args.rescore} days",)).rowcount
        conn.commit()
        print(f"rescoring {n} items from the last {args.rescore} days")
    if not args.dry_run:
        merged = assign_clusters(conn)
        print(f"clustering: {merged} items merged into existing clusters")
    use_llm = False if args.no_llm else None
    mode = "LLM" if (settings.anthropic_enabled and use_llm is None) else "free (rules only)"
    print(f"scoring mode: {mode}")
    rep = run_score(conn, settings, profile, load_sources(), dry_run=args.dry_run,
                    max_llm_items=args.max_llm, use_llm=use_llm)
    print(f"considered={rep.considered} filtered={rep.filtered} stale={rep.stale} "
          f"llm_scored={rep.llm_scored} rules_only={rep.rules_only} llm_failed={rep.llm_failed} "
          f"deferred_by_cap={rep.deferred}")
    if rep.usage_summary:
        print(f"usage: {rep.usage_summary}")
    return 0


def cmd_digest(args: argparse.Namespace) -> int:
    from radar.digest import run_digest

    settings, profile = load_settings(), load_profile()
    conn = db.connect(settings.db_path)
    rep = run_digest(conn, settings, profile, dry_run=args.dry_run, use_llm=False if args.no_llm else None)
    if rep.path:
        print(f"wrote {rep.path} ({rep.mode}; {rep.clusters} clusters, {rep.events} events)")
    if rep.usage_summary:
        print(f"usage: {rep.usage_summary}")
    for w in rep.warnings or []:
        print(f"warn: {w}")
    return 0


def cmd_feedback(args: argparse.Namespace) -> int:
    conn = _conn()
    row = conn.execute("SELECT title FROM items WHERE id=?", (args.item_id,)).fetchone()
    if not row:
        print(f"no item {args.item_id}", file=sys.stderr)
        return 1
    conn.execute("INSERT INTO feedback (item_id, rating, created_at) VALUES (?,?,?)",
                 (args.item_id, 1 if args.rating == "up" else -1, db.now_iso()))
    conn.commit()
    print(f"recorded {args.rating} for: {row['title']}")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    conn = _conn()
    print(f"db: {load_settings().db_path}")
    for r in conn.execute("SELECT score_status, COUNT(*) n FROM items GROUP BY score_status"):
        print(f"  items {r['score_status']:<11} {r['n']}")
    print(f"  events {conn.execute('SELECT COUNT(*) FROM events').fetchone()[0]}")
    print("\nlast fetch per source:")
    for r in conn.execute(
        """SELECT source, status, started_at, items_new, error FROM fetch_log f
           WHERE id = (SELECT MAX(id) FROM fetch_log g WHERE g.source = f.source) ORDER BY source"""):
        print(f"  {r['source']:<22} {r['status']:<13} {r['started_at']} new={r['items_new']}"
              + (f"  {r['error'][:100]}" if r["error"] else ""))
    cost = conn.execute("SELECT kind, COUNT(*) n, SUM(cost_usd) c FROM llm_runs GROUP BY kind").fetchall()
    for r in cost:
        print(f"llm {r['kind']}: {r['n']} runs, ${r['c']:.4f} total")
    return 0


def _prefetch_articles(conn, settings, profile, *, days: float, max_stories: int) -> None:  # noqa: ANN001
    """Read each top story's article page once (here, in the cloud job; never on the phone)."""
    from radar.articles import fetch_articles
    from radar.podcast.script import article_url, top_stories

    targets = [(c.item_id, u) for c in top_stories(conn, profile, days=days, max_stories=max_stories)
               if (u := article_url(c))]
    print(asyncio.run(fetch_articles(conn, targets, user_agent=settings.user_agent)))


def cmd_podcast(args: argparse.Namespace) -> int:
    from radar.podcast import make_episode
    from radar.podcast.script import build_script

    settings, profile = load_settings(), load_profile()
    if args.voice:
        settings.tts_voice = args.voice
    if getattr(args, "short", False):
        settings.story_words = 0
    conn = db.connect(settings.db_path)
    if settings.story_words != 0:
        _prefetch_articles(conn, settings, profile, days=args.days, max_stories=args.stories)
    if args.script_only:
        print(build_script(conn, profile, days=args.days, max_stories=args.stories,
                           story_words=settings.story_words, episode_words=settings.episode_words).transcript)
        return 0
    make_episode(conn, settings, profile, days=args.days, max_stories=args.stories)
    return 0


def _episode_frozen(freeze_after: str) -> bool:
    """True when today's episode exists and it's past `freeze_after` (HH:MM, local): the listener may
    already be playing it, so a late scheduled run must not swap the tracks underneath them."""
    from datetime import UTC, datetime, time
    from zoneinfo import ZoneInfo

    from radar.podcast import audio_dir

    settings, profile = load_settings(), load_profile()
    now = datetime.now(UTC).astimezone(ZoneInfo(profile.digest.timezone))
    hh, mm = (int(x) for x in freeze_after.split(":"))
    exists = (audio_dir(settings) / f"{now.date().isoformat()}.json").exists()
    if exists and now.time() >= time(hh, mm):
        print(f"today's episode already exists and it's past {freeze_after}: keeping it unchanged")
        return True
    return False


def cmd_daily(args: argparse.Namespace) -> int:
    """The one-liner for the scheduler: fetch, score, then make today's episode."""
    cmd_fetch(argparse.Namespace(force=False, only=None))
    cmd_score(argparse.Namespace(dry_run=False, no_llm=False, max_llm=300))
    if args.freeze_after and _episode_frozen(args.freeze_after):
        return 0
    return cmd_podcast(argparse.Namespace(days=args.days, stories=10, voice=None, script_only=False, short=False))


def cmd_serve(args: argparse.Namespace) -> int:
    import socket

    import uvicorn

    host = "0.0.0.0" if args.lan else args.host
    print(f"AI Radar on http://localhost:{args.port}")
    if args.lan:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("10.255.255.255", 1))  # no packet is sent; just picks the LAN interface
                ip = s.getsockname()[0]
            print(f"On your phone (same Wi-Fi): http://{ip}:{args.port}")
        except OSError:
            pass
        print("Note: anyone on this Wi-Fi network can open it (no login).")
    uvicorn.run("radar.web.app:app", host=host, port=args.port, log_level="warning")
    return 0


def cmd_publish(args: argparse.Namespace) -> int:
    import os
    from pathlib import Path

    from radar.publish import build_site, prune_audio

    settings = load_settings()
    base = args.base_url or os.environ.get("RADAR_PUBLIC_URL")
    if not base:
        print("need --base-url (or RADAR_PUBLIC_URL), e.g. https://<user>.github.io/<repo>", file=sys.stderr)
        return 2
    if args.prune:
        print(f"pruned {prune_audio(settings, args.keep_days)} old episodes")
    info = build_site(settings, Path(args.out), base, keep_days=args.keep_days)
    print(f"built {info['out']} with {info['episodes']} episode(s) for {base}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="radar", description="Personal AI & tech intelligence radar")
    sub = ap.add_subparsers(dest="cmd", required=True)

    f = sub.add_parser("fetch", help="fetch all enabled sources")
    f.add_argument("--force", action="store_true", help="ignore min_interval_min")
    f.add_argument("--only", nargs="+", metavar="SOURCE_ID", help="fetch just these sources")
    f.set_defaults(fn=cmd_fetch)

    s = sub.add_parser("score", help="score unscored items")
    s.add_argument("--dry-run", action="store_true", help="show what would be sent to the LLM; write nothing")
    s.add_argument("--no-llm", action="store_true", help="rules-only scoring (free)")
    s.add_argument("--max-llm", type=int, default=300, help="cap on items sent to the LLM this run")
    s.add_argument("--rescore", type=int, default=0, metavar="DAYS",
                   help="re-score items fetched in the last DAYS days (after editing profile.yaml)")
    s.set_defaults(fn=cmd_score)

    d = sub.add_parser("digest", help="write digests/YYYY-MM-DD.md")
    d.add_argument("--dry-run", action="store_true")
    d.add_argument("--no-llm", action="store_true", help="template digest (free)")
    d.set_defaults(fn=cmd_digest)

    fb = sub.add_parser("feedback", help="rate an item: radar feedback 42 up")
    fb.add_argument("item_id", type=int)
    fb.add_argument("rating", choices=["up", "down"])
    fb.set_defaults(fn=cmd_feedback)

    st = sub.add_parser("status", help="item counts and last fetch per source")
    st.set_defaults(fn=cmd_status)

    pc = sub.add_parser("podcast", help="make today's audio episode (free, offline voice)")
    pc.add_argument("--days", type=float, default=1, help="how far back the episode covers (default 1)")
    pc.add_argument("--stories", type=int, default=10, help="number of top stories")
    pc.add_argument("--voice", help="Kokoro voice id, e.g. af_heart, am_michael, bf_emma, bm_george")
    pc.add_argument("--script-only", action="store_true", help="print the script, don't synthesize audio")
    pc.add_argument("--short", action="store_true",
                    help="headline + 2 sentences per story instead of full articles (RADAR_STORY_WORDS=0 does the same)")
    pc.set_defaults(fn=cmd_podcast)

    dl = sub.add_parser("daily", help="fetch + score + podcast (for the scheduler)")
    dl.add_argument("--days", type=float, default=1)
    dl.add_argument("--freeze-after", metavar="HH:MM",
                    help="if today's episode exists and it's past this local time, don't rebuild it")
    dl.set_defaults(fn=cmd_daily)

    pb = sub.add_parser("publish", help="build the static site for free hosting (GitHub Pages)")
    pb.add_argument("--out", default="site")
    pb.add_argument("--base-url", help="public URL the site will live at")
    pb.add_argument("--keep-days", type=int, default=7)
    pb.add_argument("--prune", action="store_true", help="delete local episodes older than --keep-days")
    pb.set_defaults(fn=cmd_publish)

    sv = sub.add_parser("serve", help="run the web app")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8000)
    sv.add_argument("--lan", action="store_true", help="listen on the local network so your phone can open it")
    sv.set_defaults(fn=cmd_serve)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.fn(args)
