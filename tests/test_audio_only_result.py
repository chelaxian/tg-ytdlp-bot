"""An audio-only source chosen with a video quality is sent, not dropped (#579).

Run: python -m unittest tests.test_audio_only_result -v
"""
import ast
import os
import re
import tempfile
import unittest
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "DOWN_AND_UP" / "down_and_up.py"
TREE = ast.parse(SOURCE.read_text(encoding="utf-8-sig"))


class AudioOnlyResult(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        env = {"os": os, "re": re}
        nodes = [n for n in TREE.body
                 if getattr(n, "name", "") == "_audio_only_result_path"
                 or isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "").endswith("_RESULT_EXTS")]
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SOURCE), "exec"), env)
        self.find = env["_audio_only_result_path"]

    def files(self, *names):
        for name in names:
            (self.dir / name).write_bytes(b"x")

    def name(self, item_id="ep1", sent=()):
        path = self.find({"id": item_id}, str(self.dir), sent)
        return path and os.path.basename(path)

    def test_podcast_mp3_without_codec_metadata(self):
        self.files("vid_ep1.mp3", "vid_ep1.jpg", "full_title.txt", "cookie.txt")
        self.assertEqual(self.name(), "vid_ep1.mp3")

    def test_every_audio_container(self):
        for ext in ("mp3", "m4a", "aac", "flac", "opus", "ogg", "wav"):
            with self.subTest(ext=ext):
                self.files(f"vid_{ext}.{ext}")
                self.assertEqual(self.name(ext), f"vid_{ext}.{ext}")

    def test_id_rewritten_by_ytdlp_and_trimmed_name(self):
        self.files("vid_a_b.mp3")
        self.assertEqual(self.name("a/b"), "vid_a_b.mp3")
        (self.dir / "vid_a_b.mp3").rename(self.dir / "vid_a_b_trim_17.mp3")
        self.assertEqual(self.name("a/b"), "vid_a_b_trim_17.mp3")

    def test_id_that_looks_like_a_format_suffix(self):
        self.files("vid_ep.final.mp3")
        self.assertEqual(self.name("ep.final"), "vid_ep.final.mp3")

    def test_video_unfinished_or_unmerged_files_keep_the_video_path(self):
        for other in ("vid_ep1.mp4", "vid_ep1.webm", "vid_ep1.f137.mp4", "vid_ep1.mp4.part"):
            with self.subTest(other=other):
                self.files("vid_ep1.m4a", other)
                self.assertIsNone(self.name())
                (self.dir / other).unlink()
        (self.dir / "vid_ep1.m4a").unlink()
        self.files("vid_ep1.f140.m4a", "vid_ep1.f140-drc.m4a")
        self.assertIsNone(self.name())

    def test_foreign_empty_and_missing_files(self):
        self.files("song.mp3")
        self.assertIsNone(self.name())
        (self.dir / "vid_ep1.mp3").touch()
        self.assertIsNone(self.name())
        self.assertIsNone(self.find({"id": "ep1"}, str(self.dir / "missing")))

    def test_playlist_item_is_never_sent_twice(self):
        self.files("vid_ep1.mp3")
        sent = {self.find({"id": "ep1"}, str(self.dir))}
        self.assertIsNone(self.name("ep2", sent))
        self.files("vid_ep2.mp3")
        self.assertEqual(self.name("ep2", sent), "vid_ep2.mp3")

    def test_ambiguous_files_are_not_guessed(self):
        self.files("vid_a.mp3", "vid_b.mp3")
        self.assertIsNone(self.name("c"))

    def test_download_loop_uses_it_before_the_video_lookup(self):
        fn = next(n for n in TREE.body if getattr(n, "name", "") == "down_and_up")
        calls = [n.lineno for n in ast.walk(fn) if isinstance(n, ast.Call)
                 and getattr(n.func, "id", "") == "_audio_only_result_path"]
        send = next(n.lineno for n in ast.walk(fn) if isinstance(n, ast.If)
                    and getattr(n.test, "id", "") == "selected_m4a")
        self.assertEqual(len(calls), 1)
        self.assertLess(calls[0], send)


if __name__ == "__main__":
    unittest.main()
