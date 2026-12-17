"""Read-only, unsigned product observations. See docs/monitor.md for interpretation."""

import html
import re
import time
from ipaddress import ip_address

import pycountry

# Based on scott-leung/IP-Sentinel 66e2d43. No gl/country overrides or cookies.
PROBES = {
    "cloudflare": "https://www.cloudflare.com/cdn-cgi/trace",
    "terms": "https://policies.google.com/terms/embedded?hl=en",
    "play": "https://play.google.com/store/apps?hl=en",
    "gemini": "https://gemini.google.com/app?hl=en",
    "youtube": "https://www.youtube.com/",
    "premium": "https://www.youtube.com/premium",
}
MARKET = re.compile(r'"(?:GL|INNERTUBE_CONTEXT_GL)"\s*:\s*"([A-Z]{2})"')
NAMES = {c.name.casefold(): c.alpha_2 for c in pycountry.countries}
NAMES.update(
    {
        "hong kong sar china": "HK",
        "macao sar china": "MO",
        "macau": "MO",
        "taiwan": "TW",
        "south korea": "KR",
        "korea": "KR",
        "vietnam": "VN",
        "iran": "IR",
        "russia": "RU",
        "turkey": "TR",
        "china mainland": "CN",
        "mainland china": "CN",
        "united states of america": "US",
        "czech republic": "CZ",
    }
)


def country(text):
    return NAMES.get(" ".join(html.unescape(text).casefold().split()))


def parse(name, status, body):
    row = {"http": status}
    if (
        status == 429
        or "/sorry/index" in body[:8192]
        or "our systems have detected unusual traffic" in body[:8192].lower()
    ):
        return dict(row, error="challenge")
    if status != 200:
        return dict(row, error="transport" if not status else "http")
    if name == "cloudflare":
        values = dict(line.split("=", 1) for line in body.splitlines() if "=" in line)
        try:
            ip = ip_address(values["ip"])
            if ip.is_global and not ip.is_multicast:
                row["exit"] = str(ip)
        except (ValueError, KeyError):
            pass
        if re.fullmatch("[A-Z]{2}", values.get("loc", "")):
            row["region"] = values["loc"]
    elif name in ("youtube", "premium"):
        codes = set(MARKET.findall(body))
        if len(codes) == 1:
            row["region"] = codes.pop()
    elif name == "terms":
        m = re.search(r"Country version:\s*</a>\s*([^<]{1,96})</p>", body, re.I)
        if m:
            row["region"] = country(m[1])
    elif name == "play":
        # Only the visible locale at the end of the footer. Ignore app names and embedded JSON.
        end = body.rfind("</footer>")
        if end != -1:
            tail = body[max(0, end - 1200) : end]
            labels = re.findall(
                r">([^<>()]{1,96})\s+\(English(?: \([^<>]*\))?\)</", tail
            )
            if len(labels) == 1:
                row["region"] = country(labels[0])
    elif name == "gemini":
        visible = re.sub(r"(?is)<(script|style)\b[^>]*>.*?</\1>", "", body)
        if re.search(
            r"(?i)(?:not (?:yet )?(?:available|supported)|unavailable) in your (?:country|region|location)",
            visible,
        ):
            row["page"] = "restricted"
        elif re.search(r"<title[^>]*>[^<]*Google Gemini[^<]*</title>", visible, re.I):
            row["page"] = "reachable"
    if not any(row.get(k) for k in ("page", "region", "exit")):
        row["error"] = "unrecognized"
    return row


def verdict(probes, expected, family, public_ip=None):
    exit_ip = probes.get("cloudflare", {}).get("exit")
    if exit_ip and (
        (family != "auto" and str(ip_address(exit_ip).version) != family)
        or (public_ip and ip_address(public_ip) != ip_address(exit_ip))
    ):
        return "wrong_exit"
    if any(p.get("error") == "challenge" for p in probes.values()):
        return "challenge"
    terms, play = (probes.get(k, {}).get("region") for k in ("terms", "play"))
    if not exit_ip or not terms or not play:
        return "unknown"
    if terms != play:
        return "conflict"
    return "match" if terms == expected else "drift"


def observe(route, target, *, stop_on_forbidden=False):
    probes = {}
    for name, url in PROBES.items():
        row = parse(name, *route.get(url))
        if name in ("terms", "play", "gemini") and row.get("error") == "transport":
            retry_url = (
                "https://play.google.com/store/apps/details?id=com.android.chrome&hl=en"
                if name == "play"
                else url
            )
            row = parse(name, *route.get(retry_url))
            row["retried"] = True
        probes[name] = row
        if row.get("error") == "challenge" or (
            stop_on_forbidden and row["http"] == 403
        ):
            break
        if (
            name == "cloudflare"
            and verdict(
                probes, target["expected"], route.family, target.get("public_ip")
            )
            == "wrong_exit"
        ):
            break
        if name == "cloudflare" and not row.get("exit"):
            break
    state = verdict(probes, target["expected"], route.family, target.get("public_ip"))
    return {
        "at": int(time.time()),
        "name": target["name"],
        "expected": target["expected"],
        "family": route.family,
        "exit": probes["cloudflare"].get("exit"),
        "status": state,
        "probes": probes,
    }
