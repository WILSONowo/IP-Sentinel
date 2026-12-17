import json
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from sentinel import correction as trial
from sentinel import history, ipv6, probes

IP = "2001:4860:4860::8888"
NODE = dict(
    type="vless",
    tls=True,
    network="tcp",
    flow="xtls-rprx-vision",
    uuid="00000000-0000-4000-8000-000000000001",
    server=IP,
    port=12345,
    servername="example.org",
    **{
        "client-fingerprint": "chrome",
        "reality-opts": {"public-key": "example", "short-id": "ab"},
    },
)
TARGET = {"name": "test", "exit": IP, "node": NODE}
CONFIG = {"expected": "JP", "xray": str(Path("xray").resolve()), "targets": [TARGET]}


class Bounds(unittest.TestCase):
    def test_endpoint(self):
        trial.validate(CONFIG)
        for address in [
            "127.0.0.1",
            "example.org",
            "::1",
            "::ffff:8.8.8.8",
            "fd00::1",
            "64:ff9b::808:808",
            IP + "%eth0",
            8,
        ]:
            with self.assertRaises((ValueError, TypeError)):
                ipv6.public6(address)
        for bad in [
            dict(CONFIG, targets=[TARGET, TARGET]),
            dict(CONFIG, expected="US"),
            dict(CONFIG, targets=[dict(TARGET, exit="2001:4860:4860::8844")]),
        ]:
            with self.assertRaises(ValueError):
                trial.validate(bad)

    def test_isolated(self):
        cfg = ipv6.xray_config(NODE, "/private/test.sock")
        self.assertEqual(
            [o["protocol"] for o in cfg["outbounds"]], ["blackhole", "vless"]
        )
        self.assertNotIn("port", cfg["inbounds"][0])
        self.assertEqual(cfg["routing"]["rules"][0]["ip"], ["2000::/3"])
        self.assertEqual(cfg["routing"]["rules"][0]["port"], "443")
        with self.assertRaises(ValueError):
            ipv6.xray_config(dict(NODE, tls=False), "/tmp/test")

    def test_no_dns_fallback(self):
        route = ipv6.StrictRoute("/private/socket")
        for reply in [{"type": 1, "data": "8.8.8.8"}, {"type": 28, "data": "::1"}]:
            route._send = Mock(return_value=(200, json.dumps({"Answer": [reply]})))
            self.assertEqual(route.get(trial.PAGES["news"]), (0, ""))
            self.assertEqual(route._send.call_count, 1)
        for url in [
            "http://www.google.com/",
            "https://example.org/",
            "https://www.google.com/\r\nx",
        ]:
            with self.assertRaises(ValueError):
                route.get(url)


class Trial(unittest.TestCase):
    def setUp(self):
        self.db = history.database(":memory:")
        self.addCleanup(self.db.close)
        trial.prepare(self.db)

    def step(self, hours, terms="US", play="US", exit_ip=IP, cf="JP"):
        p = {
            "cloudflare": {"exit": exit_ip, "region": cf},
            "terms": {"region": terms},
            "play": {"region": play},
        }
        row = {
            "at": 1000 + hours * 3600,
            "exit": exit_ip,
            "probes": p,
            "family": "6",
            "status": probes.verdict(p, "JP", "6", IP),
        }
        with self.db:
            return trial.advance(self.db, IP, row)

    def phase(self):
        return next(trial.report(self.db, [TARGET]))[1]

    def test_reject_unconfirmed(self):
        for params in [
            {"exit_ip": "8.8.8.8"},
            {"exit_ip": "2001:4860:4860::8844"},
            {"cf": None},
            {"cf": "US"},
            {"terms": "CN"},
            {"terms": None},
            {"play": None},
        ]:
            self.assertFalse(self.step(0, **params))
        self.assertEqual(self.phase(), "withheld")

    def test_durable_reservation_and_expiry(self):
        self.assertTrue(self.step(0))
        self.assertFalse(self.step(0))
        self.assertFalse(self.step(23))
        self.assertTrue(self.step(24))
        self.assertFalse(self.step(28 * 24))
        self.assertEqual(self.phase(), "expired")

    def test_stop_and_gap(self):
        for h in [0, 72, *range(78, 145, 6)]:
            self.assertFalse(self.step(h, "JP", "JP"))
            self.assertEqual(self.phase(), "stable" if h == 144 else "observing")
        self.assertFalse(self.step(150))

    def test_pause(self):
        self.assertTrue(self.step(0))
        route = Mock()
        route.get.return_value = (429, "")
        trial.attempt(self.db, IP, 1000, route)
        self.assertEqual(self.phase(), "paused")
        self.assertEqual(route.get.call_count, 1)
        with (
            patch.object(trial.time, "time", return_value=2000),
            patch.object(trial, "gateway") as gw,
        ):
            trial.run_target(self.db, CONFIG, TARGET)
            gw.assert_not_called()

    def test_active_and_passive(self):
        route = Mock(family="6")
        route.get.side_effect = [
            (200, "ip=" + IP + "\nloc=JP"),
            (200, "Country version:</a> China</p>"),
            (200, ">China (English)</a></footer>"),
        ] + [(200, "ok")] * 5
        with patch.object(trial, "gateway") as gw:
            gw.return_value.__enter__.return_value = route
            trial.run_target(self.db, CONFIG, TARGET)
        self.assertEqual(self.phase(), "requested")
        calls = [c.args[0] for c in route.get.call_args_list]
        self.assertEqual(
            calls, list(probes.PROBES.values()) + list(trial.PAGES.values())
        )
        self.assertTrue(all("gl=" not in url for url in calls[:-2]))
        self.assertEqual(history.records(self.db)[0]["status"], "drift")
        self.assertNotIn(NODE["uuid"], str(list(trial.report(self.db, [TARGET]))))

    def test_stop_on_forbidden(self):
        route = Mock(family="6")
        route.get.side_effect = [(200, "ip=" + IP + "\nloc=JP"), (403, "")]
        with patch.object(trial, "gateway") as gw:
            gw.return_value.__enter__.return_value = route
            trial.run_target(self.db, CONFIG, TARGET)
        self.assertEqual(self.phase(), "paused")
        self.assertEqual(route.get.call_count, 2)
