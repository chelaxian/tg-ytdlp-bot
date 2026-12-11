"""ffmpeg embed_subs_to_video must report WHY ffmpeg failed (DE log audit 2026-12-11).

Evidence (DE, bot.log 2026-12-10 05:51 / 13:23 and 2026-12-11 12:32 UTC): three
``embed_subs_to_video`` runs exited with code 1 within 0.2 s and logged only
``FFmpeg error details: No error details available``. The reader loop consumes
stdout up to EOF line by line, so by the time ``returncode`` is checked the pipe
is empty and the real ffmpeg error (the tail of its output) is lost. The video
was then sent without the requested subtitles and the cause is not
diagnosable from the log.

The production function is executed from source via AST with stubs (the
project's usual pattern), so the real code path is exercised.

Run: python tests/smoke/test_ffmpeg_embed_subs_error_details.py
"""
import ast
import collections
import io
import os
import re
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / 'DOWN_AND_UP' / 'ffmpeg.py'
TEST_ROOT = None  # set per test: directory holding users/<id>/subs.txt


class _NoopTimer(threading.Timer):
    def start(self):  # never fires, never keeps the interpreter alive
        pass


class FakeProc:
    def __init__(self, output_text, returncode):
        self.stdout = io.StringIO(output_text)
        self.returncode = None
        self._rc = returncode

    def wait(self):
        self.returncode = self._rc

    def kill(self):
        pass


class _PathShim:
    """os.path with join() redirected: the function reads users/<id>/subs.txt
    relative to the cwd, map that into the per-test directory."""
    join = staticmethod(os.path.join)
    dirname = staticmethod(os.path.dirname)
    basename = staticmethod(os.path.basename)
    splitext = staticmethod(os.path.splitext)
    exists = staticmethod(os.path.exists)
    getsize = staticmethod(os.path.getsize)
    isfile = staticmethod(os.path.isfile)


def _redirected_join(*parts):
    if len(parts) == 2 and parts[0] == 'users' and TEST_ROOT is not None:
        return os.path.join(TEST_ROOT, 'users', parts[1])
    return os.path.join(*parts)


_PathShim.join = staticmethod(_redirected_join)


def load_embed_subs(proc, config):
    tree = ast.parse(SRC.read_text(encoding='utf-8-sig'))
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
              and n.name == 'embed_subs_to_video')
    messages = Mock()
    env = {
        'TEST_ROOT': TEST_ROOT,
        'collections': collections,
        'os': Mock(path=_PathShim, listdir=os.listdir, getsize=os.path.getsize,
                   exists=os.path.exists, remove=os.remove, rename=os.rename),
        're': re, 'time': time, 'threading': Mock(Timer=_NoopTimer),
        'subprocess': Mock(Popen=lambda *a, **k: proc, run=subprocess.run),
        'logger': Mock(),
        'safe_get_messages': lambda user_id: messages,
        'get_user_mkv_preference': lambda user_id: False,
        'get_video_info_ffprobe': lambda path: (1280, 720, 100.0),
        'ensure_utf8_srt': lambda p: p,
        'force_fix_arabic_encoding': lambda p, lang: p,
        'Config': config,
    }
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(SRC), 'exec'), env)
    return env['embed_subs_to_video'], env['logger']


class _Config:
    MAX_SUB_DURATION = 10 ** 9
    MAX_SUB_SIZE = 10 ** 6
    MAX_SUB_QUALITY = 2160


class EmbedSubsErrorDetails(unittest.TestCase):

    def _run(self, output_text, returncode, lang='ar'):
        global TEST_ROOT
        fn, logger = load_embed_subs(FakeProc(output_text, returncode), _Config)
        with tempfile.TemporaryDirectory() as tmp:
            TEST_ROOT = tmp
            os.makedirs(os.path.join(tmp, 'users', '1'))
            with open(os.path.join(tmp, 'users', '1', 'subs.txt'), 'w', encoding='utf-8') as fh:
                fh.write(lang)
            video = os.path.join(tmp, 'clip.mp4')
            with open(video, 'wb') as fh:
                fh.write(b'x' * 4096)
            srt = os.path.join(tmp, 'clip.ar.srt')
            with open(srt, 'w', encoding='utf-8') as fh:
                fh.write('1\n00:00:00,000 --> 00:00:01,000\nhi\n')
            with __import__('contextlib').redirect_stdout(io.StringIO()):
                result = fn(video, 1)
        errors = [str(c.args[0]) for c in logger.error.call_args_list]
        return result, errors

    def test_tail_of_ffmpeg_output_is_reported_on_failure(self):
        # ffmpeg prints a banner then the real reason on the last line
        output = ('ffmpeg version 6.0 Copyright\n'
                  'Input #0, mp4\n'
                  '[Parsed_subtitles_0 @ 0x1] Unable to open "clip.ar.srt"\n'
                  'Error while filtering: Invalid argument\n')
        result, errors = self._run(output, returncode=1)
        self.assertFalse(result)
        details = [e for e in errors if e.startswith('FFmpeg error details:')]
        self.assertEqual(len(details), 1, errors)
        self.assertIn('Error while filtering: Invalid argument', details[0])
        self.assertNotIn('No error details available', details[0])

    def test_no_output_at_all_still_reports_placeholder(self):
        result, errors = self._run('', returncode=1)
        self.assertFalse(result)
        self.assertIn('FFmpeg error details: No error details available', errors)

    def test_error_classification_uses_real_details(self):
        result, errors = self._run('Permission denied\n', returncode=1)
        self.assertTrue(any('Permission denied' in e for e in errors))


if __name__ == "__main__":
    unittest.main(verbosity=2)
