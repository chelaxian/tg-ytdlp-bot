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
            "timed_upload": lambda send: send(), "get_user_args": Mock(return_value={}),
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

    def test_send_as_file_preference_is_preserved(self):
        self.env["get_user_args"].return_value = {"send_as_file": True}
        message = SimpleNamespace(chat=SimpleNamespace(id=17), id=23)
        self.env["_send_selected_m4a"](self.app, message, self.path(), self.info)
        self.app.send_document.assert_called_once_with(
            chat_id=17, document=self.path(), reply_parameters=self.mock_reply.return_value
        )
        self.app.send_audio.assert_not_called()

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

    def test_download_loop_sends_only_confirmed_audio_and_skips_video_processing(self):
        fn = next(n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name == "down_and_up")
        branch = next(n for n in ast.walk(fn) if isinstance(n, ast.If) and
                      isinstance(n.test, ast.Name) and n.test.id == "selected_m4a")
        message = SimpleNamespace(chat=SimpleNamespace(id=17), id=23)
        env = dict(self.env, app=self.app, message=message, info_dict=self.info, user_id=17,
                   sanitize_error_message=str,
                   selected_m4a=self.path(), successful_uploads=0, _delivery_confirmed=False,
                   _request_failed=False, logger=Mock(), daily_quota=Mock(), send_error_to_user=Mock(),
                   safe_get_messages=Mock(), write_logs=Mock(), url="https://example.invalid/video")
        loop = ast.For(target=ast.Name(id="_test_item", ctx=ast.Store()),
                       iter=ast.Tuple(elts=[ast.Constant(0)], ctx=ast.Load()),
                       body=[branch, ast.parse("video_path_was_reached = True").body[0]], orelse=[])
        code = compile(ast.fix_missing_locations(ast.Module(body=[loop], type_ignores=[])), str(SOURCE), "exec")
        self.app.send_audio.return_value = SimpleNamespace(id=32)
        exec(code, env)
        self.assertTrue(env["_delivery_confirmed"])
        self.assertEqual(env["successful_uploads"], 1)
        self.assertNotIn("video_path_was_reached", env)
        env["daily_quota"].record.assert_called_once_with(message, env["daily_quota"].VIDEO)
        env.update(_delivery_confirmed=False, successful_uploads=0)
        self.app.send_audio.return_value = None
        exec(code, env)
        self.assertTrue(env["_request_failed"])
        self.assertFalse(env["_delivery_confirmed"])
        self.assertEqual(env["successful_uploads"], 0)
        self.assertEqual(env["daily_quota"].record.call_count, 1)
        env["send_error_to_user"].assert_called_once()


if __name__ == "__main__":
    unittest.main()
