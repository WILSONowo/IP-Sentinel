"""Isolated local listeners for explicitly selected Mihomo proxies."""

import contextlib
import ipaddress
import json
import os
import secrets
import socket
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path


def opener():
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args):
            return None

    return urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())


def download(url, token=None):
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username:
        raise ValueError("HTTPS URL required")
    req = urllib.request.Request(url)
    if token is not None:
        if not token:
            raise ValueError("empty token")
        req.add_header("Authorization", "Bearer " + token)
    with opener().open(req, timeout=15) as response:
        body = response.read(8_000_001)
    if len(body) > 8_000_000:
        raise ValueError("input too large")
    return body


def hosts(options):
    if ("snapshot" in options) == ("base" in options):
        raise ValueError("specify exactly one panel source")
    if "snapshot" in options:
        raw = Path(options["snapshot"]).read_bytes()
    else:
        raw = download(options["base"].rstrip("/") + "/api/hosts", os.environ[options["token_env"]])
    data = json.loads(raw)
    if not isinstance(data, list):
        data = data["response"]
    if isinstance(data, dict):
        data = data["hosts"]

    def normalize(address):
        try:
            return str(ipaddress.ip_address(address.strip("[]")))
        except ValueError:
            return address.lower()

    return {
        (normalize(h["address"]), int(h["port"])): h["remark"]
        for h in data
        if h.get("port")
        and not h.get("isDisabled", h.get("is_disabled", False))
        and not h.get("isHidden", h.get("is_hidden", False))
    }


def profile(options):
    import yaml

    if len({"file", "url_env"} & options.keys()) != 1:
        raise ValueError("specify exactly one source")
    raw = (
        Path(options["file"]).read_bytes()
        if "file" in options
        else download(os.environ[options["url_env"]])
    )
    if len(raw) > 8_000_000:
        raise ValueError("profile too large")
    entries = yaml.safe_load(raw)["proxies"]
    result = {}
    for p in entries:
        name = p["name"]
        if name in result:
            raise ValueError("duplicate proxy name")
        result[name] = p
    return result


def proxy(p, index):
    # Never import the original routing, scripts, plugins, providers or controller.
    if (
        p["type"] not in ("vless", "ss")
        or p.get("network", "tcp") != "tcp"
        or any(p.get(key) for key in ("plugin", "dialer-proxy", "skip-cert-verify"))
    ):
        raise ValueError("unsupported transport")
    server = ipaddress.ip_address(p["server"].strip("[]"))
    if (
        "%" in str(server)
        or not server.is_global
        or server.is_multicast
        or not 0 < int(p["port"]) < 65536
    ):
        raise ValueError("invalid proxy endpoint")
    keys = (
        "type",
        "port",
        "network",
        "uuid",
        "flow",
        "tls",
        "servername",
        "client-fingerprint",
        "password",
        "cipher",
        "packet-encoding",
    )
    selected = {k: p[k] for k in keys if k in p and isinstance(p[k], (str, bool, int))}
    if p.get("reality-opts"):
        selected["reality-opts"] = {
            k: str(p["reality-opts"][k])
            for k in ("public-key", "short-id")
            if k in p["reality-opts"]
        }
        if "support-x25519mlkem768" in p["reality-opts"]:
            selected["reality-opts"]["support-x25519mlkem768"] = bool(
                p["reality-opts"]["support-x25519mlkem768"]
            )
    return dict(selected, server=str(server), name=f"node{index}")


@contextlib.contextmanager
def listener(executable, node, interface=None):
    """One worker-owned, authenticated HTTP port. No modifications to the running client."""
    clean = proxy(node, 0)
    if interface:
        clean["interface-name"] = interface
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    key = secrets.token_hex(20)
    cfg = {
        "port": port,
        "allow-lan": False,
        "bind-address": "127.0.0.1",
        "mode": "rule",
        "ipv6": True,
        "log-level": "error",
        "authentication": ["probe:" + key],
        "skip-auth-prefixes": [],
        "proxies": [clean],
        "rules": ["MATCH,node0"],
    }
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
            "USERPROFILE",
            "HOME",
            "LOCALAPPDATA",
        )
    }
    with tempfile.TemporaryDirectory(prefix="sentinel-") as tmp:
        path = Path(tmp, "config.json")
        path.write_text(json.dumps(cfg), encoding="utf8")
        with subprocess.Popen(
            [executable, "-d", tmp, "-f", str(path)],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as proc:
            try:
                for _ in range(80):
                    if proc.poll() is not None:
                        raise RuntimeError("core exited")
                    try:
                        with socket.create_connection(("127.0.0.1", port), 0.15):
                            break
                    except OSError:
                        time.sleep(0.1)
                else:
                    raise RuntimeError("core did not start")
                path.unlink()
                yield f"http://probe:{key}@127.0.0.1:{port}"
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
