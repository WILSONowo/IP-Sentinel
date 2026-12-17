"""Expand a local allowlist. Credentials and provider URLs never enter the history."""

import ipaddress
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import nullcontext

from .history import cooling, save
from .probes import NAMES, observe
from .routes import hosts, listener, profile, proxy
from .transport import Route


def plan(config):
    if set(config) - {
        "subscription",
        "remnawave",
        "targets",
        "state_dir",
        "policy",
        "telegram",
        "interval_seconds",
    }:
        raise ValueError("unknown config field")
    sub = config.get("subscription")
    if sub is not None and (not sub or not sub.get("mihomo")):
        raise ValueError("missing core")
    proxies = profile(sub) if sub else {}
    panel = hosts(config["remnawave"]) if "remnawave" in config else None
    seen = set()
    tasks = []
    for spec in config["targets"]:
        if "pattern" in spec:
            matches = [n for n in proxies if re.fullmatch(spec["pattern"], n)]
            if not matches:
                raise ValueError("no proxy matched")
        else:
            matches = [spec.get("proxy")]
            if sub and "proxy" not in spec and not spec.get("source") and not spec.get("device"):
                raise ValueError("implicit direct in a subscription plan")
        for match in matches:
            target = spec.copy()
            if set(spec) - {
                "name",
                "expected",
                "pattern",
                "proxy",
                "source",
                "device",
                "public_ip",
                "families",
            }:
                raise ValueError("unknown target field")
            if match:
                target["name"] = target.get("name", match)
                target["proxy"] = match
                node = proxies[match]
                proxy(node, 0)
                if target.get("source") or target.get("device"):
                    raise ValueError("use subscription.interface for the first hop")
                if panel is not None:
                    key = (str(ipaddress.ip_address(node["server"].strip("[]"))), int(node["port"]))
                    if key not in panel:
                        target["blocked"] = True
            elif not target.get("name") or "proxy" in target:
                raise ValueError("missing name")
            if not isinstance(target["name"], str) or not re.fullmatch(
                r"[^\x00-\x1f\x7f]{1,128}", target["name"]
            ):
                raise ValueError("invalid name")
            if target["expected"] not in NAMES.values():
                raise ValueError("invalid country")
            families = target.get("families", ["4", "6", "auto"] if match else ["4", "6"])
            if not isinstance(families, list) or not families:
                raise ValueError("invalid families")
            for family in families:
                if family not in ("4", "6", "auto") or (target["name"], family) in seen:
                    raise ValueError("invalid or duplicate family")
                if (
                    "public_ip" in target
                    and str(ipaddress.ip_address(target["public_ip"]).version) != family
                ):
                    raise ValueError("public_ip needs one matching family")
                if (
                    "source" in target
                    and str(ipaddress.ip_address(target["source"]).version) != family
                ):
                    raise ValueError("source needs one matching family")
                seen.add((target["name"], family))
            target["families"] = families
            tasks.append((target, proxies.get(match)))
    if not tasks or (panel is not None and not any(n for _, n in tasks)):
        raise ValueError("empty plan or unused panel")
    return tasks


def failure(target, family, reason):
    return {
        "name": target["name"],
        "family": family,
        "at": int(time.time()),
        "expected": target["expected"],
        "probes": {},
        "exit": None,
        "status": reason,
    }


def check(task, cfg):
    target, node = task
    families = target["families"]
    if target.get("blocked"):
        return [failure(target, f, "panel_mismatch") for f in families]
    sub = cfg.get("subscription", {})
    ctx = listener(sub["mihomo"], node, sub.get("interface")) if node else nullcontext()
    results = []
    try:
        with ctx as relay:
            for family in families:
                try:
                    route = Route(
                        family, relay, target.get("source", "auto"), target.get("device", "auto")
                    )
                    results.append(observe(route, target))
                except (ValueError, OSError, subprocess.SubprocessError):
                    results.append(failure(target, family, "binding_or_transport_error"))
                if results[-1]["status"] == "challenge":
                    break
    except (RuntimeError, OSError, subprocess.SubprocessError):
        return [failure(target, f, "listener_error") for f in families]
    return results


def run(db, config, tasks):
    options = config.get("policy", {})
    if set(options) - {"workers", "confirmations", "cooldown_seconds", "retention_days"}:
        raise ValueError("unknown policy field")
    n = int(options.get("workers", 2))
    hits = int(options.get("confirmations", 2))
    pause = int(options.get("cooldown_seconds", 21600))
    keep = int(options.get("retention_days", 90))
    if not (1 <= n <= 6 and 1 <= hits <= 10 and pause >= 600 and keep >= 6):
        raise ValueError("invalid policy")
    now = int(time.time())
    ready = []
    for target, node in tasks:
        if not any(cooling(db, target["name"], f, now) for f in ("4", "6", "auto")):
            ready.append((target, node))
    rows = []
    with ThreadPoolExecutor(max_workers=n) as pool:
        futures = [pool.submit(check, t, config) for t in ready]
        for future in as_completed(futures):
            for row in future.result():
                alert = save(db, row, hits, pause, "telegram" in config)
                if alert:
                    print("ALERT", alert, flush=True)
                rows.append(row)
    with db:
        db.execute("DELETE FROM observations WHERE at<?", (now - keep * 86400,))
        db.execute("DELETE FROM notices WHERE at<?", (now - keep * 86400,))
    order = {(t["name"], f): i for i, (t, _) in enumerate(tasks) for f in t["families"]}
    return sorted(rows, key=lambda row: order[row["name"], row["family"]])
