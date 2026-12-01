"""Regression: two Always-Ask taps on the same URL must not share one yt-dlp outtmpl.

GROUP 1 defect (DE bot.log 2026-12-01 16:57:34 / 17:47 UTC):
A user taps a quality button twice (or two qualities in a row). Both
askq_callback handlers run, both take the SAME downloads/<url> directory from
ask_quality_menu and both start yt-dlp with an identical ``outtmpl``. The
in-flight registry (issues #385/#451) only skips *cleanup*; it does not stop
the second downloader from writing the same ``vid_<id>.f<fmt>.mp4.part``:
the first instance renames the .part away, the second dies with
``FileNotFoundError: [Errno 2]`` -> "Deterministic error ... not trying further
formats" -> the user sees "Some error occurred during download" although the
sibling task succeeded.

Fix: when acquire_download_dir() reports another in-flight task in the same
directory, the task forks its own uniquely-named sibling directory instead of
sharing it. The production helper (filesystem_hlp.fork_download_dir_if_busy)
is executed from the real source via AST, as in test_a2_downloads.
"""
import ast
import os
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / 'HELPERS' / 'filesystem_hlp.py'

NAMES = {'_download_dir_key', 'acquire_download_dir', 'release_download_dir',
         'is_download_dir_in_use', 'fork_download_dir_if_busy'}


def load_env():
    tree = ast.parse(SRC.read_text(encoding='utf-8-sig'))
    funcs = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in NAMES]
    assert {f.name for f in funcs} == NAMES, NAMES - {f.name for f in funcs}
    env = {'os': os, 'shutil': shutil, 'logger': Mock(),
           '_ACTIVE_DOWNLOAD_DIRS': {}, '_ACTIVE_DOWNLOAD_DIRS_LOCK': threading.Lock()}
    exec(compile(ast.Module(body=funcs, type_ignores=[]), str(SRC), 'exec'), env)
    return env


class DoubleTapFork(unittest.TestCase):
    def setUp(self):
        self.env = load_env()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dl_root = Path(self.tmp.name) / 'users' / '7' / 'downloads'
        self.shared = self.dl_root / 'youtu.be_abc_si_xyz'
        self.shared.mkdir(parents=True)
        for name in ('cookie.txt', 'ask_formats.json'):
            (self.shared / name).write_text('x', encoding='utf-8')

    def test_first_task_keeps_shared_dir(self):
        fork = self.env['fork_download_dir_if_busy']
        self.assertEqual(self.env['acquire_download_dir'](self.shared), 0)
        used = fork(self.shared, 0)
        self.assertEqual(used, self.shared)
        self.assertEqual(self.env['is_download_dir_in_use'](self.shared, include_children=False), True)
        self.assertFalse((self.dl_root / 'youtu.be_abc_si_xyz-1').exists())

    def test_second_task_gets_own_dir_with_inputs_and_own_registration(self):
        env = self.env
        shared = str(self.shared)          # production passes str paths
        others = env['acquire_download_dir'](shared)          # task 1
        self.assertEqual(others, 0)
        others2 = env['acquire_download_dir'](shared)         # task 2 (double tap)
        self.assertEqual(others2, 1)
        used2 = env['fork_download_dir_if_busy'](shared, others2)
        self.assertNotEqual(used2, shared)
        self.assertEqual(type(used2), type(shared))   # str in, str out (production passes str)
        used2 = Path(used2)
        self.assertTrue(used2.is_dir())
        self.assertEqual(used2.parent, self.shared.parent)
        self.assertTrue(used2.name.startswith(self.shared.name + '-'))
        # per-task inputs the downloader reads from its directory are copied along
        for name in ('cookie.txt', 'ask_formats.json'):
            self.assertTrue((used2 / name).exists(), name)
        # task 2 is registered in ITS directory only; task 1 keeps the shared one
        self.assertEqual(env['is_download_dir_in_use'](used2, include_children=False), True)
        self.assertEqual(env['_ACTIVE_DOWNLOAD_DIRS'][env['_download_dir_key'](shared)], 1)
        self.assertEqual(env['_ACTIVE_DOWNLOAD_DIRS'][env['_download_dir_key'](used2)], 1)

    def test_third_task_gets_distinct_dir_and_release_releases_own(self):
        env = self.env
        shared = str(self.shared)
        env['acquire_download_dir'](shared)
        used2 = Path(env['fork_download_dir_if_busy'](shared, env['acquire_download_dir'](shared)))
        used3 = Path(env['fork_download_dir_if_busy'](shared, env['acquire_download_dir'](shared)))
        self.assertNotIn(shared, {used2, used3})
        self.assertNotEqual(used2, used3)
        env['release_download_dir'](used2)
        self.assertFalse(env['is_download_dir_in_use'](used2, include_children=False))
        self.assertTrue(env['is_download_dir_in_use'](used3, include_children=False))
        self.assertTrue(env['is_download_dir_in_use'](shared, include_children=False))

    def test_call_sites_use_fork_after_acquire(self):
        """Both download entry points must route a busy directory through the fork."""
        for rel in ('DOWN_AND_UP/down_and_up.py', 'DOWN_AND_UP/down_and_audio.py'):
            src = (ROOT / rel).read_text(encoding='utf-8-sig')
            self.assertIn('fork_download_dir_if_busy', src, rel)
            acq = src.index('acquire_download_dir(')
            frk = src.index('fork_download_dir_if_busy(')
            pre = src.index('Skipping pre-cleanup', acq)
            self.assertTrue(acq < frk < pre, rel)


if __name__ == '__main__':
    unittest.main(verbosity=2)
