"""Offline regression tests for the Other Qualities menu extraction/cache."""
import ast
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

from HELPERS.atomic_io import atomic_write_json

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "DOWN_AND_UP" / "always_ask_menu.py"
TREE = ast.parse(SOURCE.read_text(encoding="utf-8"))
URL = "https://example.com/video"


class OtherQualitiesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.cache = self.directory / f"formats_cache_{hashlib.md5(URL.encode()).hexdigest()[:8]}.json"
        self.info = {
            "title": "Test video",
            "formats": [
                {"format_id": str(i), "ext": "mp4", "resolution": "640x360"}
                for i in range(1, 12)
            ],
        }
        self.extract = Mock(return_value=self.info)
        self.load = Mock(return_value=None)
        msgs = types.SimpleNamespace(
            ALWAYS_ASK_VIDEO_TITLE_MSG="Video",
            ALWAYS_ASK_ALL_AVAILABLE_FORMATS_MSG="All formats",
            PAGE_NUMBER_MSG="Page {page}",
            ALWAYS_ASK_PREV_BUTTON_MSG="Previous",
            ALWAYS_ASK_NEXT_BUTTON_MSG="Next",
            BACK_BUTTON_TEXT="Back",
            CLOSE_BUTTON_TEXT="Close",
            URL_EXTRACTOR_HELP_CLOSE_BUTTON_MSG="Close",
            ALWAYS_ASK_FORMATS_PAGE_FROM_CACHE_MSG="Page",
            ALWAYS_ASK_FROM_CACHE_MSG="Cached",
            ALWAYS_ASK_FORMATS_PAGE_MSG="Page",
        )
        self.cb = Mock()
        self.cb.from_user.id = 42
        self.cb.message.reply_to_message.text = URL
        self.cb.message.reply_to_message.caption = None
        self.cb.message.caption = ""
        self.cb.message.caption_entities = []
        self.cb.message.photo = None
        self.cb.message.chat.type = "private"
        self.app = Mock()
        self.logger = Mock()
        ns = {
            "os": os, "re": re, "hashlib": hashlib, "json": json, "datetime": datetime,
            "logger": self.logger, "LoggerMsg": Mock(),
            "safe_callback_answer": Mock(), "safe_get_messages": lambda _: msgs,
            "create_directory": lambda _: None,
            "get_user_download_dir": lambda _: str(self.directory),
            "load_ask_info": self.load, "get_video_formats": self.extract,
            "enums": types.SimpleNamespace(ChatType=types.SimpleNamespace(PRIVATE="private"),
                                            ParseMode=types.SimpleNamespace(HTML="HTML")),
            "is_playlist_with_range": lambda _: False,
            "should_apply_limits_to_admin": lambda **_: False,
            "get_user_args": lambda _: {},
            "get_active_functions": lambda *_: {"should_disable_cache": False},
            "_user_cached_qualities": lambda *_: set(),
            "extract_button_data": lambda line: [line],
            "create_safe_callback_data": lambda prefix, fid: f"{prefix}|{fid}",
            "_truncate_caption": lambda cap: cap,
        }
        wanted = {"show_other_qualities_menu", "show_formats_from_cache"}
        nodes = [n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name in wanted]
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SOURCE), "exec"), ns)
        self.ns = ns
        # Real menu functions, fake Telegram UI and disk cache (no network or bot daemon).
        self.addCleanup(patch.stopall)
        patch.dict(sys.modules, {
            "pyrogram.types": types.SimpleNamespace(
                InlineKeyboardButton=lambda text, callback_data: (text, callback_data),
                InlineKeyboardMarkup=lambda rows: rows,
            ),
            "HELPERS.filesystem_hlp": types.SimpleNamespace(atomic_write_json=atomic_write_json),
        }).start()

    def show(self, page=0):
        self.cb.edit_message_text.reset_mock()
        self.ns["show_other_qualities_menu"](self.app, self.cb, page)
        self.cb.edit_message_text.assert_called_once()
        self.app.send_message.assert_not_called()
        return self.cb.edit_message_text.call_args.kwargs

    def test_cold_menu_extracts_once_and_stores_title(self):
        result = self.show()
        self.extract.assert_called_once_with(URL, 42, cookies_already_checked=True)
        self.assertIn("<b>Test video</b>", result["text"])
        saved = json.loads(self.cache.read_text(encoding="utf-8"))
        self.assertEqual(saved["title"], "Test video")
        self.assertEqual(len(saved["formats"]), 11)
        self.assertIn(("Next", "askq|other_page_1"), result["reply_markup"][-2])

    def test_warm_navigation_reuses_title_and_formats(self):
        self.show()
        self.extract.reset_mock()
        self.load.reset_mock()
        result = self.show(page=1)
        self.extract.assert_not_called()
        self.load.assert_not_called()
        self.assertIn("<b>Test video</b>", result["text"])
        self.assertIn("Page 2", result["text"])
        self.assertEqual(result["reply_markup"][0][0][1], "askq|other_id|11")

    def test_legacy_cache_without_title_or_info_stays_offline(self):
        atomic_write_json(self.cache, {"url": URL, "formats": ["18 mp4 640x360"]})
        result = self.show()
        self.extract.assert_not_called()
        self.assertIn("<b>Video</b>", result["text"])
        self.assertEqual(result["reply_markup"][0][0][1], "askq|other_id|18")

    def test_legacy_cache_uses_separate_cached_metadata(self):
        atomic_write_json(self.cache, {"url": URL, "formats": ["18 mp4 640x360"]})
        self.load.return_value = {"title": "Existing info"}
        result = self.show()
        self.extract.assert_not_called()
        self.assertIn("<b>Existing info</b>", result["text"])

    def test_corrupt_metadata_does_not_trigger_extraction_on_cache_hit(self):
        atomic_write_json(self.cache, {"url": URL, "formats": ["18 mp4 640x360"]})
        self.load.side_effect = ValueError("broken metadata JSON")
        result = self.show()
        self.extract.assert_not_called()
        self.assertIn("<b>Video</b>", result["text"])

    def test_metadata_hit_still_extracts_formats_once(self):
        self.load.return_value = {"title": "Existing info"}
        self.show()
        self.extract.assert_called_once_with(URL, 42, cookies_already_checked=True)

    def test_initial_failure_preserves_existing_retry(self):
        self.extract.side_effect = [RuntimeError("temporary failure"), self.info]
        self.show()
        self.assertEqual(self.extract.call_count, 2)
        self.assertEqual(json.loads(self.cache.read_text(encoding="utf-8"))["title"], "Test video")

    def test_both_cached_page_callers_forward_title(self):
        calls = [n for n in ast.walk(TREE) if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Name) and n.func.id == "show_formats_from_cache"]
        self.assertEqual(len(calls), 2)
        for call in calls:
            self.assertTrue(any(k.arg == "cached_title" for k in call.keywords))


if __name__ == "__main__":
    unittest.main()
