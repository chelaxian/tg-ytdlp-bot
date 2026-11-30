"""Regression: askq quality callback must not crash the handler when the
fresh metadata fetch fails after the user picked a quality (DE CT108,
log audit 2026-11-30).

Evidence: bot.log 2026-11-30 18:56:41 -> 18:57:35 UTC, one user, YouTube
geo-blocked video, quality `720p` tapped twice. First tap went through
ask_quality_menu and the user got the localized GEO_RESTRICTED text; the
second tap reached askq_callback_logic, whose size-determination branch
calls get_video_formats() without a try/except. get_video_formats
re-raises the DownloadError for geo errors it cannot bypass, the exception
escaped to background_handler -> "[HANDLER-CRASH] askq_callback", no
LOG_EXCEPTION entry and no user message at all.

Offline source-structure test (same pattern as test_ask_format_unavailable.py
/ test_video_permanent_error_message.py): the real function body is parsed
with ast, no pyrogram import needed.
"""
import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / 'DOWN_AND_UP' / 'always_ask_menu.py'


def _func(tree, name):
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f'function {name}() not found')


def _is_info_call(node):
    return (isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)
            and getattr(node.value.func, 'id', getattr(node.value.func, 'attr', None)) == 'get_video_formats')


class AskqCallbackMetadataFailureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tree = ast.parse(SRC.read_text(encoding='utf-8-sig'))
        cls.fn = _func(cls.tree, 'askq_callback_logic')

    def _unprotected_info_calls(self):
        """get_video_formats() calls inside askq_callback_logic that are not
        enclosed in a Try node with a handler able to catch DownloadError
        (bare, Exception/BaseException, or yt_dlp DownloadError). A bare
        `except ValueError` does not count: that is exactly the production
        hole (size branch, 2026-11-30)."""
        def catches(h):
            if h.type is None:
                return True
            name = ast.unparse(h.type)
            return name in ('Exception', 'BaseException') or name.endswith('DownloadError')
        protected = set()
        for node in ast.walk(self.fn):
            if isinstance(node, ast.Try) and any(catches(h) for h in node.handlers):
                for inner in ast.walk(node):
                    protected.add(id(inner))
        return [n for n in ast.walk(self.fn) if _is_info_call(n) and id(n) not in protected]

    def test_every_metadata_fetch_is_guarded(self):
        self.assertEqual(
            [], self._unprotected_info_calls(),
            'get_video_formats() re-raises unclassified DownloadErrors; every call in '
            'askq_callback_logic must be inside a try/except that reports to the user',
        )

    def test_size_branch_failure_reports_to_user_and_returns(self):
        """The size-determination branch must classify the error, send the
        localized text and stop (not fall through to down_and_up with a
        half-built format string)."""
        found = False
        for node in ast.walk(self.fn):
            if not isinstance(node, ast.Try):
                continue
            if not any(_is_info_call(n) for n in node.body):
                continue
            if not any(isinstance(n, ast.Return) for n in ast.walk(node)):
                continue
            found = True
            handler_src = '\n'.join(ast.unparse(h) for h in node.handlers)
            self.assertIn('_classify_ask_error(', handler_src)
            self.assertIn('_ask_error_message(', handler_src)
            self.assertIn('safe_send_message(', handler_src)
            self.assertIn('send_to_logger(', handler_src)
            self.assertIn('log_error_to_channel(', handler_src)
        self.assertTrue(found, 'size-determination get_video_formats() call has no reporting try/except')

    def test_geo_category_has_localized_message(self):
        src = SRC.read_text(encoding='utf-8-sig')
        self.assertIn("'GEO_RESTRICTED': 'ALWAYS_ASK_GEO_RESTRICTED_MSG'", src)


if __name__ == '__main__':
    unittest.main()
