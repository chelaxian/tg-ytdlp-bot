"""A download that the user cancelled, that hit the time limit, or whose files
vanished must not be started again by the "user proxy is disabled" path (offline).

try_with_proxy_fallback() ran the operation inside the try block that guards the
proxy setting lookup, so every download error was logged as "Error checking
proxy" and the whole download ran a second time. One repeat is kept for errors
where a fresh extraction helps (YouTube 403 on the media URL).

Run: python tests/test_no_repeat_after_terminal_error.py
"""
import ast
import importlib
import os
import re
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

URL = "https://x.example/v"


def _module(name, **attrs):
    mod = types.ModuleType(name)
    mod.__dict__.update(attrs)
    return mod


class NoRepeatAfterTerminalError(unittest.TestCase):
    def _run(self, errors, is_proxy_enabled=lambda user_id: False):
        """Run the fallback; the operation raises errors in turn, then succeeds."""
        errors, calls = list(errors), []

        def operation(opts):
            calls.append(opts)
            if errors:
                raise errors.pop(0)
            return True

        # COMMANDS.proxy_cmd registers handlers on a running bot when imported.
        fakes = {
            "COMMANDS.proxy_cmd": _module("COMMANDS.proxy_cmd", is_proxy_enabled=is_proxy_enabled,
                                          get_proxy_config=lambda *a, **k: None),
            "HELPERS.safe_messeger": _module("HELPERS.safe_messeger", safe_send_message=lambda *a, **k: None),
        }
        with mock.patch.dict(sys.modules, fakes):
            sys.modules.pop("HELPERS.proxy_helper", None)
            proxy_helper = importlib.import_module("HELPERS.proxy_helper")
            with mock.patch.object(proxy_helper, "is_no_proxy_domain", lambda url: False), \
                    mock.patch.object(proxy_helper, "needs_auto_proxy", lambda url: False):
                try:
                    result = proxy_helper.try_with_proxy_fallback({}, URL, 7, operation)
                except Exception as e:
                    result = e
        return result, len(calls)

    def test_terminal_errors_run_once(self):
        for error in (Exception("Download cancelled by user (/clean)"),
                      Exception("Download timeout exceeded (2 hours)"),
                      Exception("Download aborted: file size exceeded the 8 GB limit"),
                      FileNotFoundError(2, "No such file or directory", "vid.temp.mp4")):
            result, calls = self._run([error])
            self.assertIs(result, error)
            self.assertEqual(calls, 1, error)

    def test_bot_limits_stop_format_and_cookie_attempts(self):
        # The texts come from the progress hooks, so a reworded message fails here.
        from HELPERS.ytdlp_errors import should_abort_retries
        root = os.path.join(os.path.dirname(__file__), "..", "DOWN_AND_UP")
        texts = []
        for name in ("down_and_up.py", "down_and_audio.py"):
            with open(os.path.join(root, name), encoding="utf-8") as f:
                texts += re.findall(r'raise Exception\(f"(Download (?:timeout|aborted)[^"]*)"\)', f.read())
        self.assertEqual(len(texts), 3, texts)
        for text in texts:
            self.assertTrue(should_abort_retries(text), text)
            self.assertTrue(should_abort_retries("ERROR: " + text), text)

    def test_limit_inside_a_fallback_ends_the_cascade(self):
        # try_download() called by a cookie rotation must not answer None ("try the next source").
        path = os.path.join(os.path.dirname(__file__), "..", "DOWN_AND_UP", "down_and_up.py")
        with open(path, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        guard = next(n for n in ast.walk(tree) if isinstance(n, ast.If)
                     and ast.unparse(n.test) == "is_download_limit(error_message)")
        self.assertEqual(ast.unparse(guard.body[-1]), "return 'TERMINAL_ERROR'")
        terminal = next(n for n in tree.body if isinstance(n, ast.Assign)
                        and ast.unparse(n.targets[0]) == "_TERMINAL_ATTEMPT_RESULTS")
        self.assertIn("TERMINAL_ERROR", ast.literal_eval(terminal.value))

    def test_connection_timeouts_stay_retryable(self):
        from HELPERS.ytdlp_errors import is_download_limit, should_abort_retries
        for text in ("Read timed out", "ERROR: The read operation timed out", "HTTP Error 403: Forbidden"):
            self.assertFalse(is_download_limit(text), text)
            self.assertFalse(should_abort_retries(text), text)

    def test_media_403_is_repeated_once(self):
        error = Exception("ERROR: unable to download video data: HTTP Error 403: Forbidden")
        self.assertEqual(self._run([error]), (True, 2))
        result, calls = self._run([error, error, error])
        self.assertIs(result, error)
        self.assertEqual(calls, 2)

    def test_success_runs_once(self):
        self.assertEqual(self._run([]), (True, 1))

    def test_broken_proxy_setting_still_downloads_directly(self):
        def broken(user_id):
            raise ValueError("bad proxy.txt")
        self.assertEqual(self._run([], broken), (True, 1))

    def test_time_limit_message_uses_the_config_value(self):
        # Messages has no DOWNLOAD_TIMEOUT: "[DOWNLOAD_TIMEOUT]" // 3600 raised
        # TypeError, so the user never got the time limit message.
        path = os.path.join(os.path.dirname(__file__), "..", "DOWN_AND_UP", "down_and_up.py")
        with open(path, encoding="utf-8") as f:
            line = next(l for l in f if "Download timeout exceeded (" in l)
        config = types.SimpleNamespace(DOWNLOAD_TIMEOUT=7200)
        messages = types.SimpleNamespace(DOWNLOAD_TIMEOUT="[DOWNLOAD_TIMEOUT]")
        with self.assertRaisesRegex(Exception, r"Download timeout exceeded \(2 hours\)"):
            exec(line.strip(), {"Config": config, "safe_get_messages": lambda u: messages, "user_id": 7})


if __name__ == "__main__":
    unittest.main(verbosity=2)
