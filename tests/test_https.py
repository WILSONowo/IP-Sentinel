"""Loopback-only HTTPS contract tests. Run python -m unittest discover -s tests."""

import json
import os
import shutil
import ssl
import subprocess
import tempfile
import threading
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

from sentinel import routes


@unittest.skipUnless(shutil.which("openssl"), "needs openssl for ephemeral localhost cert")
class HttpsTests(unittest.TestCase):
    def test_https_contract(self):
        calls = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                calls.append((self.path, self.headers.get("Authorization")))
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", "/trap")
                    self.end_headers()
                    return
                self.send_response(200)
                self.end_headers()
                if self.path == "/api/hosts":
                    self.wfile.write(
                        json.dumps(
                            {
                                "response": [
                                    {
                                        "address": "2001:4860:4860:0:0:0:0:8888",
                                        "port": 443,
                                        "remark": "live",
                                    },
                                    {
                                        "address": "1.1.1.1",
                                        "port": 443,
                                        "remark": "hidden",
                                        "isHidden": True,
                                    },
                                ]
                            }
                        ).encode()
                    )
                elif self.path == "/profile":
                    self.wfile.write(b"proxies: [{name: 'demo', type: 'ss'}]\n")

        with tempfile.TemporaryDirectory() as tmp:
            cert, key = (Path(tmp, n) for n in ("cert.pem", "key.pem"))
            subprocess.run(
                [
                    "openssl",
                    "req",
                    "-newkey",
                    "rsa:2048",
                    "-nodes",
                    "-x509",
                    "-days",
                    "1",
                    "-subj",
                    "/CN=localhost",
                    "-addext",
                    "subjectAltName=IP:127.0.0.1",
                    "-keyout",
                    str(key),
                    "-out",
                    str(cert),
                ],
                check=True,
                capture_output=True,
            )
            server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            server_ctx.load_cert_chain(cert, key)
            client_ctx = ssl.create_default_context(cafile=str(cert))
            with HTTPServer(("127.0.0.1", 0), Handler) as server:
                server.socket = server_ctx.wrap_socket(server.socket, server_side=True)
                base = f"https://127.0.0.1:{server.server_port}"
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    with (
                        patch.object(ssl, "_create_default_https_context", return_value=client_ctx),
                        patch.dict(os.environ, PANEL_TEST="synthetic", SUB_TEST=base + "/profile"),
                    ):
                        result = routes.hosts({"base": base, "token_env": "PANEL_TEST"})
                        self.assertEqual(result, {("2001:4860:4860::8888", 443): "live"})
                        self.assertEqual(
                            routes.profile({"url_env": "SUB_TEST"})["demo"]["type"], "ss"
                        )
                        with self.assertRaises(urllib.error.HTTPError) as exc:
                            routes.download(base + "/redirect", "synthetic")
                        exc.exception.close()
                finally:
                    server.shutdown()
                    thread.join(timeout=2)
        self.assertEqual(
            calls,
            [
                ("/api/hosts", "Bearer synthetic"),
                ("/profile", None),
                ("/redirect", "Bearer synthetic"),
            ],
        )
