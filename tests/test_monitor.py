"""Offline tests: python -m unittest discover -s tests -v."""

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from sentinel import history, monitor, probes, routes, transport
from sentinel.__main__ import cycle, selected


def sample(region="JP", ip="8.8.8.8"):
    return {
        "cloudflare": f"ip={ip}\nloc=JP",
        "terms": f"<a>Country version:</a> {'Japan' if region == 'JP' else 'China'}</p>",
        "play": f"<footer><div>{'Japan' if region == 'JP' else 'China'} (English (United States))</div></footer>",
        "gemini": "<title>Google Gemini</title>",
        "youtube": '{"GL":"US"}',
        "premium": '{"INNERTUBE_CONTEXT_GL":"US"}',
    }


def observe(region="JP", ip="8.8.8.8", family="4"):
    agent = Mock(family=family)
    agent.get.side_effect = [(200, v) for v in sample(region, ip).values()]
    return probes.observe(agent, {"name": "test", "expected": "JP"})


class ProductTests(unittest.TestCase):
    def test_split_region(self):
        r = observe("CN", "2001:4860:4860::8888", "6")
        self.assertEqual(r["status"], "drift")
        self.assertEqual(r["probes"]["youtube"]["region"], "US")
        self.assertEqual(r["probes"]["gemini"]["page"], "reachable")
        self.assertEqual(r["probes"]["cloudflare"]["region"], "JP")

    def test_wrong_stack(self):
        self.assertEqual(observe(family="6")["status"], "wrong_exit")
        self.assertEqual(observe(family="auto")["status"], "match")
        self.assertEqual(probes.verdict(observe()["probes"], "JP", "4", "1.1.1.1"), "wrong_exit")

    def test_conflicting_or_missing(self):
        p = observe()["probes"]
        p["play"]["region"] = "US"
        self.assertEqual(probes.verdict(p, "JP", "4"), "conflict")
        del p["play"]
        self.assertEqual(probes.verdict(p, "JP", "4"), "unknown")

    def test_untrusted_or_changed_markup(self):
        for name, html in [
            ("play", "<div>Japan (English)</div>"),
            ("terms", "Country version: Japan"),
            ("gemini", "<title>Consent</title>"),
            ("youtube", '{"GL":"CN","GL":"JP"}'),
            ("cloudflare", "ip=127.0.0.1"),
        ]:
            self.assertEqual(probes.parse(name, 200, html)["error"], "unrecognized")
        self.assertEqual(probes.parse("play", 302, "Japan")["error"], "http")

    def test_gemini(self):
        self.assertEqual(
            probes.parse(
                "gemini", 200, "<title>Google Gemini</title>Not available in your country"
            )["page"],
            "restricted",
        )
        self.assertEqual(
            probes.parse(
                "gemini",
                200,
                "<title>Google Gemini</title><script>Not available in your country</script>",
            )["page"],
            "reachable",
        )

    def test_transport_retry_challenge_stops(self):
        r = Mock(family="4")
        r.get.side_effect = [
            (200, sample()["cloudflare"]),
            (0, ""),
            (200, sample()["terms"]),
            (429, ""),
        ]
        row = probes.observe(r, {"name": "a", "expected": "US"})
        self.assertEqual(row["status"], "challenge")
        self.assertTrue(row["probes"]["terms"]["retried"])
        self.assertEqual(r.get.call_count, 4)


class StateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = history.database(self.root / "h.sqlite")
        self.addCleanup(self.db.close)

    def test_confirm_recovery(self):
        changes = [
            history.save(self.db, observe(cc))
            for cc in ("JP", "CN", "JP", "CN", "CN", "CN", "JP", "JP")
        ]
        self.assertEqual(
            list(map(bool, changes)), [False, False, False, False, True, False, False, True]
        )
        self.assertIn("drift", changes[4])
        self.assertIn("match", changes[-1])

    def test_comparison_separates_periods_and_ips(self):
        now = 1704067200
        for start, region, ip in [
            (now - 4 * 86400, "CN", "8.8.8.8"),
            (now, "JP", "8.8.8.8"),
            (now, "JP", "1.1.1.1"),
        ]:
            history.save(self.db, dict(observe(region, ip), at=start))
        a, b = history.trends(self.db, now)
        self.assertEqual(a["previous"], {"drift": 1})
        self.assertEqual(a["current"], {"match": 1})
        self.assertFalse(b["previous"])

    def test_cooldown(self):
        r = dict(observe(), status="challenge")
        self.assertTrue(history.save(self.db, r, cooldown=3600))
        self.assertTrue(history.cooling(self.db, "test", "4", r["at"] + 3599))
        self.assertFalse(history.cooling(self.db, "test", "4", r["at"] + 3600))
        with patch.object(monitor, "check") as fn:
            self.assertEqual(
                monitor.run(self.db, {}, [({"name": "test", "families": ["4", "6"]}, None)]), []
            )
            fn.assert_not_called()

    def test_dashboard_and_daily(self):
        for family in ("4", "auto"):
            history.save(self.db, dict(observe(family=family), at=1704067200, name="<b>test</b>"))
        history.daily(self.db, "2024-01-01")
        history.daily(self.db, "2024-01-01")
        self.assertEqual(self.db.execute("select count(*) from notices").fetchone()[0], 1)
        rows = history.records(self.db, "2024-01-01")
        self.assertEqual(len(rows), 2)
        self.assertEqual(len(history.records(self.db, "2023-12-31")), 0)
        history.dashboard(self.root / "a.html", rows)
        page = (self.root / "a.html").read_text(encoding="utf-8")
        self.assertIn("&lt;b&gt;test", page)
        self.assertIn("auto: match=1", page)
        self.assertNotIn("<b>test", page)

    @patch.dict(os.environ, TEST_TG="123:fake", TEST_ID="42")
    @patch.object(routes, "opener")
    def test_notification_retry(self, op):
        opts = {"token_env": "TEST_TG", "chat_env": "TEST_ID"}
        history.save(self.db, observe("CN"), confirmations=1, notify=True)
        op.return_value.open.side_effect = [io.BytesIO(b'{"ok":false}'), io.BytesIO(b'{"ok":true}')]
        with self.assertRaises(RuntimeError):
            history.deliver(self.db, opts)
        history.deliver(self.db, opts)
        history.deliver(self.db, opts)
        self.assertEqual(op.return_value.open.call_count, 2)
        self.assertEqual(self.db.execute("select sent from notices").fetchone()[0], 1)

    @patch("sentinel.monitor.Route")
    def test_cli_cycle(self, route):
        route.return_value.family = "4"
        route.return_value.get.side_effect = [(200, v) for v in sample().values()]
        cfg = {"targets": [{"name": "x", "families": ["4"], "expected": "JP"}]}
        self.assertEqual(cycle(cfg, self.db, self.root), 0)
        self.assertTrue((self.root / "index.html").exists())
        self.assertEqual(history.records(self.db)[0]["status"], "match")


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.node = {
            "type": "vless",
            "name": "n",
            "server": "8.8.8.8",
            "port": 443,
            "reality-opts": {"support-x25519mlkem768": True},
            "interface-name": "untrusted",
        }
        self.cfg = {
            "targets": [{"pattern": "n", "expected": "JP"}],
            "subscription": {"url_env": "TEST_URL", "mihomo": "mihomo"},
            "remnawave": {"base": "https://example.org", "token_env": "TEST_TOKEN"},
        }

    def test_sanitized(self):
        clean = routes.proxy(self.node, 0)
        self.assertTrue(clean["reality-opts"]["support-x25519mlkem768"])
        self.assertNotIn("interface-name", clean)
        for change in (
            {"plugin": "x"},
            {"dialer-proxy": "x"},
            {"server": "127.0.0.1"},
            {"network": "ws"},
            {"type": "direct"},
            {"skip-cert-verify": True},
        ):
            with self.assertRaises(ValueError):
                routes.proxy(self.node | change, 0)

    @patch.dict(os.environ, TEST_TOKEN="testonly", TEST_URL="https://example.net/me")
    @patch.object(routes, "download")
    def test_panel_intersection(self, download):
        for disabled in (False, True):
            download.side_effect = [
                json.dumps({"proxies": [self.node]}).encode(),
                json.dumps(
                    {
                        "response": [
                            {
                                "address": "8.8.8.8",
                                "port": 443,
                                "remark": "relay",
                                "isDisabled": disabled,
                            }
                        ]
                    }
                ).encode(),
            ]
            tasks = monitor.plan(self.cfg)
            self.assertEqual(len(tasks), 1)
            self.assertEqual(bool(tasks[0][0].get("blocked")), disabled)
            self.assertEqual(tasks[0][0]["families"], ["4", "6", "auto"])
            download.assert_called_with("https://example.org/api/hosts", "testonly")
            if disabled:
                self.assertEqual(monitor.check(tasks[0], self.cfg)[0]["status"], "panel_mismatch")

    def test_selection_fails_closed(self):
        tasks = [({"name": "a"}, None), ({"name": "b"}, None)]
        self.assertEqual(selected(tasks, ["a"]), tasks[:1])
        with self.assertRaises(ValueError):
            selected(tasks, ["a", "c"])

    def test_snapshot_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "snapshot.json")
            path.write_text(
                json.dumps(
                    [
                        {"address": "8.8.8.8", "port": 443, "remark": "skip", "is_disabled": True},
                        {"address": "1.1.1.1", "port": 443, "remark": "ok", "is_hidden": False},
                    ]
                )
            )
            self.assertEqual(routes.hosts({"snapshot": str(path)}), {("1.1.1.1", 443): "ok"})

    def test_implicit_direct(self):
        with self.assertRaises(ValueError):
            monitor.plan({"targets": [{"name": "n", "expected": "JP", "proxi": "n"}]})
        with self.assertRaises(ValueError):
            monitor.plan(
                {"targets": [{"name": "n", "expected": "JP", "families": ["auto", "auto"]}]}
            )

    def test_no_http(self):
        with self.assertRaises(ValueError):
            routes.download("http://example.org", "token")

    @patch.object(transport, "request")
    def test_http_connect_address_family(self, request):
        request.side_effect = [
            (200, '{"Answer":[{"type":28,"data":"2001:4860:4860::8888"}]}'),
            (200, "ok"),
        ]
        agent = transport.Route("6", "http://127.0.0.1:3344")
        self.assertEqual(agent.get("https://play.google.com/store"), (200, "ok"))
        self.assertIn("play.google.com:443:[2001:4860:4860::8888]:443", request.call_args.args[2])

    @patch.object(
        transport, "request", return_value=(200, '{"Answer":[{"type":1,"data":"127.0.0.1"}]}')
    )
    def test_dns_no_fallback(self, request):
        self.assertEqual(
            transport.Route("4", "http://127.0.0.1:1").get("https://play.google.com/"), (0, "")
        )
        self.assertEqual(request.call_count, 1)
