"""Regression: when no WARP tunnel starts, tasks fall back to a direct connection.

On hosts whose direct IPv6 is a black hole yt-dlp then waited socket_timeout
(60 s) for each of YouTube's 8 AAAA addresses: 480 s per extraction, hours per
task. The direct fallback must use IPv4; tunnels and user choices are unchanged.
"""
import logging
import os
import socket
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import requests
import yt_dlp
from urllib3.util import connection as u3_connection

logger_stub = types.ModuleType("HELPERS.logger")
logger_stub.logger = logging.getLogger("test_warp_ipv4")
with mock.patch.dict(sys.modules, {"HELPERS.logger": logger_stub}):
    sys.modules.pop("HELPERS.warp_tunnel", None)
    from HELPERS import warp_tunnel as w

PROXY = "http://127.0.0.1:1"


class DirectFallbackIPv4Test(unittest.TestCase):
    def setUp(self):
        self.enabled, self.proxy = True, None
        self.seen = []

        def fake_request(session, method, url, *a, **k):
            self.seen.append((u3_connection.allowed_gai_family(), k.get("proxies")))
            if "boom" in url:
                raise requests.ConnectionError("simulated")

        for p in (mock.patch.object(yt_dlp.YoutubeDL, "__init__", yt_dlp.YoutubeDL.__init__),
                  mock.patch.object(requests.Session, "request", fake_request),
                  mock.patch.object(u3_connection, "allowed_gai_family", lambda: socket.AF_UNSPEC),
                  mock.patch.object(w, "enabled", lambda: self.enabled),
                  mock.patch.object(w, "proxy_url", lambda: self.proxy)):
            p.start()
            self.addCleanup(p.stop)
        w._patch_ytdlp()
        w._patch_requests()

    def params(self, **opts):
        with yt_dlp.YoutubeDL({"quiet": True, **opts}) as ydl:
            return ydl.params

    def test_ytdlp_direct_fallback_uses_ipv4(self):
        self.assertEqual(self.params().get("source_address"), "0.0.0.0")

    def test_ytdlp_user_choice_is_kept(self):
        self.assertEqual(self.params(source_address="::").get("source_address"), "::")

    def test_ytdlp_tunnel_explicit_proxy_and_disabled_unchanged(self):
        self.assertIsNone(self.params(proxy="http://127.0.0.1:2").get("source_address"))
        self.proxy = PROXY
        params = self.params()
        self.assertEqual(params["proxy"], PROXY)
        self.assertIsNone(params.get("source_address"))
        self.enabled, self.proxy = False, None
        self.assertIsNone(self.params().get("source_address"))

    def test_requests_direct_fallback_uses_ipv4_only_for_that_request(self):
        with w.task_scope("t"):
            requests.Session().request("GET", "https://example.com/")
            with self.assertRaises(requests.ConnectionError):
                requests.Session().request("GET", "https://example.com/boom")
            self.assertEqual(u3_connection.allowed_gai_family(), socket.AF_UNSPEC)
            requests.Session().request("GET", "https://api.telegram.org/")
            self.proxy = PROXY
            requests.Session().request("GET", "https://example.com/")
        self.assertEqual([f for f, _ in self.seen],
                         [socket.AF_INET, socket.AF_INET, socket.AF_UNSPEC, socket.AF_UNSPEC])
        self.assertEqual(self.seen[-1][1], {"http": PROXY, "https": PROXY})


if __name__ == "__main__":
    unittest.main()
