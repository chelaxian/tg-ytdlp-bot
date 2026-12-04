"""Live stream: a deterministic yt-dlp failure on the FIRST chunk must not be
swallowed into the generic "[live_stream] ... produced no result" message.

Before the fix the live downloader logged the real cause ("[youtube] <id>:
This video is not available"), returned False and the caller started a 7-way
cookie rotation and finally sent the user a raw generic error. Observed on DE
04.12.2026 17:04-17:07 UTC: 9 yt-dlp runs, 20 LOG_EXCEPTION messages.

The test executes the REAL download_live_stream_chunked() with stubbed
neighbours (no Telegram, network or CONFIG), so it fails before the fix.
"""
import os
import sys
import types
import unittest
from unittest import mock

import yt_dlp


def _mod(name, attrs):
    m = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(m, k, v)
    return m


def _load_module():
    """Import DOWN_AND_UP.live_stream_downloader with all side-effectful
    neighbours replaced by inert stubs; yt_dlp stays real (fake YoutubeDL).
    Stubs stay installed for the whole test process: the function under test
    imports its neighbours lazily at call time."""
    import importlib

    import HELPERS.ytdlp_errors  # noqa: F401  (real module, no side effects)

    stubs = {
        'HELPERS.cookie_file': {'validated_cookie_options': lambda o: o},
        'CONFIG.limits': {'LimitsConfig': types.SimpleNamespace(
            ENABLE_LIVE_STREAM_BLOCKING=False, MAX_LIVE_STREAM_DURATION=None)},
        'CONFIG.messages': {'safe_get_messages': lambda uid: mock.MagicMock()},
        'HELPERS.logger': {'logger': mock.MagicMock(), 'get_log_channel': lambda *a, **k: None},
        'HELPERS.safe_messeger': {
            'safe_forward_messages': lambda *a, **k: None,
            'safe_send_message': lambda *a, **k: None,
            'safe_edit_message_text': lambda *a, **k: None,
            'read_flood_wait_remaining': lambda uid: (0, ''),
            '_write_flood_wait_file': lambda *a, **k: None,
        },
        'DOWN_AND_UP.sender': {'send_videos': lambda *a, **k: None},
        'DOWN_AND_UP.ffmpeg': {
            'get_duration_thumb': lambda *a, **k: (None, 0),
            'get_video_info_ffprobe': lambda *a, **k: (0, 0, 0),
            'split_video_2': lambda *a, **k: (0, []),
        },
        'DOWN_AND_UP.down_and_up': {'_save_video_cache_with_logging': lambda *a, **k: None},
        'COMMANDS.split_sizer': {'get_user_split_size': lambda uid: 2 * 1024 ** 3},
        'HELPERS.download_status': {
            'register_download_cancel_event': lambda uid: types.SimpleNamespace(is_set=lambda: False),
            'unregister_download_cancel_event': lambda *a, **k: None,
        },
        'pyrogram': _mod('pyrogram', {}),
        'pyrogram.errors': {'FloodWait': type('FloodWait', (Exception,), {})},
        'pyrogram.enums': {'enums': types.SimpleNamespace(ParseMode=types.SimpleNamespace(HTML='html'))},
        'HELPERS.app_instance': {'get_app': lambda: None},
        'HELPERS.filesystem_hlp': {'sanitize_filename_strict': lambda s: 'title'},
        'HELPERS.proxy_helper': {'add_proxy_to_ytdl_opts': lambda opts, url, uid: opts},
        'HELPERS.pot_helper': {'add_pot_to_ytdl_opts': lambda opts, url: opts},
        'HELPERS.limitter': {'humanbytes': lambda n: '0B',
                             'should_apply_limits_to_admin': lambda **k: True},
        'COMMANDS.args_cmd': {'get_user_ytdlp_args': lambda *a, **k: {},
                              'log_ytdlp_options': lambda *a, **k: None,
                              'merge_user_ytdlp_args': lambda *a, **k: ({}, None)},
        'COMMANDS.format_cmd': {'get_user_mkv_preference': lambda uid: False},
    }
    for k, v in stubs.items():
        stub_mod = v if isinstance(v, types.ModuleType) else _mod(k, v)
        sys.modules[k] = stub_mod
        # ``from pkg.sub import name`` first looks the submodule up as an
        # attribute of the already-imported parent package: bind it there too.
        if '.' in k:
            parent_name, attr = k.rsplit('.', 1)
            parent = sys.modules.get(parent_name)
            if parent is None:
                try:
                    parent = importlib.import_module(parent_name)
                except Exception:
                    parent = _mod(parent_name, {'__path__': []})
                    sys.modules[parent_name] = parent
            setattr(parent, attr, stub_mod)
    sys.modules.pop('DOWN_AND_UP.live_stream_downloader', None)
    import DOWN_AND_UP.live_stream_downloader as mod
    return mod


class _FakeYDL:
    """Stands in for yt_dlp.YoutubeDL; download() raises the configured error."""
    error = None

    def __init__(self, opts):
        self.opts = opts

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def download(self, urls):
        raise _FakeYDL.error


class LiveStreamFirstChunkTerminalTests(unittest.TestCase):
    REAL_ERROR = ("ERROR: [youtube] GZ9LW8ETyiM: This video is not available")

    def setUp(self):
        self.mod = _load_module()
        self._ydl_patch = mock.patch.object(self.mod.yt_dlp, 'YoutubeDL', _FakeYDL)
        self._ydl_patch.start()
        self.addCleanup(self._ydl_patch.stop)

    def _run(self, exc):
        _FakeYDL.error = exc
        info = {'title': 't', 'channel': 'c', 'is_live': True}
        return self.mod.download_live_stream_chunked(
            None, None, 'https://www.youtube.com/watch?v=GZ9LW8ETyiM', 1,
            os.devnull, info, 0, 'proc')

    def test_permanent_first_chunk_error_is_raised_not_swallowed(self):
        """The original yt-dlp error must reach the caller so the shared
        classifier can stop cookie retries and show a localized message."""
        _log = self.mod.logger
        try:
            self._run(yt_dlp.utils.DownloadError(self.REAL_ERROR))
        except yt_dlp.utils.DownloadError as cm:
            self.assertIn("This video is not available", str(cm))
        else:
            self.fail("DownloadError not raised; logger calls: " + repr(
                [c.args[0] for c in _log.error.call_args_list][-6:]))

    def test_transient_first_chunk_error_keeps_generic_result(self):
        """A transport error on the first chunk is NOT deterministic: keep the
        existing behaviour (return False -> caller's generic retry path)."""
        result = self._run(yt_dlp.utils.DownloadError(
            "ERROR: unable to download video data: Read timed out"))
        self.assertFalse(result)

    def test_non_ytdlp_exception_keeps_generic_result(self):
        result = self._run(RuntimeError("boom"))
        self.assertFalse(result)


class RetryabilityIndicatorTests(unittest.TestCase):
    def test_this_video_is_not_available_is_permanent(self):
        from HELPERS.ytdlp_errors import classify_retryability, should_abort_retries, PERMANENT
        text = "ERROR: [youtube] GZ9LW8ETyiM: This video is not available"
        self.assertEqual(classify_retryability(text), PERMANENT)
        self.assertTrue(should_abort_retries(text))

    def test_geo_blocked_video_unavailable_still_not_permanent(self):
        """Regression guard: ambiguous 'Video unavailable' with a geo-block
        hint must stay non-terminal so the configured geo-proxy still runs."""
        from HELPERS.ytdlp_errors import classify_retryability
        text = ("ERROR: [youtube] X: Video unavailable. The uploader has not made "
                "this video available in your country")
        self.assertIsNone(classify_retryability(text))


if __name__ == '__main__':
    unittest.main()
