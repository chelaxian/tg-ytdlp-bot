"""Offline: the Always Ask menu cache is saved for live streams too."""
import ast
import functools
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from HELPERS.atomic_io import atomic_write_json

SOURCE = ROOT / "DOWN_AND_UP" / "always_ask_menu.py"
TREE = ast.parse(SOURCE.read_text(encoding="utf-8"))
NAMES = {"_is_error_info", "_json_safe_formats", "save_ask_info", "load_ask_info", "_ask_cache_path"}
URL = "https://example.com/live"


class AskCacheTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.logger = Mock()
        nodes = [n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name in NAMES]
        self.ns = {"json": json, "os": os, "logger": self.logger,
                   "atomic_write_json": atomic_write_json, "_ASK_INFO_CACHE_FILE": "ask_formats.json",
                   "get_user_download_dir": lambda uid: self.dir,
                   "create_directory": lambda p: os.makedirs(p, exist_ok=True)}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SOURCE), "exec"), self.ns)

    def roundtrip(self, formats):
        info = {"id": "x", "title": "T", "duration": None, "formats": formats}
        self.ns["save_ask_info"](1, URL, info)
        return self.ns["load_ask_info"](1, URL)

    def test_live_formats_with_callable_fragments_are_cached(self):
        live = {"format_id": "299", "height": 1080, "vcodec": "avc1", "tbr": 1.5,
                "fragments": functools.partial(print), "http_headers": {"A": "b"}}
        cached = self.roundtrip([live, {"format_id": "140", "acodec": "mp4a"}])
        self.logger.warning.assert_not_called()
        self.assertEqual([f["format_id"] for f in cached["formats"]], ["299", "140"])
        self.assertEqual(cached["formats"][0]["height"], 1080)
        self.assertNotIn("fragments", cached["formats"][0])
        self.assertIn("fragments", live, "the caller's info must stay untouched")

    def test_plain_formats_are_stored_unchanged(self):
        plain = [{"format_id": "18", "height": 360, "fragments": [{"url": "u"}], "language": None}]
        self.assertEqual(self.roundtrip(plain)["formats"], plain)

    def test_missing_formats(self):
        self.assertEqual(self.roundtrip(None)["formats"], [])

    def test_format_buttons_loop_has_no_else(self):
        """for/else without break ran after every page and logged a false warning."""
        loops = [n for n in ast.walk(TREE) if isinstance(n, ast.For)
                 and isinstance(n.iter, ast.Call) and "page_formats" in ast.unparse(n.iter)]
        self.assertTrue(loops)
        for loop in loops:
            self.assertEqual(loop.orelse, [])


if __name__ == "__main__":
    unittest.main()
