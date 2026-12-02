"""Regression: YouTube age-gate audio retry must not recurse without bound.

Incident 2026-12-02 (DE): one /audio request on an age-restricted video produced
939 nested "age restriction detected -> web_creator retry" cycles in 12 minutes
and ended with "maximum recursion depth exceeded". try_download_audio calls
itself from inside its own DownloadError handler; only a one-shot guard bounds it.

Offline AST-isolated test: the real `if is_age_restriction_error(...)` block is
compiled and executed with a recursive stand-in for try_download_audio.
"""
import ast
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]


def _age_retry_block():
    tree = ast.parse((ROOT / 'DOWN_AND_UP' / 'down_and_audio.py').read_text(encoding='utf-8-sig'))
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and 'is_age_restriction_error(' in ast.unparse(node.test):
            return node
    raise AssertionError('age-restriction retry block not found')


class AudioAgeRetryRecursionTests(unittest.TestCase):
    def setUp(self):
        node = _age_retry_block()
        fn = ast.FunctionDef(
            name='handle', args=ast.arguments(posonlyargs=[], args=[], kwonlyargs=[], kw_defaults=[], defaults=[]),
            body=[ast.Global(names=['did_age_retry']), node, ast.Return(value=ast.Constant(value=None))],
            decorator_list=[])
        self.code = compile(ast.fix_missing_locations(ast.Module(body=[fn], type_ignores=[])), '<audio-age-retry>', 'exec')

    def _env(self, retry):
        return {
            'did_age_retry': False,
            'is_age_restriction_error': lambda text: 'sign in to confirm your age' in text.lower(),
            'error_text': 'ERROR: [youtube] x: Sign in to confirm your age. This video may be inappropriate for some users.',
            'logger': Mock(), 'user_id': 1, 'url': 'https://youtu.be/x', 'current_index': 1,
            'try_download_audio': retry,
        }

    def test_persistent_age_gate_retry_is_one_shot(self):
        # Stand-in for the nested try_download_audio: it fails the same way and
        # re-enters the handler, exactly like production did on 2026-12-02.
        calls = []
        holder = {}

        def retry(url, index):
            calls.append(url)
            if len(calls) > 50:          # safety net so the test cannot hang pre-fix
                return None
            return holder['handle']()

        env = self._env(retry)
        exec(self.code, env)
        holder['handle'] = env['handle']
        self.assertIsNone(env['handle']())
        self.assertEqual(len(calls), 1, 'age retry must be attempted exactly once per item')
        self.assertTrue(env['did_age_retry'])

    def test_guard_is_declared_initialised_and_reset_per_item(self):
        src = (ROOT / 'DOWN_AND_UP' / 'down_and_audio.py').read_text(encoding='utf-8-sig')
        self.assertEqual(src.count('did_age_retry = False'), 2, 'init + per-playlist-item reset')
        # the nested function must be able to flip the enclosing-scope flag
        nonlocal_lines = [l for l in src.splitlines() if l.strip().startswith('nonlocal ')]
        self.assertTrue(any('did_age_retry' in l for l in nonlocal_lines), 'did_age_retry missing from nonlocal')
        # the guard is what bounds the recursion
        self.assertIn('is_age_restriction_error(error_text) and not did_age_retry', src)

if __name__ == '__main__':
    unittest.main()
