"""Cookie file rewritten non-atomically by yt-dlp must not be quarantined mid-write.

yt-dlp saves the cookie jar on close() via open(path, "w"): the file is empty or
half-written for a moment. ensure_valid_cookie_file() used to move it to
cookie.txt.invalid at that moment, and yt-dlp then finished writing into the
moved inode, so the user lost working cookies (log audit 2026-12-07).
"""
import os
import tempfile
import time
import unittest
from pathlib import Path

from HELPERS import cookie_file as cf

GOOD = b"# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tSID\tabc\n"


class CookieQuarantineConcurrentWriteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "cookie.txt")

    def tearDown(self):
        self.tmp.cleanup()

    def _age(self, seconds):
        t = time.time() - seconds
        os.utime(self.path, (t, t))

    def test_fresh_empty_file_is_skipped_not_quarantined(self):
        open(self.path, "wb").close()  # truncated by an in-progress rewrite
        self.assertIsNone(cf.ensure_valid_cookie_file(self.path))
        self.assertTrue(os.path.exists(self.path))
        self.assertFalse(os.path.exists(self.path + ".invalid"))

    def test_fresh_half_written_file_is_skipped_not_quarantined(self):
        Path(self.path).write_bytes(GOOD[:40])
        self.assertIsNone(cf.ensure_valid_cookie_file(self.path))
        self.assertFalse(os.path.exists(self.path + ".invalid"))

    def test_writer_completes_after_skip_and_file_is_used(self):
        open(self.path, "wb").close()
        self.assertIsNone(cf.ensure_valid_cookie_file(self.path))
        Path(self.path).write_bytes(GOOD)  # yt-dlp finished the rewrite
        self.assertEqual(cf.ensure_valid_cookie_file(self.path), self.path)

    def test_stale_broken_file_is_still_quarantined(self):
        Path(self.path).write_bytes(b"<html>login</html>")
        self._age(cf.COOKIE_WRITE_GRACE_SECONDS + 5)
        self.assertIsNone(cf.ensure_valid_cookie_file(self.path))
        self.assertFalse(os.path.exists(self.path))
        self.assertTrue(os.path.exists(self.path + ".invalid"))

    def test_validated_options_drop_fresh_broken_cookiefile(self):
        open(self.path, "wb").close()
        opts = cf.validated_cookie_options({"cookiefile": self.path})
        self.assertIsNone(opts["cookiefile"])
        self.assertTrue(os.path.exists(self.path))


class SubtitleErrorLogTests(unittest.TestCase):
    def test_subtitle_error_logs_interpolate_exception(self):
        src = (Path(__file__).resolve().parents[1] / "COMMANDS/subtitles_cmd.py").read_text(encoding="utf-8-sig")
        for key in ("SUBS_DOWNLOAD_ERROR_GETTING_SUBTITLES_LOG_MSG", "SUBS_UNEXPECTED_ERROR_GETTING_SUBTITLES_LOG_MSG"):
            self.assertNotIn(f'f"{{LoggerMsg.{key}}}"', src)
            self.assertIn(f"LoggerMsg.{key}.format(e=e)", src)


if __name__ == "__main__":
    unittest.main()
