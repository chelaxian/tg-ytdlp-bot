"""Exercise the real formatted-download entry point with fake LINK/Telegram APIs."""
import ast
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "DOWN_AND_UP" / "always_ask_menu.py"


class LinkModeFormattedDownloadTests(unittest.TestCase):
    def setUp(self):
        tree = ast.parse(SOURCE.read_text(encoding="utf-8-sig"))
        fn = next(node for node in tree.body
                  if isinstance(node, ast.FunctionDef)
                  and node.name == "down_and_up_with_format")
        self.app = Mock()
        self.message = types.SimpleNamespace(chat=types.SimpleNamespace(id=1),
                                             id=2, text="https://example.invalid/v", caption=None)
        self.messages = types.SimpleNamespace(
            ALWAYS_ASK_DIRECT_LINK_OBTAINED_MSG="Link",
            ALWAYS_ASK_TITLE_MSG="Title",
            ALWAYS_ASK_DURATION_SEC_MSG="Duration",
            ALWAYS_ASK_FORMAT_CODE_MSG="Format",
            ALWAYS_ASK_VIDEO_STREAM_MSG="Video",
            ALWAYS_ASK_AUDIO_STREAM_MSG="Audio",
            ALWAYS_ASK_FAILED_TO_GET_STREAM_LINKS_MSG="No streams",
            DIRECT_LINK_EXTRACTED_DOWN_UP_LOG_MSG="{user_id} {url}",
            DIRECT_LINK_FAILED_DOWN_UP_LOG_MSG="{user_id} {url} {error}",
        )
        self.link = Mock(return_value={"success": True, "video_url": "https://example.invalid/media"})
        self.ns = {
            "safe_get_messages": lambda _: self.messages,
            "extract_url_range_tags": lambda _: (None, 1, 1, None, None, None, None),
            "range_count": lambda *_: 1,
            "is_tiktok_url": lambda _: False,
            "get_link_mode": Mock(return_value=True),
            "logger": Mock(),
            "ReplyParameters": lambda **kw: kw,
            "enums": types.SimpleNamespace(ParseMode=types.SimpleNamespace(HTML="HTML")),
            "send_to_logger": Mock(),
            "log_error_to_channel": Mock(),
            "delete_processing_message": Mock(),
            "load_trim_sections": Mock(return_value=None),
            "load_ask_info": Mock(return_value={"formats": []}),
            "get_video_formats": Mock(),
            "down_and_audio": Mock(),
            "down_and_up": Mock(),
            "delete_subs_langs_cache": Mock(),
            # Do not touch the filesystem, even on the normal download path.
            "get_user_download_dir": Mock(side_effect=RuntimeError("offline test")),
        }
        exec(compile(ast.Module(body=[fn], type_ignores=[]), str(SOURCE), "exec"), self.ns)

    def run_entry(self, fmt="140/bestaudio"):
        link_module = types.ModuleType("COMMANDS.link_cmd")
        link_module.get_direct_link = self.link
        with patch.dict(sys.modules, {"COMMANDS.link_cmd": link_module}):
            self.ns["down_and_up_with_format"](
                self.app, self.message, self.message.text, fmt, "", quality_key="140"
            )

    def assert_no_download(self):
        self.ns["down_and_audio"].assert_not_called()
        self.ns["down_and_up"].assert_not_called()
        self.ns["load_ask_info"].assert_not_called()
        self.ns["get_video_formats"].assert_not_called()

    def test_successful_link_stops(self):
        self.run_entry()
        self.app.send_message.assert_called_once()
        self.assert_no_download()

    def test_explicit_link_error_stops(self):
        self.link.return_value = {"success": False, "error": "unavailable"}
        self.run_entry()
        self.app.send_message.assert_called_once()
        self.assert_no_download()

    def test_failed_success_response_does_not_start_audio(self):
        self.app.send_message.side_effect = RuntimeError("USER_IS_BLOCKED")
        self.run_entry()
        self.assert_no_download()

    def test_failed_error_response_does_not_start_video(self):
        self.link.return_value = {"success": False, "error": "unavailable"}
        self.app.send_message.side_effect = RuntimeError("USER_IS_BLOCKED")
        self.run_entry("18/best")
        self.assert_no_download()

    def test_link_extraction_exception_does_not_start_download(self):
        self.link.side_effect = RuntimeError("link extraction failed")
        self.run_entry()
        self.assert_no_download()

    def test_post_send_logging_failure_does_not_start_download(self):
        self.ns["send_to_logger"].side_effect = RuntimeError("log failed")
        self.run_entry("18/best")
        self.app.send_message.assert_called_once()
        self.assert_no_download()

    def test_link_disabled_keeps_normal_audio(self):
        self.ns["get_link_mode"].return_value = False
        self.run_entry()
        self.link.assert_not_called()
        self.ns["down_and_audio"].assert_called_once()
        self.ns["down_and_up"].assert_not_called()

    def test_link_disabled_keeps_normal_video(self):
        self.ns["get_link_mode"].return_value = False
        self.run_entry("18/best")
        self.link.assert_not_called()
        self.ns["down_and_audio"].assert_not_called()
        self.ns["down_and_up"].assert_called_once()


if __name__ == "__main__":
    unittest.main()
