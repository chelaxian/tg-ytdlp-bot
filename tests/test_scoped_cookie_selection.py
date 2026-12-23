"""Offline: legitimate cookie selection reaches video + metadata yt-dlp.

Exercises the actual option-selection code from the production functions with
AST isolation to avoid importing Telegram/production configuration. Real
Netscape validation and the existing selection wrapper run against temp files.
No network, user accounts, browser session, or external credentials involved.
"""
import ast
import logging
import os
from pathlib import Path
import tempfile
import threading
from contextlib import nullcontext
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from HELPERS.cookie_file import (
    ensure_valid_cookie_file, select_scoped_cookie_options, validated_cookie_options,
)

ROOT = Path(__file__).resolve().parents[1]


def function(path, name):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8-sig"))
    return next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name)


def run_node(nodes, namespace):
    exec(compile(ast.fix_missing_locations(ast.Module(body=nodes, type_ignores=[])),
                 "<isolated-production-path>", "exec"), namespace)


def video_options(common, attempt, no_cookie=False, youtube=True):
    """Execute the actual final option merge and YouTube selection block."""
    node = function("DOWN_AND_UP/down_and_up.py", "try_download")
    for i, inner in enumerate(node.body):
        if (isinstance(inner, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "ytdl_opts" for t in inner.targets)
                and isinstance(inner.value, ast.Dict)):
            selected = node.body[i:i+2]
            break
    else:
        raise AssertionError("production final video option merge not found")
    ns = dict(common_opts=common, attempt_opts=attempt, url="https://www.youtube.com/watch?v=offline",
              is_youtube_url=lambda _: youtube, is_no_cookie_domain=lambda _: no_cookie,
              select_scoped_cookie_options=select_scoped_cookie_options)
    run_node(selected, ns)
    return validated_cookie_options(ns["ytdl_opts"])


def metadata_options(opts, no_cookie=False, youtube=True):
    """Run the production extract_info_operation with a mocked YoutubeDL."""
    seen = []
    def youtube_dl(options):
        seen.append(options.copy())
        class FakeYDL:
            def __enter__(self): return self
            def __exit__(self, *exc): return False
            def extract_info(self, url, download):
                assert download is False
                return {"title": "offline", "formats": []}
        return FakeYDL()
    ns = dict(url="https://www.youtube.com/watch?v=offline", user_id=None,
              logger=logging.getLogger("offline-cookie-test"), stage=lambda _: nullcontext(),
              yt_dlp=SimpleNamespace(YoutubeDL=youtube_dl),
              is_youtube_url=lambda _: youtube, is_no_cookie_domain=lambda _: no_cookie,
              LimitsConfig=SimpleNamespace(ENABLE_LIVE_STREAM_BLOCKING=False),
              select_scoped_cookie_options=select_scoped_cookie_options,
              validated_cookie_options=validated_cookie_options)
    run_node([function("DOWN_AND_UP/yt_dlp_hook.py", "extract_info_operation")], ns)
    assert ns["extract_info_operation"](opts)["title"] == "offline"
    assert len(seen) == 1
    return seen[0]


def call_with_override(path, call):
    """Use existing production scoped-selection wrapper, not a new strategy."""
    ns = dict(ensure_valid_cookie_file=ensure_valid_cookie_file)
    run_node([function("COMMANDS/cookies_cmd.py", "_call_with_cookie_override")], ns)
    return ns["_call_with_cookie_override"](path, call)


class ScopedCookieSelectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.persisted = str(root / "old.txt")
        self.selected = str(root / "selected.txt")
        for p in (self.persisted, self.selected):
            Path(p).write_text("# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tFALSE\t0\tTEST\tMOCK\n",
                               encoding="utf8")
        self.thread = threading.current_thread()
        self.had = hasattr(self.thread, "cookiefile_override")
        self.prev = getattr(self.thread, "cookiefile_override", None)
        if self.had: del self.thread.cookiefile_override
        self.addCleanup(self.restore_thread)
        self.original = {"cookiefile": self.persisted, "proxy": "http://127.0.0.1:1234"}

    def restore_thread(self):
        if self.had:
            self.thread.cookiefile_override = self.prev
        elif hasattr(self.thread, "cookiefile_override"):
            del self.thread.cookiefile_override

    def both(self, no_cookie=False, youtube=True):
        return (video_options(self.original, {"format": "720p"}, no_cookie, youtube),
                metadata_options(self.original, no_cookie, youtube))

    def test_existing_wrapper_selects_validated_file_for_both_paths(self):
        got = call_with_override(self.selected, self.both)
        self.assertEqual([x["cookiefile"] for x in got], [self.selected] * 2)
        self.assertEqual([x["proxy"] for x in got], [self.original["proxy"]] * 2)
        self.assertEqual(got[0]["format"], "720p")
        self.assertEqual(self.original["cookiefile"], self.persisted)
        self.assertFalse(hasattr(self.thread, "cookiefile_override"))
        self.assertEqual([x["cookiefile"] for x in self.both()], [self.persisted] * 2)

    def test_no_cookie_domain_has_priority_over_selected_file(self):
        got = call_with_override(self.selected, lambda: self.both(no_cookie=True))
        self.assertEqual([x["cookiefile"] for x in got], [None, None])
        self.assertEqual([x["proxy"] for x in got], [self.original["proxy"]] * 2)

    def test_explicit_no_cookie_selection_does_not_restore_stale_cookie(self):
        self.thread.cookiefile_override = None
        self.assertEqual([x["cookiefile"] for x in self.both()], [None, None])

    def test_invalid_selected_file_is_validated_not_replaced_by_old_cookie(self):
        invalid = str(Path(self.temp.name) / "invalid.txt")
        Path(invalid).write_text("not a cookie")
        self.thread.cookiefile_override = invalid
        got = video_options(self.original, {})
        self.assertIsNone(got["cookiefile"])
        self.assertTrue(Path(self.persisted).is_file())
        # A missing file at the extraction boundary remains no cookie; no
        # fallback to stale persisted authorization on this attempt.
        self.assertIsNone(metadata_options(self.original)["cookiefile"])

    def test_non_youtube_behavior_unchanged(self):
        got = call_with_override(self.selected, lambda: self.both(youtube=False))
        self.assertEqual([x["cookiefile"] for x in got], [self.persisted] * 2)

    def test_scoped_selection_does_not_mutate_previous_opts_and_restores_on_error(self):
        self.thread.cookiefile_override = self.persisted
        with self.assertRaisesRegex(RuntimeError, "offline"):
            call_with_override(self.selected, lambda: (_ for _ in ()).throw(RuntimeError("offline")))
        self.assertEqual(self.thread.cookiefile_override, self.persisted)
        self.assertEqual(self.original["cookiefile"], self.persisted)


if __name__ == "__main__":
    unittest.main()
