"""UTC history, change confirmation, cooldown and notification queue."""

import datetime as dt
import html
import json
import os
import sqlite3
import time
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path


def database(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    db = sqlite3.connect(path, timeout=10)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS observations(
            id INTEGER PRIMARY KEY, at INTEGER, name TEXT, family TEXT, payload TEXT);
        CREATE INDEX IF NOT EXISTS recent ON observations(name,family,at);
        CREATE INDEX IF NOT EXISTS daily ON observations(at);
        CREATE TABLE IF NOT EXISTS states(
            name TEXT, family TEXT, stable TEXT, candidate TEXT, hits INTEGER,
            until_time INTEGER, PRIMARY KEY(name,family));
        CREATE TABLE IF NOT EXISTS notices(
            id INTEGER PRIMARY KEY, at INTEGER, text TEXT, sent INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS reports(day TEXT PRIMARY KEY);
    """)
    return db


def cooling(db, name, family, now):
    row = db.execute(
        "SELECT until_time FROM states WHERE name=? AND family=?", (name, family)
    ).fetchone()
    return row and row[0] > now


def cells(row):
    p = row["probes"]

    def signal(key, field="region"):
        probe = p.get(key, {})
        return probe.get(field) or probe.get("error") or "-"

    return [
        row["name"],
        row["family"],
        row["expected"],
        row.get("exit") or "-",
        signal("terms"),
        signal("play"),
        signal("youtube"),
        signal("premium"),
        signal("gemini", "page"),
        signal("cloudflare"),
        row["status"],
    ]


def fingerprint(row):
    # YouTube is diagnostic only. Changes there must not override Terms/Play.
    fields = cells(row)
    return "/".join(fields[i] for i in (10, 2, 4, 5, 8, 3))


def save(db, row, confirmations=2, cooldown=21600, notify=False):
    key = row["name"], row["family"]
    now, status = row["at"], row["status"]
    current = fingerprint(row)
    with db:
        db.execute(
            "INSERT INTO observations(at,name,family,payload) VALUES (?,?,?,?)",
            (now, *key, json.dumps(row, ensure_ascii=False)),
        )
        previous = db.execute(
            "SELECT stable,candidate,hits FROM states WHERE name=? AND family=?", key
        ).fetchone()
        stable, candidate, hits = previous or (None, None, 0)
        hits = hits + 1 if current == candidate else 1
        until = now + cooldown if status == "challenge" else 0
        alert = None
        initial_ok = not stable and status == "match" and cells(row)[8] == "reachable"
        if current != stable and (initial_ok or until or hits >= confirmations):
            if not initial_ok:
                alert = f"{key[0]} [{key[1]}] {stable or 'initial'} → {current}"
                db.execute(
                    "INSERT INTO notices(at,text,sent) VALUES (?,?,?)",
                    (now, alert, 0 if notify else -1),
                )
            stable = current
        db.execute(
            "INSERT OR REPLACE INTO states VALUES (?,?,?,?,?,?)",
            (*key, stable, current, hits, until),
        )
    return alert


def records(db, day=None):
    if day:
        start = int(
            dt.datetime.combine(
                dt.date.fromisoformat(day), dt.time(), dt.timezone.utc
            ).timestamp()
        )
        rows = db.execute(
            "SELECT payload FROM observations WHERE at>=? AND at<? ORDER BY id",
            (start, start + 86400),
        )
    else:
        rows = db.execute(
            "SELECT payload FROM observations WHERE id IN "
            "(SELECT max(id) FROM observations GROUP BY name,family) ORDER BY id"
        )
    return [json.loads(r[0]) for r in rows]


def summary(rows):
    counts = defaultdict(Counter)
    for r in rows:
        counts[r["family"]][r["status"]] += 1
    return "\n".join(
        f"{family}: " + " ".join(f"{k}={v}" for k, v in sorted(c.items()))
        for family, c in sorted(counts.items())
    )


def daily(db, day):
    rows = records(db, day)
    if not rows:
        return
    with db:
        if db.execute("INSERT OR IGNORE INTO reports VALUES (?)", (day,)).rowcount:
            db.execute(
                "INSERT INTO notices(at,text) VALUES (?,?)",
                (int(time.time()), "IP-Sentinel UTC " + day + "\n" + summary(rows)),
            )


def deliver(db, telegram):
    token = os.environ[telegram["token_env"]]
    chat = os.environ[telegram["chat_env"]]
    if not token or not chat or "/" in token:
        raise ValueError("invalid Telegram credentials")
    url = "https://api.telegram.org/bot" + token + "/sendMessage"
    from .routes import opener

    for i, message in db.execute(
        "SELECT id,text FROM notices WHERE sent=0 ORDER BY id LIMIT 20"
    ).fetchall():
        data = urllib.parse.urlencode({"chat_id": chat, "text": message}).encode()
        with opener().open(url, data, timeout=10) as response:
            if json.load(response).get("ok") is not True:
                raise RuntimeError("notification failed")
        with db:
            db.execute("UPDATE notices SET sent=1 WHERE id=?", (i,))


def trends(db, now, window=72 * 3600):
    # Adjacent observation periods, grouped by verified IP and requested route.
    data = defaultdict(lambda: [Counter(), Counter()])
    for at, payload in db.execute(
        "SELECT at,payload FROM observations WHERE at>=? AND at<=? ORDER BY id",
        (now - 2 * window, now),
    ):
        row = json.loads(payload)
        key = (row["name"], row["family"], row.get("exit") or "-", row["expected"])
        data[key][int(at >= now - window)][row["status"]] += 1
    return [
        {
            "name": name,
            "family": af,
            "exit": ip,
            "expected": expected,
            "previous": dict(before),
            "current": dict(after),
        }
        for (name, af, ip, expected), (before, after) in data.items()
    ]


def dashboard(path, rows, changes=None, trials=None):
    headers = [
        "UTC",
        "线路",
        "请求族",
        "预期",
        "回显出口",
        "条款",
        "Play",
        "YouTube",
        "Premium",
        "Gemini 网页",
        "CF",
        "判定",
    ]

    def tr(values, tag, cls=""):
        body = "".join(f"<{tag}>{html.escape(str(x))}</{tag}>" for x in values)
        return f'<tr class="{html.escape(cls)}">{body}</tr>'

    out = [
        """<!doctype html><html lang="zh"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>IP-Sentinel 出口监测</title><style>
body{font:15px system-ui;margin:3%;color:#17253c;background:#f6f8fb}
table{border-collapse:collapse;background:white;width:100%;white-space:nowrap}
th,td{padding:.65rem;border-bottom:1px solid #d7deed;text-align:left}
th{color:white;background:#183758;position:sticky;top:0}
td:last-child{color:#a13518;font-weight:bold}.match td:last-child{color:#067859}
.drift,.wrong_exit{background:#fff2ea}section{overflow:auto;max-height:73vh}
pre{line-height:1.65} </style><h1>IP-Sentinel 出口监测</h1>
<p>地区结论取自 Google 条款与 Play。Gemini 仅表示未登录页面状态。回显出口由 Cloudflare 提供。</p>
<pre>""",
        html.escape(summary(rows)),
        "</pre><section><table>",
        tr(headers, "th"),
    ]
    for row in rows:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(row["at"]))
        out.append(tr([stamp] + cells(row), "td", row["status"]))
    out.append("</table></section>")
    if trials:
        out.append(
            "<h2>日本 IPv6 纠偏试验 · UTC</h2>"
            "<p>HTTP 状态只记录请求结果。是否恢复请看后续无地区参数的条款和 Play 结果。</p>"
            "<section><table>"
        )
        out.append(
            tr(
                [
                    "线路",
                    "阶段",
                    "上次尝试",
                    "响应",
                    "最早可再试",
                    "连续 JP 起点",
                    "截止",
                ],
                "th",
            )
        )
        for trial in trials:
            out.append(tr(trial, "td"))
        out.append("</table></section>")
    if changes:
        out.append("<h2>相邻 72 小时观测次数</h2><section><table>")
        out.append(
            tr(["线路", "请求族", "出口", "预期", "前 72 小时", "最近 72 小时"], "th")
        )
        for change in changes:
            values = [change[k] for k in ("name", "family", "exit", "expected")]
            for period in ("previous", "current"):
                values.append(
                    " ".join(f"{k}={v}" for k, v in change[period].items()) or "—"
                )
            out.append(tr(values, "td"))
        out.append("</table></section>")
    out.append("</html>")
    path = Path(path)
    tmp = path.with_suffix(".tmp.html")
    tmp.write_text("".join(out), encoding="utf8")
    tmp.replace(path)
