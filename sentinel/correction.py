"""Opt-in, bounded Japan IPv6 trial. Run python -m sentinel.correction --help."""

import argparse
import json
import os
import time
from pathlib import Path

from . import history, probes
from .ipv6 import gateway, public6, xray_config

HOUR = 3600
DAY = 24 * HOUR
PAGES = {
    "news": "https://news.google.com/home?hl=ja&gl=JP&ceid=JP:ja",
    "maps": "https://www.google.com/maps?hl=ja&gl=JP&q=Japan",
}


def validate(config):
    if (
        config["expected"] != "JP"
        or not config["targets"]
        or not Path(config["xray"]).is_absolute()
    ):
        raise ValueError(
            "expected JP, an absolute executable path and explicit targets"
        )
    names, addresses = set(), set()
    for t in config["targets"]:
        ip = public6(t["exit"])
        if (
            ip in addresses
            or public6(t["node"]["server"]) != ip
            or t["name"] in names
            or not t["name"].strip()
        ):
            raise ValueError("duplicate, empty or mismatched target")
        xray_config(t["node"], "/tmp/check.sock")
        names.add(t["name"])
        addresses.add(ip)


def prepare(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS trials(
            ip TEXT PRIMARY KEY, started INTEGER, last_seen INTEGER,
            matched INTEGER, resume INTEGER, eligible INTEGER, phase TEXT);
        CREATE TABLE IF NOT EXISTS attempts(
            ip TEXT, at INTEGER, result TEXT, PRIMARY KEY(ip,at));
    """)


def advance(db, ip, row):
    now = row["at"]
    prev = db.execute(
        "SELECT started,last_seen,matched,resume,eligible,phase FROM trials WHERE ip=?",
        (ip,),
    ).fetchone()
    start, last, matched, resume, eligible, phase = prev or (now, now, None, 0, 0, "")
    status = row["status"]
    blocked = status == "challenge" or any(
        p.get("http") == 403 for p in row["probes"].values()
    )
    if phase in ("stable", "expired"):
        if blocked:
            db.execute("UPDATE trials SET resume=? WHERE ip=?", (now + DAY, ip))
        return False
    if last > now or now - last > 8 * HOUR or status != "match":
        matched = None
    if blocked:
        resume = now + DAY
    if now >= start + 28 * DAY:
        phase = "expired"
    elif blocked:
        phase, matched = "paused", None
    elif status == "match":
        matched = now if matched is None else matched
        phase = "stable" if now - matched >= 3 * DAY else "observing"
    elif (
        status != "drift"
        or probes.verdict(row["probes"], "JP", "6", ip) != "drift"
        or row["family"] != "6"
        or row["exit"] != ip
        or row["probes"]["cloudflare"].get("region") != "JP"
    ):
        phase = "withheld"
    elif now < eligible:
        phase = "cooldown"
    else:
        # Commit before the first request. A crash consumes this slot.
        db.execute("INSERT INTO attempts VALUES (?,?,?)", (ip, now, "pending"))
        phase, eligible = "reserved", now + DAY
    db.execute(
        "INSERT OR REPLACE INTO trials VALUES (?,?,?,?,?,?,?)",
        (ip, start, now, matched, resume, eligible, phase),
    )
    return phase == "reserved"


def attempt(db, ip, now, route):
    codes = []
    phase = "requested"
    for name, url in PAGES.items():
        code, body = route.get(url)
        codes.append(f"{name}={code}")
        if (
            code == 403
            or probes.parse(name, code, body).get("error") == "challenge"
            or "g-recaptcha" in body.lower()
            or "/sorry/" in body.lower()
        ):
            phase = "paused"
            break
        if code != 200:
            phase = "incomplete"
            break
    with db:
        db.execute(
            "UPDATE attempts SET result=? WHERE ip=? AND at=?",
            (" ".join(codes), ip, now),
        )
        db.execute(
            "UPDATE trials SET phase=?,resume=? WHERE ip=?",
            (phase, now + DAY if phase == "paused" else 0, ip),
        )


def run_target(db, config, t):
    ip = public6(t["exit"])
    current = db.execute("SELECT resume FROM trials WHERE ip=?", (ip,)).fetchone()
    if current and current[0] > time.time():
        return
    with gateway(config["xray"], t["node"]) as route:
        row = probes.observe(
            route,
            {"name": t["name"], "expected": "JP", "public_ip": ip},
            stop_on_forbidden=True,
        )
        history.save(db, row)
        with db:
            active = advance(db, ip, row)
        if active:
            attempt(db, ip, row["at"], route)


def report(db, targets):
    def date(value):
        return time.strftime("%Y-%m-%d %H:%M", time.gmtime(value)) if value else "—"

    for t in targets:
        ip = public6(t["exit"])
        info = db.execute(
            "SELECT phase,started,matched,resume,eligible FROM trials WHERE ip=?", (ip,)
        ).fetchone()
        if not info:
            yield [t["name"], "unavailable"] + ["—"] * 5
            continue
        phase, start, matched, resume, eligible = info
        at, result = db.execute(
            "SELECT at,result FROM attempts WHERE ip=? ORDER BY at DESC LIMIT 1", (ip,)
        ).fetchone() or (None, "—")
        due = max(eligible, resume)
        if phase in ("stable", "expired", "observing") or due >= start + 28 * DAY:
            due = None
        yield [
            t["name"],
            phase,
            date(at),
            result,
            date(due),
            date(matched),
            date(start + 28 * DAY),
        ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--activate",
        action="store_true",
        required=True,
        help="enable bounded IPv6 trial",
    )
    parser.parse_args()
    import fcntl

    os.umask(0o077)
    state = Path(os.environ["STATE_DIRECTORY"])
    source = Path(os.environ["CREDENTIALS_DIRECTORY"]) / "routes.json"
    config = json.loads(source.read_text(encoding="utf8"))
    validate(config)
    with (state / "run.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        db = history.database(state / "history.sqlite")
        failed = False
        try:
            prepare(db)
            for index, t in enumerate(config["targets"]):
                try:
                    run_target(db, config, t)
                except (OSError, RuntimeError) as exc:
                    print(f"target {index + 1} unavailable ({type(exc).__name__})")
                    failed = True
            history.dashboard(
                state / "index.html",
                history.records(db),
                history.trends(db, int(time.time())),
                list(report(db, config["targets"])),
            )
        finally:
            db.close()
        return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
