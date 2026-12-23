"""Offline tests for interactive HTTP timeout without changing authorization."""
import ast
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import requests
from HELPERS.ask_latency import trace_menu, stage, interactive_http_policy

SOURCE = Path(__file__).resolve().parents[1] / 'COMMANDS' / 'cookies_cmd.py'

class MenuHTTPTimeoutTests(unittest.TestCase):
    def setUp(self):
        self.session = Mock()
        self.session.headers = {}
        self.response = Mock(status_code=200, content=b'example response')
        self.session.get.return_value = self.response
        self.adapter = Mock()
        self.logger = Mock()
        self.proxies = {'https': 'http://proxy.invalid'}
        self.validate = Mock(return_value=(True, None))
        self.proxy_config = Mock(return_value=(self.proxies, 'test'))
        self.modules = {
            'services.lists_service': types.SimpleNamespace(_validate_url_for_ssrf=self.validate),
            'COMMANDS.proxy_cmd': types.SimpleNamespace(get_requests_proxies=self.proxy_config),
        }
        tree = ast.parse(SOURCE.read_text(encoding='utf-8'))
        node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == '_download_content')
        ns = {'Session': Mock(return_value=self.session), 'HTTPAdapter': self.adapter,
              'requests': requests, 'logger': self.logger,
              'interactive_http_policy': interactive_http_policy, 'stage': stage,
              '_get_trusted_cookie_urls': lambda: [], '_sanitize_error_detail': lambda *args: '<redacted>'}
        exec(compile(ast.Module(body=[node], type_ignores=[]), str(SOURCE), 'exec'), ns)
        self.download = ns['_download_content']
        self.url = 'https://example.invalid/document'
        self.patcher = patch.dict(sys.modules, self.modules)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def menu(self, **kwargs):
        return trace_menu(self.logger)(lambda: self.download(self.url, user_id=1, **kwargs))()

    def test_interactive_success(self):
        self.assertEqual(self.menu(), (True, 200, b'example response', None))
        self.session.get.assert_called_once_with(self.url, timeout=(3, 5), proxies=self.proxies)
        self.assertEqual(self.adapter.call_args.kwargs['max_retries'], 0)
        self.proxy_config.assert_called_once_with(user_id=1, url=self.url, allow_domain_fallback=True)
        self.response.close.assert_called_once()
        self.session.close.assert_called_once()
        self.assertTrue(any('credential_http_count=1' in str(c) for c in self.logger.info.call_args_list))

    def test_ordinary_request_unchanged(self):
        self.assertTrue(self.download(self.url, user_id=1)[0])
        self.session.get.assert_called_once_with(self.url, timeout=30, proxies=self.proxies)
        self.assertEqual(self.adapter.call_args.kwargs['max_retries'], 2)

    def test_short_existing_timeout_not_increased(self):
        self.menu(timeout=2)
        self.assertEqual(self.session.get.call_args.kwargs['timeout'], (2, 2))

    def test_timeout_returns_existing_failure_shape(self):
        self.session.get.side_effect = requests.exceptions.ReadTimeout('simulated')
        result = self.menu()
        self.assertEqual(result[:3], (False, None, None))
        self.assertIn('ReadTimeout', result[3])
        self.session.get.assert_called_once()
        self.session.close.assert_called_once()
        self.assertEqual(interactive_http_policy(30, 2), (30, 2))

    def test_validation_still_blocks_request(self):
        self.validate.return_value = (False, 'blocked')
        self.assertEqual(self.menu()[:3], (False, None, None))
        self.session.get.assert_not_called()
        self.adapter.assert_not_called()

    def test_non_200_unchanged(self):
        self.response.status_code = 503
        self.assertEqual(self.menu(), (False, 503, None, 'http-status-503'))
        self.response.close.assert_called_once()

    def test_trace_restored_after_exception(self):
        @trace_menu(self.logger)
        def fail():
            self.assertEqual(interactive_http_policy(30, 2), ((3, 5), 0))
            raise ValueError('simulated')
        with self.assertRaises(ValueError):
            fail()
        self.assertEqual(interactive_http_policy(30, 2), (30, 2))

if __name__ == '__main__':
    unittest.main()
