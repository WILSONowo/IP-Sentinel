"""HTTPS transport adapted from scott-leung/IP-Sentinel 66e2d43."""

import json
import os
import re
import subprocess
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlsplit

LIMIT = 4_000_000


def binding(family, source="auto", device="auto"):
    if source == "auto" and device == "auto":
        return ["-" + family] if family != "auto" else []
    if family not in ("4", "6") or not re.fullmatch(r"[\w.:-]+", device):
        raise ValueError("invalid binding")
    if source == "auto":
        source = "dev:" + device
    elif ip_address(source).version != int(family):
        raise ValueError("wrong source family")
    if os.name == "nt":
        if device != "auto":
            raise ValueError("use a local source IP on Windows")
        return ["--interface", "host!" + source, "-" + family]
    script = Path(__file__).resolve().parents[1] / "core" / "net_bind.sh"
    args = subprocess.check_output(
        ["bash", str(script), "check", f"{family}|auto|{source}|{device}"],
        timeout=5,
        text=True,
        stderr=subprocess.DEVNULL,
    ).splitlines()
    if args != ["--interface", source.removeprefix("dev:"), "-" + family]:
        raise ValueError("binding unavailable")
    args[1] = ("if!" if source.startswith("dev:") else "host!") + args[1]
    return args


def request(url, proxy=None, args=(), timeout=30):
    cmd = [
        "curl",
        "-q",
        "--silent",
        "--compressed",
        "--proto",
        "=https",
        "--connect-timeout",
        "6",
        "--max-time",
        str(timeout),
        "--max-filesize",
        str(LIMIT),
        "--user-agent",
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/136.0.0.0 Safari/537.36",
        "--header",
        "Accept-Language: en-US,en;q=0.9",
        "--write-out",
        "\n%{http_code}",
        "--config",
        "-",
        *args,
        url,
    ]
    data = ('proxy = "' + proxy + '"\n').encode() if proxy else b""
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in (
            "PATH",
            "SYSTEMROOT",
            "WINDIR",
            "LANG",
            "TMP",
            "TEMP",
            "TMPDIR",
            "SSL_CERT_FILE",
            "SSL_CERT_DIR",
        )
    }
    try:
        res = subprocess.run(
            cmd,
            check=False,
            env=env,
            capture_output=True,
            input=data,
            timeout=timeout + 3,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        return 0, ""
    raw, _, status = res.stdout.rpartition(b"\n")
    if status == b"429":
        return 429, ""
    if res.returncode or not status.isdigit() or len(raw) > LIMIT:
        return 0, ""
    return int(status), raw.decode("utf8", errors="replace")


class Route:
    def __init__(self, family, proxy=None, source="auto", device="auto"):
        self.family = family
        self.proxy = proxy
        self.args = [] if proxy else binding(family, source, device)
        self.cache = {}

    def get(self, url):
        if not self.proxy or self.family == "auto":
            return request(url, self.proxy, self.args)
        # With an HTTP proxy -4/-6 would select the *listener*, not the exit.
        host = urlsplit(url).hostname
        if host not in self.cache:
            rr = 1 if self.family == "4" else 28
            status, body = request(f"https://dns.google/resolve?name={host}&type={rr}", self.proxy)
            if status != 200:
                return (429 if status == 429 else 0), ""
            try:
                addresses = [
                    ip_address(a["data"])
                    for a in json.loads(body).get("Answer", [])
                    if a["type"] == rr
                ]
                self.cache[host] = next(
                    str(a)
                    for a in addresses
                    if a.is_global and not a.is_multicast and str(a.version) == self.family
                )
            except (ValueError, TypeError, KeyError, StopIteration, AttributeError):
                return 0, ""
        ip = self.cache[host]
        dest = f"[{ip}]" if ":" in ip else ip
        return request(url, self.proxy, ["--connect-to", f"{host}:443:{dest}:443"])
