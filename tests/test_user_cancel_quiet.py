"""Regression: /clean during a download must not be reported as an error.

Evidence (log audit 2026-12-03, DE CT108, window 2026-12-02 19:50 -> 2026-12-03
20:00 UTC): one user pressed /clean while an askq|144p download was running.
The progress hook raised "Download cancelled by user (/clean)", yt-dlp
re-raised it out of extract_info(), the generic ``except Exception`` branch
in ``try_download`` logged it at ERROR ("Attempt with format ... failed:
Download cancelled by user", 6 lines for one item) and the main loop sent
DOWNLOAD_ERROR_GENERIC ("Sorry... Some error occurred. Error: Download
cancelled by user (/clean)") to the user and to LOG_EXCEPTION (id 100540).
HELPERS.ytdlp_errors.is_user_cancelled() existed but was used nowhere.

Expected after the fix: the cancel exception short-circuits to ``return
None`` before any proxy/gallery-dl fallback, marks the error as already
handled so the ``info_dict is None`` branch does not message the user, and
the item is skipped with an INFO "[CANCEL]" line instead of an ERROR.

Offline tests only: the real HELPERS/ytdlp_errors.py is imported (it has no
pyrogram/telegram side effects); down_and_up.py / down_and_audio.py are
checked structurally via ast because importing them needs a live bot.
"""
import ast
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_ytdlp_errors():
    spec = importlib.util.spec_from_file_location(
        'ytdlp_errors_under_test', ROOT / 'HELPERS' / 'ytdlp_errors.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _src(rel):
    return (ROOT / rel).read_bytes().decode('utf-8')


class IsUserCancelledTests(unittest.TestCase):
    def test_recognises_progress_hook_cancel_message(self):
        y = _load_ytdlp_errors()
        for text in (
            "Download cancelled by user (/clean)",
            "ERROR: Download cancelled by user (/clean)",
            "Download canceled by user (/clean)",
        ):
            self.assertTrue(y.is_user_cancelled(text), text)

    def test_ignores_real_failures(self):
        y = _load_ytdlp_errors()
        for text in (
            "ERROR: [youtube] abc: Sign in to confirm you’re not a bot.",
            "Download timeout exceeded (3 hours)",
            "ERROR: Unable to download webpage: HTTP Error 403: Forbidden",
            "",
        ):
            self.assertFalse(y.is_user_cancelled(text), text)


def _find_function(tree, name):
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return node
    raise AssertionError(f'function {name} not found')


def _cancel_guard_in_handler(handler, cond_text_name, returns_before):
    """True if the handler body contains `if is_user_cancelled(<cond_text_name>)`
    with a nested `return None`, placed BEFORE the first statement whose dump
    contains `returns_before` (the statement that must NOT run for a
    cancelled item, e.g. the ERROR log)."""
    body = handler.body
    guard_idx = None
    before_idx = None
    for i, stmt in enumerate(body):
        dump = ast.dump(stmt)
        if (isinstance(stmt, ast.If)
                and isinstance(stmt.test, ast.Call) and isinstance(stmt.test.func, ast.Name)
                and stmt.test.func.id == 'is_user_cancelled'
                and stmt.test.args and isinstance(stmt.test.args[0], ast.Name)
                and stmt.test.args[0].id == cond_text_name):
            guard_idx = i
        if before_idx is None and returns_before in dump:
            before_idx = i
    if guard_idx is None:
        return False
    has_return = any(isinstance(s, ast.Return) and (s.value is None or (isinstance(s.value, ast.Constant) and s.value.value is None))
                     for s in ast.walk(body[guard_idx]))
    if not has_return:
        return False
    return before_idx is not None and guard_idx < before_idx


class VideoPathCancelGuardTests(unittest.TestCase):
    def setUp(self):
        self.src = _src('DOWN_AND_UP/down_and_up.py')
        self.tree = ast.parse(self.src)
        self.try_download = _find_function(self.tree, 'try_download')

    def test_imports_is_user_cancelled(self):
        self.assertIn('is_user_cancelled', self.src.split('from HELPERS.ytdlp_errors import', 1)[1].split('\n', 1)[0])

    def test_try_download_generic_except_quiet_on_cancel(self):
        """The `except Exception as e:` that logs 'Attempt with format' must
        return None before the ERROR log / proxy and gallery-dl fallbacks."""
        handlers = []
        for node in ast.walk(self.try_download):
            if isinstance(node, ast.ExceptHandler) and node.type is not None:
                dump = ast.dump(node)
                if "Attempt with format" in dump and "id='error_message'" in dump:
                    handlers.append(node)
        self.assertEqual(len(handlers), 1, 'exactly one generic except sets error_message and logs Attempt')
        h = handlers[0]
        self.assertTrue(
            _cancel_guard_in_handler(h, 'error_message', "Attempt with format"),
            'is_user_cancelled(error_message) guard with `return None` must precede the ERROR log')
        # must also mark the error as handled so the caller does not message the user
        guard = next(s for s in h.body if isinstance(s, ast.If)
                     and isinstance(s.test, ast.Call) and getattr(s.test.func, 'id', '') == 'is_user_cancelled')
        names_assigned = {t.id for s in ast.walk(guard) for t in getattr(s, 'targets', []) if isinstance(t, ast.Name)}
        self.assertIn('error_message_sent', names_assigned)
        self.assertIn('error_message', names_assigned)

    def test_info_dict_none_branch_skips_cancelled_item(self):
        """The `if info_dict is None:` branch in down_and_up must `continue`
        for a cancelled item before the ERROR 'Download failed [stage=' log."""
        fn = _find_function(self.tree, 'down_and_up')
        found = False
        for node in ast.walk(fn):
            if not isinstance(node, ast.If):
                continue
            t = node.test
            if not (isinstance(t, ast.Compare) and isinstance(t.left, ast.Name) and t.left.id == 'info_dict'):
                continue
            dump = ast.dump(node)
            if 'Download failed [stage=' not in dump:
                continue
            found = True
            # first conditional inside the branch body that checks is_user_cancelled
            guard = None
            for s in node.body:
                if isinstance(s, ast.If) and 'is_user_cancelled' in ast.dump(s.test):
                    guard = s
                    break
            self.assertIsNotNone(guard, 'cancelled item must be detected in the info_dict is None branch')
            has_continue = any(isinstance(x, ast.Continue) for x in ast.walk(guard))
            self.assertTrue(has_continue, 'cancelled item must `continue` the loop, not fall through to the error branch')
            rest = ''.join(ast.dump(s) for s in node.body[node.body.index(guard) + 1:])
            self.assertIn('Download failed [stage=', rest, 'ERROR log must remain for real failures')
        self.assertTrue(found)

    def test_no_error_log_before_guard(self):
        """Sanity: the ERROR 'Attempt with format' logger call is still present
        for real failures (the fix must not remove it)."""
        self.assertIn('Attempt with format', self.src)


class AudioPathCancelGuardTests(unittest.TestCase):
    def setUp(self):
        self.src = _src('DOWN_AND_UP/down_and_audio.py')
        self.tree = ast.parse(self.src)
        self.fn = _find_function(self.tree, 'try_download_audio')

    def test_imports_is_user_cancelled(self):
        self.assertIn('is_user_cancelled', self.src.split('from HELPERS.ytdlp_errors import', 1)[1].split('\n', 1)[0])

    def test_download_error_handler_quiet_on_cancel(self):
        handlers = [n for n in ast.walk(self.fn) if isinstance(n, ast.ExceptHandler)
                    and n.type is not None and 'DownloadError' in ast.dump(n.type)
                    and "DownloadError:" in ast.dump(n)]
        self.assertEqual(len(handlers), 1)
        self.assertTrue(_cancel_guard_in_handler(handlers[0], 'error_text', "DownloadError:"))

    def test_generic_exception_handler_quiet_on_cancel(self):
        handlers = [n for n in ast.walk(self.fn) if isinstance(n, ast.ExceptHandler)
                    and isinstance(n.type, ast.Name) and n.type.id == 'Exception'
                    and 'Audio download attempt failed' in ast.dump(n)]
        self.assertEqual(len(handlers), 1)
        self.assertTrue(_cancel_guard_in_handler(handlers[0], 'error_text', 'Audio download attempt failed'))

    def test_error_flag_reset_per_item(self):
        """`down_and_audio._error_message_sent` is reset per item / per call so
        the quiet exit cannot silence a later real error."""
        self.assertIn('down_and_audio._error_message_sent = False', self.src)


if __name__ == '__main__':
    unittest.main()
