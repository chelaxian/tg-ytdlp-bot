"""Live stream chunk loop must stop once the source keeps failing after at
least one chunk was sent (issue #562 recurrence).

Observed on DE 08.12.2026 19:03-20:02 UTC: a twitter:broadcast live task sent
its chunks, then yt-dlp started answering every attempt with "This broadcast
is no longer available". That wording is not the "Broadcast no longer exists"
handled by 23098ed, and after a sent chunk every error just moved on to the
next chunk without a pause: 3283 attempts (chunk 3283) in one hour, two full
tracebacks each, which flooded the journal and the user's progress message.

Runs the REAL download_live_stream_chunked() with the inert neighbour stubs of
test_live_stream_first_chunk_terminal (no Telegram, network or CONFIG).
"""
import os
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

import yt_dlp

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_live_stream_first_chunk_terminal import _load_module  # noqa: E402

CHUNK_BYTES = 1000
ENDED_ERROR = ("ERROR: [twitter:broadcast] 1abcdefghijkl: "
               "This broadcast is no longer available")
TRANSIENT_ERROR = "ERROR: unable to download webpage: Connection timed out"
RUNAWAY_LIMIT = 40


class _Runaway(BaseException):
    """Not an Exception: the loop's ``except Exception`` cannot swallow it."""


class _ScriptedYDL:
    """First call writes a full-size chunk, every later call raises."""
    calls = 0
    error = None

    def __init__(self, opts):
        self.opts = opts

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def download(self, urls):
        _ScriptedYDL.calls += 1
        if _ScriptedYDL.calls > RUNAWAY_LIMIT:
            raise _Runaway("chunk loop did not stop")
        if _ScriptedYDL.calls == 1:
            path = self.opts['outtmpl'] % {'ext': 'ts'}
            with open(path, 'wb') as f:
                f.write(b'\0' * CHUNK_BYTES)
            return 0
        raise yt_dlp.utils.DownloadError(_ScriptedYDL.error)


class BroadcastEndedLoopTests(unittest.TestCase):
    def setUp(self):
        self.mod = _load_module()
        _ScriptedYDL.calls = 0
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.sent = []
        self.sleeps = []
        patches = [
            mock.patch.object(self.mod.yt_dlp, 'YoutubeDL', _ScriptedYDL),
            # max_chunk_size = min(user split size, telegram limit)
            mock.patch.object(self.mod, 'get_user_split_size', lambda uid: CHUNK_BYTES),
            mock.patch.object(self.mod, 'send_videos', self._send),
            # Synthetic fixture bytes stand in for a previously verified video.
            mock.patch('HELPERS.postprocessing_diagnostics.verified_video_duration', return_value=1.0),
            mock.patch.object(self.mod.time, 'sleep', self.sleeps.append),
            # production limit (CONFIG/limits.py); None is covered separately
            mock.patch.object(self.mod, 'LimitsConfig', types.SimpleNamespace(
                ENABLE_LIVE_STREAM_BLOCKING=False, MAX_LIVE_STREAM_DURATION=36000)),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _send(self, *a, **k):
        self.sent.append(a[1])
        return types.SimpleNamespace(id=len(self.sent))

    def _run(self):
        info = {'title': 't', 'channel': 'c', 'is_live': True}
        return self.mod.download_live_stream_chunked(
            None, None, 'https://example.invalid/i/broadcasts/x', 1,
            self.tmp, info, 0, 'proc')

    def test_broadcast_no_longer_available_ends_stream(self):
        _ScriptedYDL.error = ENDED_ERROR
        result = self._run()
        self.assertTrue(result)
        self.assertEqual(len(self.sent), 1)
        # chunk 1 succeeds, chunk 2 reports the ended broadcast -> stop
        self.assertEqual(_ScriptedYDL.calls, 2)

    def test_unclassified_errors_after_sent_chunk_are_bounded(self):
        _ScriptedYDL.error = TRANSIENT_ERROR
        result = self._run()
        self.assertTrue(result)
        self.assertEqual(len(self.sent), 1)
        failures = _ScriptedYDL.calls - 1
        self.assertGreaterEqual(failures, 2, "a transient error deserves retries")
        self.assertLessEqual(failures, 10, _ScriptedYDL.calls)
        # retries back off instead of a hot loop
        self.assertTrue(self.sleeps)
        self.assertTrue(all(s > 0 for s in self.sleeps), self.sleeps)

    def test_unlimited_duration_does_not_crash_after_sent_chunk(self):
        """max_duration is None for admins without limits: the end-of-loop
        duration check must not raise TypeError after a successful chunk."""
        _ScriptedYDL.error = ENDED_ERROR
        with mock.patch.object(self.mod, 'LimitsConfig', types.SimpleNamespace(
                ENABLE_LIVE_STREAM_BLOCKING=False, MAX_LIVE_STREAM_DURATION=None)):
            result = self._run()
        self.assertTrue(result)
        self.assertEqual(_ScriptedYDL.calls, 2)


if __name__ == '__main__':
    unittest.main()
