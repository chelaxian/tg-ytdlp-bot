"""Run with: python3 -m unittest test_askq_link_blocked_recipient

Regression for the 2026-12-14 08:56:33 UTC [HANDLER-CRASH] askq_callback
text='askq|link': a user who had blocked the bot tapped the LINK button again,
get_direct_link_with_proxy failed (Cloudflare 403) and the error branch tried to
tell the same user about it via app.send_message(AA_ERROR_GETTING_LINK_MSG).
That raised USER_IS_BLOCKED, escaped the handler and was logged as HANDLER-CRASH
with a full traceback (sibling of the 2026-11-27 askq|list case).

The real ``if data == "link"`` block is extracted from the source with ast and
executed with a mocked app/logger, so the test exercises the shipped code.
"""
import ast
import logging
import os
import pathlib
import re
import sys
import types
import unittest
from unittest.mock import MagicMock

SRC = pathlib.Path(__file__).resolve().parent / 'DOWN_AND_UP/always_ask_menu.py'


class _Blocked(Exception):
    """Stand-in for pyrogram.errors.UserIsBlocked (message text is what the code checks)."""


BLOCKED_TEXT = 'Telegram says: [400 USER_IS_BLOCKED] (caused by "messages.SendMessage")'
ORDINARY_TEXT = 'Telegram says: [400 FILE_PARTS_INVALID]'


def _raiser(text):
    def _raise(*_args, **_kwargs):
        raise _Blocked(text)
    return _raise


def _load_link_block():
    tree = ast.parse(SRC.read_text(encoding='utf-8'))
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and ast.unparse(node.test) == "data == 'link'":
            fn = ast.FunctionDef(
                name='_link_branch', args=ast.arguments(posonlyargs=[], args=[], vararg=None, kwonlyargs=[],
                                                       kw_defaults=[], kwarg=None, defaults=[]),
                body=[node], decorator_list=[], returns=None, type_params=[])
            mod = ast.fix_missing_locations(ast.Module(body=[fn], type_ignores=[]))
            return compile(mod, str(SRC), 'exec')
    raise AssertionError('link block not found in always_ask_menu.py')


CODE = _load_link_block()


class _ReplyParameters:
    def __init__(self, **kw):
        self.kw = kw


class _Keyboard:
    def __init__(self, rows):
        self.rows = rows


class _Button:
    def __init__(self, text, **kw):
        self.text = text
        self.kw = kw


def _run(link_success, message_raises):
    app = MagicMock()
    if message_raises:
        app.send_message.side_effect = _raiser(BLOCKED_TEXT)
    original_message = types.SimpleNamespace(id=7, text='https://example.invalid/v', caption=None)
    callback_query = types.SimpleNamespace(message=types.SimpleNamespace(
        reply_to_message=original_message, chat=types.SimpleNamespace(id=4242), id=9))

    class _Msgs:
        AA_ERROR_ORIGINAL_NOT_FOUND_MSG = 'no original'
        ALWAYS_ASK_GETTING_DIRECT_LINK_MSG = 'getting link'
        STREAM_LINKS_TITLE_MSG = 'links'
        STREAM_TITLE_MSG = 'title {title}'
        ALWAYS_ASK_DURATION_MSG = 'duration'
        ALWAYS_ASK_FORMAT_MSG = 'format'
        ALWAYS_ASK_BROWSER_MSG = 'browser'
        ALWAYS_ASK_BROWSER_BUTTON_MSG = 'open'
        AA_ERROR_GETTING_LINK_MSG = 'error {error_msg}'
        DIRECT_LINK_MENU_CREATED_LOG_MSG = 'created {user_id} {url}'
        DIRECT_LINK_EXTRACTION_FAILED_LOG_MSG = 'failed {user_id} {url} {error}'
    result = {'success': True, 'title': 'T', 'duration': 10, 'player_urls': {'direct': 'https://x.invalid/d'}} \
        if link_success else {'success': False, 'error': 'HTTP 403 cloudflare'}
    logged = []
    env = {
        'app': app, 'callback_query': callback_query, 'user_id': 4242, 'data': 'link',
        'safe_get_messages': lambda uid: _Msgs(),
        'safe_callback_answer': lambda *a, **k: None,
        'ReplyParameters': _ReplyParameters,
        'InlineKeyboardMarkup': _Keyboard, 'InlineKeyboardButton': _Button,
        'enums': types.SimpleNamespace(ParseMode=types.SimpleNamespace(HTML='html')),
        'send_to_logger': lambda *a, **k: None,
        'log_error_to_channel': lambda *a, **k: None,
        'LoggerMsg': types.SimpleNamespace(**{k: k for k in dir(_Msgs)},
                                         ALWAYS_ASK_FAILED_TO_DELETE_ALWAYS_ASK_MENU_LOG_MSG='del fail'),
        'safe_delete_messages': lambda *a, **k: None,
        'get_direct_link_with_proxy': lambda url, fmt, uid: result,
        'logger': types.SimpleNamespace(warning=logged.append, error=logged.append,
                                        info=logged.append, exception=logged.append),
    }
    sys.modules['HELPERS.proxy_link_helper'] = types.ModuleType('HELPERS.proxy_link_helper')
    sys.modules['HELPERS.proxy_link_helper'].get_direct_link_with_proxy = env['get_direct_link_with_proxy']
    fake_helpers = types.ModuleType('HELPERS.logger')
    fake_helpers.sanitize_error_message = lambda s: s
    fake_helpers.mark_user_blocked = lambda uid: None
    sys.modules['HELPERS.logger'] = fake_helpers
    raised = None
    try:
        exec(CODE, env)
        env['_link_branch']()
    except Exception as exc:  # the defect: exception escapes the handler
        raised = exc
    finally:
        sys.modules.pop('HELPERS.logger', None)
        sys.modules.pop('HELPERS.proxy_link_helper', None)
    return raised, app, logged


class AskqLinkBlockedRecipientTests(unittest.TestCase):
    _run = staticmethod(_run)

    def test_error_branch_blocked_recipient_does_not_crash_handler(self):
        raised, app, logged = self._run(link_success=False, message_raises=True)
        self.assertIsNone(raised, f'exception escaped handler: {raised!r}')
        self.assertEqual(app.send_message.call_count, 1, 'no second send attempt to a blocked user')
        self.assertTrue(any('blocked the bot' in str(m) for m in logged), logged)

    def test_success_branch_blocked_recipient_does_not_crash_handler(self):
        raised, app, logged = self._run(link_success=True, message_raises=True)
        self.assertIsNone(raised, f'exception escaped handler: {raised!r}')

    def test_ordinary_send_error_still_reports_to_user(self):
        raised, app, logged = self._run(link_success=False, message_raises=False)
        self.assertIsNone(raised)
        app.send_message.assert_called_once()
        self.assertIn('cloudflare', app.send_message.call_args.args[1])


if __name__ == '__main__':
    logging.basicConfig(level=logging.CRITICAL)
    unittest.main()
