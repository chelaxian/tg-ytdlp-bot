"""Cookie test must not pass when yt-dlp returns a placeholder title and no formats.

On UK (25.12.2026 audit) every ``test_youtube_cookies`` call logged
"YouTube cookies test passed ... - 0 formats available" with
``Title: 'youtube video #<id>'``: the configured test video is gone, yt-dlp
returned its generic placeholder entry (title ``youtube video #<video id>``,
no formats, no uploader/duration) and the test treated it as a working cookie
file.  The cookie cascade then retried real downloads with that source.

The function is lifted from COMMANDS/cookies_cmd.py with ast (the module
imports pyrogram), and run against a fake yt_dlp.
Run: python -m unittest tests.test_cookie_test_placeholder_title   (offline)
"""
import ast
import logging
import os
import re
import sys
import tempfile
import unittest
from types import SimpleNamespace

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)

SRC = open(os.path.join(ROOT, "COMMANDS", "cookies_cmd.py"), encoding="utf-8").read()
_tree = ast.parse(SRC)
_fn = next(n for n in _tree.body if isinstance(n, ast.FunctionDef) and n.name == "test_youtube_cookies")
CODE = ast.get_source_segment(SRC, _fn)


class _Template(str):
    """Stand-in for a LoggerMsg template: ``.format(**kw)`` never raises on unknown keys."""

    def format(self, *args, **kwargs):  # type: ignore[override]
        return self


class _Msgs:
    def __getattr__(self, name):
        return _Template(name)


class _FakeYDL:
    """Context manager returning the next scripted ``info`` dict."""
    result = None

    def __init__(self, opts):
        self.opts = opts

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def extract_info(self, url, download=False):
        return _FakeYDL.result


class _DownloadError(Exception):
    pass


def _make_ytdlp():
    return SimpleNamespace(YoutubeDL=_FakeYDL, utils=SimpleNamespace(DownloadError=_DownloadError))


def _load():
    ns = {
        "yt_dlp": _make_ytdlp(),
        "Config": SimpleNamespace(YOUTUBE_COOKIE_TEST_URL="https://www.youtube.com/watch?v=TESTVIDEO1"),
        "LimitsConfig": SimpleNamespace(),
        "LoggerMsg": _Msgs(),
        "logger": logging.getLogger("cookie-test"),
        "ensure_valid_cookie_file": lambda p: True,
        "add_proxy_to_ytdl_opts": lambda opts, url, user_id=None: dict(opts),
        "add_pot_to_ytdl_opts": lambda opts, url: dict(opts),
    }
    # Lift the helper(s) that test_youtube_cookies relies on from the same source, so the
    # real guard code is exercised (origin/main has none -> placeholder titles pass).
    import re as _re
    ns["re"] = _re
    for node in _tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "_is_placeholder_video_title":
            exec(compile(ast.get_source_segment(SRC, node), "cookies_cmd.py:" + node.name, "exec"), ns)
        elif isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "_PLACEHOLDER_HEAD_WORDS" for t in node.targets
        ):
            exec(compile(ast.get_source_segment(SRC, node), "cookies_cmd.py:_PLACEHOLDER_HEAD_WORDS", "exec"), ns)
    exec(compile(CODE, "cookies_cmd.py:test_youtube_cookies", "exec"), ns)
    return ns["test_youtube_cookies"]


def _info(title, formats=(), **extra):
    d = {"id": "TESTVIDEO1", "title": title, "formats": list(formats), "thumbnails": [], "extractor": "youtube"}
    d.update(extra)
    return d


FORMATS = [{"format_id": "137"}, {"format_id": "248"}, {"format_id": "140"}]


class CookieTestPlaceholderTitleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "cookie.txt")
        open(self.path, "wb").close()
        self.test = _load()

    def tearDown(self):
        self.tmp.cleanup()

    def test_placeholder_title_without_formats_fails(self):
        _FakeYDL.result = _info("youtube video #TESTVIDEO1")
        self.assertFalse(self.test(self.path, user_id=1))

    def test_placeholder_title_in_other_language_fails(self):
        # yt-dlp localises the placeholder ("vídeo de YouTube #id", "YouTube-Video #id", ...)
        _FakeYDL.result = _info("vídeo de YouTube #TESTVIDEO1")
        self.assertFalse(self.test(self.path, user_id=1))

    def test_real_title_without_formats_still_passes(self):
        # Legitimate "formats missing" case (nsig failure) must keep the old behaviour
        _FakeYDL.result = _info("Rick Astley - Never Gonna Give You Up", duration=212, uploader="Rick Astley")
        self.assertTrue(self.test(self.path, user_id=1))

    def test_real_title_with_formats_passes(self):
        _FakeYDL.result = _info("Rick Astley - Never Gonna Give You Up", FORMATS, duration=212, uploader="Rick Astley")
        self.assertTrue(self.test(self.path, user_id=1))

    def test_title_that_merely_mentions_id_is_not_treated_as_placeholder(self):
        # A real title that happens to contain the id string must not trip the guard
        _FakeYDL.result = _info("Talking about TESTVIDEO1 and why it matters", FORMATS, duration=300, uploader="chan")
        self.assertTrue(self.test(self.path, user_id=1))


class SourceWiringTests(unittest.TestCase):
    def test_guard_is_inside_test_youtube_cookies(self):
        self.assertIn("_is_placeholder_video_title", CODE)
        self.assertRegex(CODE, r"if\s+not formats:\s*")


if __name__ == "__main__":
    unittest.main()
