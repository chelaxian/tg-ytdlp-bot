"""Regression fixtures for actual TikTok short-side/codec combinations.

The fixture follows TikTok web extractor metadata: 576x1024 H.264 and HD
HEVC. No account cookies, requests, media downloads or bot imports.
"""
import ast
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from HELPERS.tiktok_quality import (
    is_tiktok_quality_url, tiktok_quality_key, tiktok_format_rank,
    select_tiktok_format, tiktok_quality_selector, tiktok_cache_key,
    tiktok_visible_cache_keys, tiktok_metadata_is_fresh,
)

ROOT = Path(__file__).resolve().parents[1]
URL = 'https://www.tiktok.com/@gofetch/video/7223271935147314437'


def fmt(fid, width, height, vcodec, fps=None, tbr=500, acodec='aac'):
    return dict(format_id=fid, width=width, height=height, ext='mp4',
                vcodec=vcodec, acodec=acodec, fps=fps, tbr=tbr,
                protocol='https', url='https://example.invalid/video.mp4')


LOW = fmt('h264_540p_720608-0', 576, 1024, 'h264', 30, 720)
MID = fmt('bytevc1_720p_422413-0', 720, 1280, 'h265', 30, 422)
HD = fmt('bytevc1_1080p_741362-0', 1080, 1920, 'h265', 30, 741)
HD60 = fmt('bytevc1_1080p_60-0', 1080, 1920, 'h265', 60, 690)
AUDIO = fmt('audio', None, None, 'none', None, 128)
UNKNOWN = fmt('download', None, None, 'h264', None)
FORMATS = [AUDIO, UNKNOWN, LOW, MID, HD, HD60]


class TikTokQualityTests(unittest.TestCase):
    def test_domain_boundary(self):
        for url in (URL, 'https://vt.tiktok.com/a', 'https://tiktokv.com/x'):
            self.assertTrue(is_tiktok_quality_url(url))
        for url in ('https://youtube.com/a', 'https://tiktok.com.example.com/a',
                    'https://tiktok.com@example.com/a', None):
            self.assertFalse(is_tiktok_quality_url(url))

    def test_short_edge_and_codec_aliases(self):
        self.assertEqual(tiktok_quality_key(LOW), '576p')
        self.assertEqual(tiktok_quality_key(MID), '720p')
        self.assertEqual(tiktok_quality_key(HD), '1080p')
        self.assertEqual(tiktok_quality_key(fmt('landscape', 1920, 1080, 'avc1')), '1080p')
        self.assertIsNone(tiktok_quality_key(AUDIO))
        self.assertIsNone(tiktok_quality_key(UNKNOWN))

    def test_hd_hevc_not_hidden_by_avc_preference(self):
        self.assertEqual(select_tiktok_format(FORMATS, 'best', 'avc1'), HD60)
        self.assertEqual(select_tiktok_format(FORMATS, '1080p', 'avc1'), HD60)
        self.assertEqual(select_tiktok_format(FORMATS, '720p', 'avc1'), MID)
        self.assertEqual(select_tiktok_format(FORMATS, '576p', 'avc1'), LOW)
        self.assertIsNone(select_tiktok_format(FORMATS, '2160p', 'avc1'))

    def test_equal_resolution_fps_respects_codec_preference(self):
        avc = fmt('avc_hd60', 1080, 1920, 'avc1.640029', 60, 500)
        self.assertEqual(select_tiktok_format([HD60, avc], '1080p', 'avc1'), avc)
        self.assertEqual(select_tiktok_format([HD60, avc], '1080p', 'hevc'), HD60)
        self.assertGreater(tiktok_format_rank(HD60), tiktok_format_rank(HD))

    def test_invalid_id_and_missing_dimensions_not_selected(self):
        bad = fmt('bad/selector', 2160, 3840, 'h265', 60)
        self.assertEqual(select_tiktok_format([bad, UNKNOWN, LOW], 'best'), LOW)

    def test_explicit_resolution_selector_is_bounded(self):
        selector = tiktok_quality_selector('720p')
        self.assertIn('[width=720][height>=720]', selector)
        self.assertIn('[height=720][width>=720]', selector)
        self.assertNotIn('/best', selector)
        self.assertNotIn('/bv+ba', selector)
        pinned = tiktok_quality_selector('1080p', HD60)
        self.assertTrue(pinned.startswith(HD60['format_id'] + '/'))
        self.assertIn('[fps>=60]', pinned)
        self.assertNotIn('/best', pinned)

    def test_real_ytdlp_selector_on_fixture(self):
        try:
            from yt_dlp import YoutubeDL
        except ImportError:
            self.skipTest('yt-dlp optional for offline test run')
        with YoutubeDL({'quiet': True}) as ydl:
            ctx = {'formats': FORMATS, 'has_merged_format': True,
                   'incomplete_formats': False}
            for q, expected in [('best', HD60), ('1080p', HD60),
                                ('720p', MID), ('576p', LOW)]:
                candidate = select_tiktok_format(FORMATS, q)
                selected = list(ydl.build_format_selector(
                    tiktok_quality_selector(q, candidate))(ctx))
                self.assertEqual(selected[0]['format_id'], expected['format_id'], q)
            for q, expected in [('720p', MID), ('576p', LOW)]:
                selected = list(ydl.build_format_selector(
                    tiktok_quality_selector(q))(ctx))
                self.assertEqual(selected[0]['format_id'], expected['format_id'], q)
            self.assertEqual(list(ydl.build_format_selector(
                tiktok_quality_selector('2160p'))(ctx)), [])

    def test_legacy_or_stale_tiktok_metadata_requires_refresh(self):
        self.assertFalse(tiktok_metadata_is_fresh(URL, {}, 10000))
        self.assertFalse(tiktok_metadata_is_fresh(URL, {'tiktok_fetched_at': 9000}, 10000))
        self.assertTrue(tiktok_metadata_is_fresh(URL, {'tiktok_fetched_at': 9999}, 10000))
        self.assertTrue(tiktok_metadata_is_fresh('https://youtube.com/x', {}, 10000))

    def test_cache_version_is_video_semantic_only(self):
        self.assertEqual(tiktok_cache_key(URL, 'best'), 'tkq2_best')
        self.assertEqual(tiktok_cache_key(URL, '1080p@en-US'), 'tkq2_1080p@en-US')
        self.assertEqual(tiktok_cache_key(URL, 'mp3'), 'mp3')
        self.assertEqual(tiktok_cache_key(URL, HD['format_id']), HD['format_id'])
        self.assertEqual(tiktok_cache_key('https://youtube.com/x', 'best'), 'best')
        self.assertEqual(tiktok_visible_cache_keys(URL,
                         {'best', '1080p', 'tkq2_1080p', 'mp3', HD['format_id']}),
                         {'1080p', 'mp3', HD['format_id']})

    def test_cache_reads_new_key_not_stale_best(self):
        tree=ast.parse((ROOT/'DATABASE/cache_db.py').read_text())
        funcs=[n for n in tree.body if isinstance(n, ast.FunctionDef)
               and n.name in ('get_cached_message_ids','_video_paths','get_cached_qualities')]
        node={'best': '1', '1080p':'2', 'tkq2_1080p':'3', 'mp3':'4'}
        ns=dict(_read_node=lambda _:node, _video_url_hashes=lambda _:['hash'],
                _parse_ids=lambda v:[int(v)] if v else [], _node_value=lambda n,k:n.get(k),
                tiktok_cache_key=tiktok_cache_key, tiktok_visible_cache_keys=tiktok_visible_cache_keys,
                Config=SimpleNamespace(VIDEO_CACHE_DB_PATH='cache'),logger=Mock())
        exec(compile(ast.Module(body=funcs,type_ignores=[]),'cache-functions','exec'),ns)
        self.assertIsNone(ns['get_cached_message_ids'](URL,'best'))
        self.assertEqual(ns['get_cached_message_ids'](URL,'1080p'),[3])
        self.assertEqual(ns['get_cached_message_ids'](URL,'mp3'),[4])
        self.assertEqual(ns['_video_paths'](URL,'1080p'),['cache/hash/tkq2_1080p'])
        self.assertEqual(ns['get_cached_qualities'](URL),{'1080p','mp3'})

    def test_integration_points_preserve_non_tiktok_paths(self):
        menu=(ROOT/'DOWN_AND_UP/always_ask_menu.py').read_text()
        download=(ROOT/'DOWN_AND_UP/down_and_up.py').read_text()
        self.assertIn('tiktok_menu = is_tiktok_quality_url(url)',menu)
        self.assertIn("if not tiktok_menu:",menu)
        self.assertIn("tiktok_format_rank(f, sel_codec)",menu)
        self.assertIn("if tiktok_quality_mode and is_tiktok_quality_url(url):",download)
        self.assertIn("ytdl_opts['format'] = tiktok_quality_selector",download)
        self.assertIn("and not (tiktok_quality_mode and tiktok_requested_quality != 'best')",download)
        self.assertIn("and data != \"best\" and not is_tiktok_quality_url(url)",menu)


if __name__ == '__main__':
    unittest.main()
