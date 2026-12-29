"""Offline regression for the manual /format M4A path (#579)."""
import ast
import os
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

SOURCE = Path(__file__).resolve().parents[2] / "DOWN_AND_UP" / "down_and_up.py"
TREE = ast.parse(SOURCE.read_text(encoding="utf-8-sig"))


class FakeFloodWait(Exception):
    def __init__(self, value):
        super().__init__(f"FloodWait {value}")
        self.value = value


class ManualM4ARoute(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.audio = self.folder / "vid_first.m4a"
        self.audio.write_bytes(b"offline fixture")
        self.info = dict(id="first", vcodec="none", acodec="mp4a.40.2", title="Track")
        self.app = Mock()
        self.mock_reply = Mock()
        self.env = {
            "os": os, "re": re, "ReplyParameters": self.mock_reply,
            "timed_upload": Mock(side_effect=lambda send, **kwargs: send()),
            "get_user_args": Mock(return_value={}), "FloodWait": FakeFloodWait,
            "time": SimpleNamespace(sleep=Mock()), "logger": Mock(),
        }
        names = {"_selected_m4a_path", "_send_selected_m4a"}
        funcs = [n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name in names]
        self.assertEqual({fn.name for fn in funcs}, names)
        exec(compile(ast.Module(body=funcs, type_ignores=[]), str(SOURCE), "exec"), self.env)

    def path(self, info=None):
        return self.env["_selected_m4a_path"](self.info if info is None else info, str(self.folder))

    def test_selected_m4a_is_sent_to_original_chat(self):
        path = self.path()
        self.assertEqual(path, str(self.audio.resolve()))
        message = SimpleNamespace(chat=SimpleNamespace(id=17), id=23)
        result = self.env["_send_selected_m4a"](self.app, message, path, self.info)
        self.mock_reply.assert_called_once_with(message_id=23)
        self.app.send_audio.assert_called_once_with(
            chat_id=17, audio=path, title="Track", reply_parameters=self.mock_reply.return_value
        )
        self.assertIs(result, self.app.send_audio.return_value)
        self.assertEqual(self.env["timed_upload"].call_args.kwargs,
                         {"file_path": path, "dedup_key": (17, path)})

    def test_send_as_file_preference_is_preserved(self):
        self.env["get_user_args"].return_value = {"send_as_file": True}
        message = SimpleNamespace(chat=SimpleNamespace(id=17), id=23)
        self.env["_send_selected_m4a"](self.app, message, self.path(), self.info)
        self.app.send_document.assert_called_once_with(
            chat_id=17, document=self.path(), reply_parameters=self.mock_reply.return_value
        )
        self.app.send_audio.assert_not_called()
        self.assertEqual(self.env["timed_upload"].call_args.kwargs,
                         {"file_path": self.path(), "dedup_key": (17, self.path())})

    def test_real_ytdlp_selector_offline_m4a_then_video_fallback(self):
        try:
            from yt_dlp import YoutubeDL
        except ImportError:
            self.skipTest("yt-dlp not installed")
        audio = dict(self.info, format_id="140", ext="m4a")
        video = dict(self.info, format_id="18", ext="mp4", vcodec="avc1.64001f")
        with YoutubeDL({"quiet": True}) as ydl:
            select = ydl.build_format_selector("140/ba[acodec*=mp4a]/ba[ext=m4a]/ba/best")
            selected_audio, = select({"formats": [audio, video]})
            selected_video, = select({"formats": [video]})
        self.assertEqual(self.path(selected_audio), str(self.audio.resolve()))
        self.assertIsNone(self.path(selected_video))

    def test_playlist_items_use_their_own_file_and_keep_video_path(self):
        second = self.folder / "vid_second.m4a"
        second.write_bytes(b"another fixture")
        self.assertEqual(self.path(dict(self.info, id="second")), str(second.resolve()))
        self.assertIsNone(self.path(dict(self.info, id="second", vcodec="avc1.64001f")))
        self.assertIsNone(self.path(dict(self.info, id="missing")))

    def test_unknown_or_mixed_streams_and_incomplete_files_are_not_sent(self):
        for metadata in (
            dict(self.info, vcodec=None), dict(self.info, acodec="unknown"),
            dict(self.info, id="../first"), dict(self.info, acodec="none"),
            dict(self.info, requested_formats=[dict(vcodec="h264", acodec="aac")]),
        ):
            self.assertIsNone(self.path(metadata), metadata)
        self.audio.rename(self.audio.with_suffix(".m4a.part"))
        self.assertIsNone(self.path())
        self.audio.touch()
        self.assertIsNone(self.path())

    def run_loop(self, count=1, notice_error=None):
        fn = next(n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name == "down_and_up")
        branch = next(n for n in ast.walk(fn) if isinstance(n, ast.If) and
                      isinstance(n.test, ast.Name) and n.test.id == "selected_m4a")
        message = SimpleNamespace(chat=SimpleNamespace(id=17), id=23)
        env = dict(self.env, app=self.app, message=message, info_dict=self.info, user_id=17,
                   sanitize_error_message=str, proc_msg_id=99, started_items=[],
                   selected_m4a=self.path(), successful_uploads=0, _delivery_confirmed=False,
                   sent_audio_paths=set(), _request_failed=False, logger=Mock(), daily_quota=Mock(), send_error_to_user=Mock(),
                   safe_get_messages=Mock(return_value=SimpleNamespace(
                       ERROR_SENDING_VIDEO_MSG="Error: {error}", RATE_LIMIT_WITH_TIME_MSG="Wait {time}")),
                   safe_edit_message_text=Mock(side_effect=notice_error), _write_flood_wait_file=Mock(),
                   write_logs=Mock(), url="https://example.invalid/video")
        loop = ast.For(target=ast.Name(id="_test_item", ctx=ast.Store()),
                       iter=ast.Tuple(elts=[ast.Constant(i) for i in range(count)], ctx=ast.Load()),
                       body=[ast.parse("started_items.append(_test_item)").body[0], branch,
                             ast.parse("video_path_was_reached = True").body[0]], orelse=[])
        wrapper = ast.parse("def run():\n    global successful_uploads, _delivery_confirmed, _request_failed, video_path_was_reached\n    pass").body[0]
        wrapper.body[-1] = loop
        exec(compile(ast.fix_missing_locations(ast.Module(body=[wrapper], type_ignores=[])),
                     str(SOURCE), "exec"), env)
        env["run"]()
        return env, message

    def test_download_loop_sends_only_confirmed_audio_and_skips_video_processing(self):
        self.app.send_audio.return_value = SimpleNamespace(id=32)
        env, message = self.run_loop()
        self.assertTrue(env["_delivery_confirmed"])
        self.assertEqual(env["successful_uploads"], 1)
        self.assertNotIn("video_path_was_reached", env)
        env["daily_quota"].record.assert_called_once_with(message, env["daily_quota"].VIDEO)
        self.app.send_audio.return_value = None
        failed, _ = self.run_loop()
        self.assertTrue(failed["_request_failed"])
        self.assertFalse(failed["_delivery_confirmed"])
        self.assertEqual(failed["successful_uploads"], 0)
        failed["daily_quota"].record.assert_not_called()
        failed["send_error_to_user"].assert_called_once()

    def test_short_flood_wait_retries_same_item_and_counts_once(self):
        self.app.send_audio.side_effect = [FakeFloodWait(2), SimpleNamespace(id=32)]
        env, message = self.run_loop()
        self.assertEqual(self.app.send_audio.call_count, 2)
        self.env["time"].sleep.assert_called_once_with(3)
        self.assertEqual(env["successful_uploads"], 1)
        env["daily_quota"].record.assert_called_once_with(message, env["daily_quota"].VIDEO)
        env["_write_flood_wait_file"].assert_not_called()
        env["send_error_to_user"].assert_not_called()

    def test_long_flood_wait_persists_and_stops_remaining_playlist(self):
        self.app.send_audio.side_effect = FakeFloodWait(500)
        env, _ = self.run_loop(count=2)
        self.app.send_audio.assert_called_once()
        self.env["time"].sleep.assert_not_called()
        env["_write_flood_wait_file"].assert_called_once_with(17, 500)
        env["safe_edit_message_text"].assert_called_once()
        env["daily_quota"].record.assert_not_called()
        env["send_error_to_user"].assert_not_called()
        self.assertEqual(env["started_items"], [0])
        self.assertTrue(env["_request_failed"])
        self.assertFalse(env["_delivery_confirmed"])
        self.assertNotIn("video_path_was_reached", env)

    def test_exhausted_short_waits_in_document_mode_stop_playlist(self):
        self.env["get_user_args"].return_value = {"send_as_file": True}
        self.app.send_document.side_effect = FakeFloodWait(4)
        env, _ = self.run_loop(count=2)
        self.assertEqual(self.app.send_document.call_count, 3)
        self.assertEqual(self.env["time"].sleep.call_count, 2)
        env["_write_flood_wait_file"].assert_called_once_with(17, 4)
        env["daily_quota"].record.assert_not_called()
        self.assertEqual(env["started_items"], [0])
        self.app.send_audio.assert_not_called()

    def test_failed_wait_notice_still_stops_playlist(self):
        self.app.send_audio.side_effect = FakeFloodWait(121)
        env, _ = self.run_loop(count=2, notice_error=FakeFloodWait(300))
        self.app.send_audio.assert_called_once()
        env["_write_flood_wait_file"].assert_called_once_with(17, 121)
        self.assertEqual(env["started_items"], [0])
        env["daily_quota"].record.assert_not_called()
        env["send_error_to_user"].assert_not_called()

    def test_timeout_is_not_retried_as_flood_wait(self):
        self.app.send_audio.side_effect = TimeoutError("still in background")
        env, _ = self.run_loop()
        self.app.send_audio.assert_called_once()
        self.env["time"].sleep.assert_not_called()
        env["_write_flood_wait_file"].assert_not_called()
        env["daily_quota"].record.assert_not_called()
        env["send_error_to_user"].assert_called_once()


if __name__ == "__main__":
    unittest.main()
