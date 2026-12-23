"""Network-free menu and upload thumbnail behavior."""
import ast
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from PIL import Image
from HELPERS.cached_thumbnail import find_cached_thumbnail

ROOT = Path(__file__).resolve().parents[1]
URL = "https://www.youtube.com/watch?v=5dITWr7Bhfo"
VID = "5dITWr7Bhfo"


class CachedThumbnailTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.users = Path(self.temp.name) / "users"
        self.root = self.users / "1"
        self.root.mkdir(parents=True)

    def image(self, name, fmt="JPEG"):
        p = self.root / name
        Image.new("RGB", (64, 48), "blue").save(p, format=fmt)
        return p

    def test_invalid_path_or_url_is_optional(self):
        self.assertIsNone(find_cached_thumbnail(self.root, b"https://youtube.com", VID, user_root=self.root))
        self.assertIsNone(find_cached_thumbnail(object(), URL, VID, user_root=self.root))

    def test_exact_valid_jpeg_reused(self):
        photo = self.image(f"yt_thumb_{VID}.jpg")
        self.assertEqual(Path(find_cached_thumbnail(self.root, URL, VID, user_root=self.root)), photo)

    def test_cache_miss_never_uses_other_video(self):
        self.image("yt_thumb_abcdefghijk.jpg")
        with mock.patch("requests.get", side_effect=AssertionError("No network")):
            self.assertIsNone(find_cached_thumbnail(self.root, URL, VID, user_root=self.root))

    def test_corrupt_or_wrong_type_not_reused(self):
        photo = self.root / f"yt_thumb_{VID}.jpg"
        photo.write_bytes(b"\xff\xd8\xffnot an actual jpeg")
        self.assertIsNone(find_cached_thumbnail(self.root, URL, VID, user_root=self.root))
        self.image(photo.name)
        photo.write_bytes(photo.read_bytes()[:-30])
        self.assertIsNone(find_cached_thumbnail(self.root, URL, VID, user_root=self.root))
        self.image(photo.name, fmt="PNG")
        self.assertIsNone(find_cached_thumbnail(self.root, URL, VID, user_root=self.root))
        photo.write_bytes(b"0" * (1024 * 1024 + 1))
        self.assertIsNone(find_cached_thumbnail(self.root, URL, VID, user_root=self.root))

    def test_invalid_id_and_ambiguous_cover(self):
        self.image("universal_thumb.jpg")
        for invalid in (None, "", "../test", "unknown", "a/b", "abc"):
            self.assertIsNone(find_cached_thumbnail(self.root, URL, invalid, user_root=self.root))

    def test_ambiguous_universal_thumb_not_reused(self):
        self.image(f"universal_thumb_{VID}.jpg")
        self.assertIsNone(find_cached_thumbnail(self.root, URL, VID, user_root=self.root))

    def test_cross_user_directory_rejected(self):
        other = self.users / "2"
        other.mkdir()
        Image.new("RGB", (64, 48), "red").save(other / f"yt_thumb_{VID}.jpg")
        self.assertIsNone(find_cached_thumbnail(other, URL, VID, user_root=self.root))
        link = self.root / "linked"
        try:
            link.symlink_to(other, target_is_directory=True)
        except OSError:
            self.skipTest("symlinks unavailable")
        self.assertIsNone(find_cached_thumbnail(link, URL, VID, user_root=self.root))

    def test_symlink_rejected(self):
        other = self.image("other.jpg")
        link = self.root / f"yt_thumb_{VID}.jpg"
        try:
            link.symlink_to(other)
        except OSError:
            self.skipTest("symlinks unavailable")
        self.assertIsNone(find_cached_thumbnail(self.root, URL, VID, user_root=self.root))

    def test_menu_uses_local_lookup_and_text_keyboard(self):
        source = (ROOT / "DOWN_AND_UP" / "always_ask_menu.py").read_text(encoding="utf8")
        tree = ast.parse(source)
        menu = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "ask_quality_menu")
        calls = [getattr(n.func, "id", "") for n in ast.walk(menu) if isinstance(n, ast.Call)]
        self.assertIn("find_cached_thumbnail", calls)
        self.assertNotIn("download_thumbnail", calls)
        self.assertNotIn("download_universal_thumbnail", calls)
        self.assertNotIn("download_thumbnail_from_info", calls)
        self.assertTrue(any(isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "send_message" and
                            any(k.arg == "reply_markup" and isinstance(k.value, ast.Name) and k.value.id == "keyboard"
                                for k in n.keywords) for n in ast.walk(menu)))

    def test_upload_uses_local_lookup_and_ffmpeg_fallback(self):
        source = (ROOT / "DOWN_AND_UP" / "down_and_up.py").read_text(encoding="utf8")
        block = source[source.index("# An optional service cover must never delay"):source.index("# Get video duration (always needed)")]
        self.assertIn("find_cached_thumbnail", block)
        self.assertNotIn("download_thumbnail(", block)
        self.assertNotIn("download_universal_thumbnail(", block)
        self.assertIn("get_duration_thumb(message, dir_path, user_vid_path", source)


if __name__ == "__main__":
    unittest.main()
