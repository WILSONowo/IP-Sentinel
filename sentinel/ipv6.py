"""Strict IPv6-only, single-exit Xray subprocess. See docs/correction.md."""

import http.client
import json
import socket
import ssl
import subprocess
import tempfile
import time
from contextlib import contextmanager
from ipaddress import IPv6Address, IPv6Network
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

from .transport import LIMIT


def public6(value):
    if not isinstance(value, str):
        raise TypeError("literal IPv6 address required")
    ip = IPv6Address(value)
    if (
        ip not in IPv6Network("2000::/3")
        or not ip.is_global
        or ip.is_multicast
        or ip.ipv4_mapped
        or ip.scope_id
    ):
        raise ValueError("a global IPv6 address is required")
    return str(ip)


def xray_config(node, path):
    # Only the bare VLESS Reality endpoint is imported. No routing or DNS from a profile.
    if (
        node["type"] != "vless"
        or node["tls"] is not True
        or node["network"] != "tcp"
        or node["flow"] != "xtls-rprx-vision"
        or node.get("dialer-proxy")
        or not 0 < int(node["port"]) <= 65535
    ):
        raise ValueError("requires direct TCP VLESS Reality Vision")
    reality = node["reality-opts"]
    user = {"id": str(UUID(node["uuid"])), "encryption": "none", "flow": node["flow"]}
    endpoint = {
        "address": public6(node["server"]),
        "port": int(node["port"]),
        "users": [user],
    }
    stream = {
        "network": "tcp",
        "security": "reality",
        "realitySettings": {
            "fingerprint": node["client-fingerprint"],
            "serverName": node["servername"],
            "publicKey": reality["public-key"],
            "shortId": reality["short-id"],
        },
    }
    return {
        "log": {"loglevel": "none"},
        "inbounds": [{"listen": path, "protocol": "http", "settings": {}}],
        "outbounds": [
            {"tag": "deny", "protocol": "blackhole"},
            {
                "tag": "edge",
                "protocol": "vless",
                "settings": {"vnext": [endpoint]},
                "streamSettings": stream,
            },
        ],
        "routing": {
            "domainStrategy": "AsIs",
            "rules": [
                {
                    "type": "field",
                    "ip": ["2000::/3"],
                    "port": "443",
                    "network": "tcp",
                    "outboundTag": "edge",
                }
            ],
        },
    }


@contextmanager
def gateway(executable, node):
    with (
        tempfile.TemporaryDirectory() as folder,
        _gateway(executable, node, str(Path(folder) / "proxy.sock")) as route,
    ):
        yield route


@contextmanager
def _gateway(executable, node, path):
    payload = json.dumps(xray_config(node, path)).encode()
    with subprocess.Popen(
        [executable, "run", "-format", "json", "-config", "stdin:"],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env={"PATH": "/usr/local/bin:/usr/bin:/bin", "GOMEMLIMIT": "64MiB"},
    ) as proc:
        try:
            proc.stdin.write(payload)
            proc.stdin.close()
            for _ in range(60):
                if proc.poll() is not None:
                    raise RuntimeError("isolated core exited")
                try:
                    with socket.socket(socket.AF_UNIX) as client:
                        client.settimeout(0.15)
                        client.connect(path)
                        break
                except OSError:
                    time.sleep(0.1)
            else:
                raise RuntimeError("isolated core unavailable")
            yield StrictRoute(path)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(3)
                except subprocess.TimeoutExpired:
                    proc.kill()


class StrictRoute:
    family = "6"

    def __init__(self, proxy):
        self.proxy = proxy
        self.cache = {}

    def _send(self, url, host, ip):
        dst = public6(ip)
        parsed = urlsplit(url)
        uri = parsed.path or "/"
        if parsed.query:
            uri += "?" + parsed.query
        lang = (
            "ja-JP,ja;q=0.9"
            if host in {"news.google.com", "www.google.com"}
            else "en-US,en;q=0.9"
        )
        # Never resolve a host on the controller, including on a proxy failure.
        try:
            with socket.socket(socket.AF_UNIX) as sock:
                sock.settimeout(18)
                sock.connect(self.proxy)
                sock.sendall(
                    f"CONNECT [{dst}]:443 HTTP/1.1\r\nHost: [{dst}]:443\r\n\r\n".encode()
                )
                with http.client.HTTPResponse(sock) as tunnel:
                    tunnel.begin()
                    if tunnel.status != 200:
                        return 0, ""
                with ssl.create_default_context().wrap_socket(
                    sock, server_hostname=host
                ) as tls:
                    headers = (
                        f"GET {uri} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n"
                        f"User-Agent: IP-Sentinel/1.0\r\nAccept-Language: {lang}\r\n\r\n"
                    )
                    tls.sendall(headers.encode("ascii"))
                    with http.client.HTTPResponse(tls) as response:
                        response.begin()
                        if response.status != 200:
                            return response.status, ""
                        body = response.read(LIMIT + 1)
                        if len(body) <= LIMIT:
                            return 200, body.decode("utf8", errors="replace")
        except (OSError, http.client.HTTPException):
            pass
        return 0, ""

    def get(self, url):
        target = urlsplit(url)
        host = target.hostname
        if any(ord(c) < 33 for c in url):
            raise ValueError("invalid URL")
        if (
            target.scheme != "https"
            or target.netloc != host
            or host
            not in {
                "www.cloudflare.com",
                "policies.google.com",
                "play.google.com",
                "www.youtube.com",
                "gemini.google.com",
                "news.google.com",
                "www.google.com",
            }
        ):
            raise ValueError("unsupported destination")
        if host not in self.cache:
            status, body = self._send(
                f"https://dns.google/resolve?name={host}&type=AAAA",
                "dns.google",
                "2001:4860:4860::8888",
            )
            if status != 200:
                return (status if status in (429, 403) else 0), ""
            try:
                self.cache[host] = next(
                    public6(a["data"])
                    for a in json.loads(body)["Answer"]
                    if a["type"] == 28
                )
            except (ValueError, KeyError, StopIteration, TypeError):
                return 0, ""
        return self._send(url, host, self.cache[host])
