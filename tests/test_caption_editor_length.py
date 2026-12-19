"""Offline regression tests for replying to a video with a new caption."""
import importlib.util
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, call, patch

ROOT = Path(__file__).resolve().parents[1]
USER = 42
LOG_CHANNEL = -100123


class CaptionRejected(Exception):
    ID = "MEDIA_CAPTION_TOO_LONG"


def stub(name, **attrs):
    module = ModuleType(name)
    vars(module).update(attrs)
    return module


class CaptionEditorLengthTests(unittest.TestCase):
    def setUp(self):
        self.app = Mock()
        self.message = SimpleNamespace(
            chat=SimpleNamespace(id=USER, first_name="Test"),
            text="short",
            reply_to_message=SimpleNamespace(video=SimpleNamespace(file_id="video-id")),
        )
        self.send_to_user = Mock()
        self.send_to_logger = Mock()
        self.logger = Mock()
        self.messages = SimpleNamespace(
            CAPTION_EDITOR_TOO_LONG_MSG="Shorten the caption and reply to the original video.",
            CAPTION_INFO_OF_VIDEO_MSG="{caption}",
            CAPTION_ERROR_IN_CAPTION_EDITOR_MSG="Error: {error}",
            CAPTION_UNEXPECTED_ERROR_IN_CAPTION_EDITOR_MSG="Unexpected error: {error}",
        )
        stubs = {
            "CONFIG.config": stub("CONFIG.config", Config=object),
            "CONFIG.messages": stub(
                "CONFIG.messages", Messages=object, safe_get_messages=lambda _: self.messages,
            ),
            "HELPERS.app_instance": stub("HELPERS.app_instance", get_app=lambda: None),
            "HELPERS.logger": stub(
                "HELPERS.logger",
                send_to_logger=self.send_to_logger,
                send_to_user=self.send_to_user,
                get_log_channel=lambda _kind: LOG_CHANNEL,
                logger=self.logger,
            ),
            "pyrogram": stub("pyrogram", filters=object),
        }
        with patch.dict(sys.modules, stubs):
            spec = importlib.util.spec_from_file_location("caption_under_test", ROOT / "HELPERS/caption.py")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            self.run_editor = module.caption_editor
        self.modules = patch.dict(sys.modules, stubs)
        self.modules.start()
        self.addCleanup(self.modules.stop)

    def test_1024_ascii_accepted_without_changes(self):
        self.message.text = "x" * 1024
        self.run_editor(self.app, self.message)
        self.assertEqual(self.app.send_video.call_args_list, [
            call(USER, "video-id", caption=self.message.text),
            call(LOG_CHANNEL, "video-id", caption=self.message.text),
        ])
        self.send_to_user.assert_not_called()

    def test_1025_ascii_rejected_gets_retry_hint(self):
        self.message.text = "x" * 1025
        self.app.send_video.side_effect = CaptionRejected()
        self.run_editor(self.app, self.message)
        self.app.send_video.assert_called_once_with(USER, "video-id", caption=self.message.text)
        self.send_to_user.assert_called_once_with(self.message, self.messages.CAPTION_EDITOR_TOO_LONG_MSG)
        self.send_to_logger.assert_not_called()

    def test_formatting_and_emoji_go_to_telegram_unchanged(self):
        # The raw markup makes the string longer than the visible caption.
        self.message.text = "<b>" + "x" * 1020 + " 🐈</b>"
        self.run_editor(self.app, self.message)
        self.assertEqual(self.app.send_video.call_args_list[0], call(USER, "video-id", caption=self.message.text))
        self.send_to_user.assert_not_called()

    def test_rpc_error_text_also_triggers_hint(self):
        self.message.text = "🎬" * 1025
        self.app.send_video.side_effect = ValueError("Telegram RPC: [400 MEDIA_CAPTION_TOO_LONG]")
        self.run_editor(self.app, self.message)
        self.send_to_user.assert_called_once_with(self.message, self.messages.CAPTION_EDITOR_TOO_LONG_MSG)

    def test_log_channel_rejection_does_not_alert_or_retry_user(self):
        self.app.send_video.side_effect = [None, CaptionRejected()]
        self.run_editor(self.app, self.message)
        self.assertEqual(self.app.send_video.call_args_list, [
            call(USER, "video-id", caption=self.message.text),
            call(LOG_CHANNEL, "video-id", caption=self.message.text),
        ])
        self.send_to_user.assert_not_called()
        self.logger.exception.assert_called_once()

    def test_other_error_is_not_mislabeled_as_long_caption(self):
        self.app.send_video.side_effect = RuntimeError("not a caption error")
        self.run_editor(self.app, self.message)
        self.app.send_video.assert_called_once()
        self.send_to_user.assert_not_called()
        self.logger.error.assert_called_once()

    def test_non_video_reply_is_ignored(self):
        self.message.reply_to_message = SimpleNamespace(video=None)
        self.run_editor(self.app, self.message)
        self.app.send_video.assert_not_called()
        self.send_to_user.assert_not_called()


if __name__ == "__main__":
    unittest.main()
