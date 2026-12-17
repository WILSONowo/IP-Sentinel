"""CLI: python -m sentinel run local/config.json"""

import argparse
import datetime as dt
import json
import os
import sys
import time
from contextlib import closing
from pathlib import Path

from .history import (
    cells,
    daily,
    dashboard,
    database,
    deliver,
    records,
    summary,
    trends,
)
from .monitor import plan, run


def selected(tasks, only):
    if not only:
        return tasks
    subset = [(t, n) for t, n in tasks if t["name"] in only]
    if {t["name"] for t, _ in subset} != set(only):
        raise ValueError("selection not found")
    return subset


def cycle(cfg, db, state, only=None):
    tasks = plan(cfg)
    chosen = selected(tasks, only)
    rows = run(db, cfg, chosen)
    for row in rows:
        print(*cells(row), sep=" | ")
    if not rows:
        print("All routes cooling down")
    active = [(t["name"], f) for t, _ in tasks for f in t["families"]]
    by_key = {(r["name"], r["family"]): r for r in records(db)}
    latest = [by_key[key] for key in active if key in by_key]
    dashboard(state / "index.html", latest, trends(db, int(time.time())))
    if "telegram" in cfg:
        day = dt.datetime.now(dt.timezone.utc).date() - dt.timedelta(days=1)
        daily(db, day.isoformat())
        deliver(db, cfg["telegram"])
    return int(
        any(
            by_key.get((t["name"], f), {}).get("status") != "match"
            for t, _ in chosen
            for f in t["families"]
        )
    )


def main():
    parser = argparse.ArgumentParser(description="Read-only egress and Google region checks")
    parser.add_argument("mode", choices=["plan", "run", "watch", "report", "alerts", "compare"])
    parser.add_argument("config", type=Path)
    parser.add_argument("--day", help="UTC YYYY-MM-DD for report (default latest)")
    parser.add_argument("--json", action="store_true", help="report as JSON")
    parser.add_argument(
        "--only", action="append", help="limit plan/run/watch to an exact route name"
    )
    args = parser.parse_args()
    if args.only and args.mode not in ("run", "watch", "plan"):
        parser.error("--only requires plan, run or watch")
    os.umask(0o077)
    cfg = json.loads(args.config.read_text(encoding="utf-8-sig"))
    if args.mode == "plan":
        tasks = selected(plan(cfg), args.only)
        for t, node in tasks:
            print(
                t["name"],
                t["expected"],
                ",".join(t["families"]),
                "blocked" if t.get("blocked") else ("subscription" if node else "direct"),
            )
        return int(any(t.get("blocked") for t, _ in tasks))
    state = Path(cfg.get("state_dir", args.config.parent / "state"))
    interval = int(cfg.get("interval_seconds", 21600))
    if interval < 900:
        raise ValueError("minimum interval is 900s")
    with closing(database(state / "history.sqlite")) as db:
        if args.mode == "compare":
            print(json.dumps(trends(db, int(time.time())), ensure_ascii=False, indent=2))
            return 0
        if args.mode == "report":
            rows = records(db, args.day)
            if args.json:
                print(json.dumps(rows, ensure_ascii=False))
            else:
                print(summary(rows))
                for row in rows:
                    print(*cells(row), sep=" | ")
            return 0
        if args.mode == "alerts":
            for stamp, text, sent in db.execute(
                "SELECT at,text,sent FROM notices ORDER BY id DESC LIMIT 100"
            ):
                print(stamp, {-1: "local", 0: "queued", 1: "sent"}[sent], text)
            return 0
        # A separate SQLite lock automatically releases after a crash on Windows or Linux.
        import sqlite3

        with closing(sqlite3.connect(state / "run-lock.sqlite", timeout=0)) as lock:
            lock.execute("PRAGMA busy_timeout=0")
            lock.execute("BEGIN EXCLUSIVE")
            while True:
                try:
                    rc = cycle(cfg, db, state, args.only)
                    if args.mode == "run":
                        return rc
                except Exception as exc:
                    if args.mode != "watch":
                        raise
                    print("Cycle failed:", type(exc).__name__, file=sys.stderr, flush=True)
                sys.stdout.flush()
                time.sleep(interval)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as exc:  # noqa: BLE001
        # Exceptions from HTTP/YAML may include subscription keys, credentials or untrusted text.
        print(
            "Check failed:",
            type(exc).__name__,
            "– check config, bindings, dependencies and connectivity.",
            file=sys.stderr,
        )
        sys.exit(2)
