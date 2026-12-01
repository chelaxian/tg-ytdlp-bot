"""Regression (#579): a pinned audio-only format chosen for a PLAYLIST must go to
down_and_audio, not to the video path.

Evidence (DE 2026-12-01 06:10-06:12 UTC, bot.log + LOG_EXCEPTION x9):
```
[HANDLER-START] askq_callback text='askq|other_id|140'
down_and_up called: url=… quality_key=140, format_override=140, video_count=9, video_start_with=2
Download completed successfully
Found video files in …: []
ERROR No video or .part files found … Expected: ('.mp4', '.m4v'). All files: [… 'vid_<id>.m4a']
ERROR Attempt with format 140 failed: No videos found in playlist at index 8
```
For a single video the same tap takes down_and_up_with_format, which detects
'audio_only' and routes to down_and_audio (that case works, 06:08 UTC). The
playlist branch always called down_and_up, whose video_extensions never
contain .m4a, so every entry was downloaded and then thrown away.

The production helper `_pinned_playlist_format_is_audio` is executed from
source via AST with stubs; the playlist branch is checked statically.
"""
import ast
import unittest
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / 'DOWN_AND_UP' / 'always_ask_menu.py'


def real_analyze_format_type():
    tree = ast.parse(SRC.read_text(encoding='utf-8-sig'))
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'analyze_format_type')
    env = {}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(SRC), 'exec'), env)
    return env['analyze_format_type']


def load_helper(cached_info, load_raises=False):
    tree = ast.parse(SRC.read_text(encoding='utf-8-sig'))
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
              and n.name == '_pinned_playlist_format_is_audio')

    def load_ask_info(user_id, url):
        if load_raises:
            raise RuntimeError('boom')
        return cached_info

    env = {'logger': Mock(), 'load_ask_info': load_ask_info,
           'analyze_format_type': real_analyze_format_type()}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(SRC), 'exec'), env)
    return env['_pinned_playlist_format_is_audio']


def info_with(fid, vcodec, acodec):
    return {'formats': [{'format_id': fid, 'vcodec': vcodec, 'acodec': acodec}]}


class PinnedAudioPlaylistRoute(unittest.TestCase):
    def test_audio_only_pinned_format_is_detected(self):
        f = load_helper(info_with('140', 'none', 'mp4a.40.2'))
        self.assertTrue(f(7, 'https://youtu.be/xyz?list=L', '140'))
        self.assertTrue(f(7, 'u', 140))            # int format id matches str entry

    def test_video_and_full_formats_are_not_audio(self):
        f = load_helper({'formats': [{'format_id': '137', 'vcodec': 'avc1.64', 'acodec': 'none'},
                                     {'format_id': '18', 'vcodec': 'mp4v.20', 'acodec': 'mp4a.40'}]})
        self.assertFalse(f(7, 'u', '137'))
        self.assertFalse(f(7, 'u', '18'))
        self.assertFalse(f(7, 'u', '999'))         # unknown id -> keep old behaviour

    def test_missing_or_bad_cache_keeps_previous_behaviour(self):
        for cached in (None, {}, {'formats': None}, {'formats': ['junk', None]}, {'title': 'x'}):
            self.assertFalse(load_helper(cached)(7, 'u', '140'), cached)
        self.assertFalse(load_helper(None, load_raises=True)(7, 'u', '140'))
        self.assertFalse(load_helper(info_with('140', 'none', 'mp4a'))(7, 'u', None))

    def test_playlist_branch_routes_audio_to_down_and_audio_before_down_and_up(self):
        tree = ast.parse(SRC.read_text(encoding='utf-8-sig'))
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'askq_callback')
        branch = None
        for node in ast.walk(fn):
            if isinstance(node, ast.If) and isinstance(node.test, ast.Call) \
                    and getattr(node.test.func, 'attr', None) == 'startswith' \
                    and getattr(node.test.func.value, 'id', None) == 'data' \
                    and node.test.args and getattr(node.test.args[0], 'value', None) == 'other_id_':
                branch = node
                break
        self.assertIsNotNone(branch)
        # the routing must sit inside the playlist sub-branch, ahead of down_and_up
        pl = [n for n in ast.walk(branch) if isinstance(n, ast.If)
              and isinstance(n.test, ast.Call) and getattr(n.test.func, 'id', None) == 'is_playlist_with_range']
        self.assertEqual(len(pl), 1)
        src = ast.unparse(pl[0])
        self.assertIn('_pinned_playlist_format_is_audio(user_id, url, format_id)', src)
        self.assertIn('down_and_audio(', src)
        for kw in ('playlist_name=playlist_name', 'video_count=video_count',
                   'video_start_with=video_start_with', 'format_override=format_id'):
            self.assertIn(kw, src)
        self.assertLess(src.index('_pinned_playlist_format_is_audio'), src.index('down_and_up('))
        self.assertIn('return', src.split('down_and_audio(')[1].split('down_and_up(')[0])


if __name__ == '__main__':
    unittest.main(verbosity=2)
