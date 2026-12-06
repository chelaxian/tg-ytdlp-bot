"""Live stream chunk downloader: "--live-from-start is passed, but there are no
formats that can be downloaded from the start" must trigger the one-shot
--no-live-from-start retry, not be reported as "stream ended" with 0 chunks.

Since 23098ed (issue #562) the substring "-start is passed, but" sits in
stream_ended_keywords, which is checked BEFORE the dedicated retry branch, so
that branch became unreachable. Observed on DE 05.12.2026 20:27 UTC: a live
generic HLS stream, the normal extract path retried with
--no-live-from-start, but the chunk downloader stopped at chunk 1 with
"stream ended, 0 chunks" and the request failed.

Runs the REAL download_live_stream_chunked() with the inert neighbour stubs of
test_live_stream_first_chunk_terminal (no Telegram, network or CONFIG).
"""
import os
import sys
import unittest
from unittest import mock

import yt_dlp

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_live_stream_first_chunk_terminal import _load_module  # noqa: E402

LFS_ERROR = ("ERROR: [generic] master: --live-from-start is passed, but there are no "
             "formats that can be downloaded from the start. If you want to download "
             "from the current time, use --no-live-from-start")


class _RecordingYDL:
    """Fake YoutubeDL: records live_from_start per call, raises per policy."""
    calls = []
    policy = None

    def __init__(self, opts):
        self.opts = opts

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def download(self, urls):
        lfs = bool(self.opts.get('live_from_start'))
        _RecordingYDL.calls.append(lfs)
        raise _RecordingYDL.policy(lfs, len(_RecordingYDL.calls))


class LiveFromStartFallbackTests(unittest.TestCase):
    def setUp(self):
        self.mod = _load_module()
        _RecordingYDL.calls = []
        patch = mock.patch.object(self.mod.yt_dlp, 'YoutubeDL', _RecordingYDL)
        patch.start()
        self.addCleanup(patch.stop)

    def _run(self):
        info = {'title': 't', 'channel': 'c', 'is_live': True}
        try:
            return self.mod.download_live_stream_chunked(
                None, None, 'https://example.invalid/master.m3u8', 1,
                os.devnull, info, 0, 'proc')
        except yt_dlp.utils.DownloadError:
            return None

    def test_live_from_start_error_retries_without_live_from_start(self):
        def policy(lfs, n):
            if lfs:
                return yt_dlp.utils.DownloadError(LFS_ERROR)
            return yt_dlp.utils.DownloadError(
                "ERROR: unable to download video data: Read timed out")
        _RecordingYDL.policy = policy
        self._run()
        self.assertGreaterEqual(len(_RecordingYDL.calls), 2, _RecordingYDL.calls)
        self.assertEqual(_RecordingYDL.calls[:2], [True, False])

    def test_repeated_live_from_start_error_stays_bounded(self):
        """Even if every attempt returns the same error the loop must stop
        quickly (issue #562): one retry, then terminal."""
        _RecordingYDL.policy = lambda lfs, n: yt_dlp.utils.DownloadError(LFS_ERROR)
        result = self._run()
        self.assertFalse(result)
        self.assertLessEqual(len(_RecordingYDL.calls), 3, _RecordingYDL.calls)

    def test_other_stream_ended_keywords_still_terminal(self):
        _RecordingYDL.policy = lambda lfs, n: yt_dlp.utils.DownloadError(
            "ERROR: [twitter:broadcast] x: Broadcast no longer exists")
        result = self._run()
        self.assertFalse(result)
        self.assertEqual(len(_RecordingYDL.calls), 1, _RecordingYDL.calls)


if __name__ == '__main__':
    unittest.main()
