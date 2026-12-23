"""Offline: subtitle enumeration shares one response and menu-local negative results."""
import ast
import logging
import os
from pathlib import Path
import sys
import time
import types
import unittest
from unittest.mock import Mock, patch

from HELPERS.ask_latency import trace_menu, stage, memoized, cache_hit, menu_sent

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "COMMANDS" / "subtitles_cmd.py"


class LatencyTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.info = {"subtitles": {"ru": []}, "automatic_captions": {"en": []}}
        self.logger = Mock()
        self.blocked = False
        self.fail_first = False
        self.chosen = "fr"
        test = self

        class FakeYDL:
            def __init__(self, opts): pass
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def extract_info(self, url, download=False):
                test.calls.append(url)
                if test.fail_first and len(test.calls) == 1:
                    raise RuntimeError("temporary extraction failure")
                return test.info

        names = {"_get_subtitle_language_pair", "get_available_subs_languages",
                 "check_subs_availability", "_cache_get", "_cache_set", "lang_match"}
        tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
        nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
        ns = {"yt_dlp": types.SimpleNamespace(YoutubeDL=FakeYDL,
                    utils=types.SimpleNamespace(DownloadError=RuntimeError)),
              "logger": self.logger, "LoggerMsg": Mock(), "Config": Mock(),
              "os": os, "time": time, "validated_cookie_options": lambda opts: opts,
              "subtitles_rate_limited": lambda *a: self.blocked,
              "_subs_check_cache": {}, "_subs_check_cache_ts": {}, "_SUBS_CACHE_TTL": 3600,
              "get_user_subs_language": lambda uid: self.chosen,
              "memoized": memoized, "stage": stage}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SOURCE), "exec"), ns)
        self.ns = ns

    def test_one_extraction_for_both_language_lists(self):
        normal, auto = self.ns["_get_subtitle_language_pair"]("video", 1)
        self.assertEqual(normal, ["ru"])
        self.assertEqual(auto, ["en"])
        self.assertEqual(self.calls, ["video"])
        self.assertEqual(self.ns["get_available_subs_languages"]("video", 1, auto_only=True), ["en"])

    def test_transient_first_failure_preserves_auto_retry(self):
        self.fail_first = True
        normal, auto = self.ns["_get_subtitle_language_pair"]("video", 1)
        self.assertEqual(normal, [])
        self.assertEqual(auto, ["en"])
        self.assertEqual(self.calls, ["video", "video"])

    def test_missing_language_does_not_repeat_network_per_quality(self):
        check = self.ns["check_subs_availability"]
        @trace_menu(self.logger)
        def menu():
            for q in ("360p", "480p", "720p", "1080p", None):
                self.assertIsNone(check("video", 1, q, return_type=True))
            self.assertEqual(self.ns["_get_subtitle_language_pair"]("video", 1), (["ru"], ["en"]))
        menu()
        self.assertEqual(self.calls, ["video"])
        menu()  # new request may refresh an absent result
        self.assertEqual(self.calls, ["video", "video"])

    def test_empty_result_and_rate_limit(self):
        self.info = {"subtitles": {}, "automatic_captions": {}}
        # Not a watch URL: the timedtext fallback returns before an HTTP call.
        with patch.dict(sys.modules, {"requests": types.SimpleNamespace(get=Mock(side_effect=AssertionError("Network forbidden")))}):
            @trace_menu(self.logger)
            def menu():
                for _ in range(4):
                    self.assertEqual(self.ns["_get_subtitle_language_pair"]("video", 1), ([], []))
            menu()
        self.assertEqual(self.calls, ["video", "video"])  # existing TV/default fallback
        self.blocked = True
        self.calls.clear()
        self.assertEqual(self.ns["_get_subtitle_language_pair"]("video", 1), ([], []))
        self.assertEqual(self.calls, [])

    def test_selection_and_user_isolation(self):
        self.chosen = "ru"
        check = self.ns["check_subs_availability"]
        @trace_menu(self.logger)
        def menu():
            self.assertEqual(check("video", 1, "720p", True), "normal")
            self.chosen = "en"
            self.assertEqual(check("video", 2, "720p", True), "auto")
        menu()
        self.assertEqual(self.calls, ["video", "video"])

    def test_anonymous_timing_on_failure_and_context_reset(self):
        @trace_menu(self.logger)
        def menu():
            cache_hit(False)
            with stage("extract_attempt"):
                raise ValueError("private URL/token")
        with self.assertRaises(ValueError):
            menu()
        msg = self.logger.info.call_args.args[0]
        self.assertIn("extract_attempt_count=1", msg)
        self.assertIn("sent=0", msg)
        self.assertNotIn("private", msg)
        self.assertNotIn("token", msg)
        @trace_menu(self.logger)
        def success():
            menu_sent()
        success()
        msg = self.logger.info.call_args.args[0]
        self.assertIn("sent=1", msg)
        self.assertNotIn("extract_attempt", msg)


if __name__ == "__main__":
    unittest.main()
