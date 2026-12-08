"""Live stream: a repeat of the --live-from-start error after the dedicated
--no-live-from-start retry must END the download, not loop forever.

Observed on DE 08.12.2026 19:03-20:05 UTC (x.com/i/broadcasts/…): the retry
branch re-armed itself on every iteration (no ``did_live_from_start_retry``
guard) and the ended-broadcast error (``This broadcast is no longer
available``) was only present in the chained exception, so the outer message
``--live-from-start is passed, but there are no formats …`` was matched again:
~1 yt-dlp run per second for 4+ hours (3300 chunks, 2 ERROR + 2 tracebacks
each) while the handler slot stayed busy.

The test executes the REAL download_live_stream_chunked() with stubbed
neighbours (no Telegram, network or CONFIG); it fails before the fix.
"""
import os
import sys
import types
import unittest
from unittest import mock

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

import yt_dlp

import importlib.util  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "_ls_first_chunk", os.path.join(_REPO, "tests", "test_live_stream_first_chunk_terminal.py"))
_m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_m)
_load_module, _FakeYDL = _m._load_module, _m._FakeYDL

LFS_MSG = ("ERROR: [twitter:broadcast] 1yNGaGVpZXI: --live-from-start is passed, "
           "but there are no formats that can be downloaded from the start. "
           "If you want to download from the current time, use --no-live-from-start")


class _SeqYDL(_FakeYDL):
    """download() raises the configured errors in order; afterwards repeats the last one."""
    errors = []

    def __init__(self, opts):
        super().__init__(opts)
        self.live_from_start = opts.get('live_from_start')

    def download(self, urls):
        err = self.errors.pop(0) if len(self.errors) > 1 else self.errors[0]
        raise err


class LiveStreamEndedBroadcastLoopTests(unittest.TestCase):
    def setUp(self):
        self.mod = _load_module()
        _SeqYDL.errors = []
        self._ydl_patch = mock.patch.object(self.mod.yt_dlp, 'YoutubeDL', _SeqYDL)
        self._ydl_patch.start()
        self.addCleanup(self._ydl_patch.stop)
        self._send = mock.patch('DOWN_AND_UP.sender.send_videos', return_value=object())
        self._send.start()
        self.addCleanup(self._send.stop)

    def _run(self):
        info = {'title': 't', 'channel': 'c', 'is_live': True}
        return self.mod.download_live_stream_chunked(
            None, None, 'https://x.com/i/broadcasts/1yNGaGVpZXI', 1,
            os.devnull, info, 0, 'proc')

    def test_repeated_live_from_start_error_after_retry_ends_download(self):
        """Same outer error twice (the retry in between failed with the ended
        broadcast): the download must stop after ONE retry, not loop."""
        _SeqYDL.errors = [yt_dlp.utils.DownloadError(LFS_MSG)] * 6
        with mock.patch.object(_SeqYDL, 'download', side_effect=[yt_dlp.utils.DownloadError(LFS_MSG)] * 6) as dl:
            self._run()
        # chunk 1: attempt + 1 --no-live-from-start retry (2 calls); chunk 2:
        # first attempt sees the repeat with the retry already spent -> ends the
        # stream. A 4th call would mean the loop is still running.
        self.assertEqual(dl.call_count, 3, "yt-dlp kept being re-invoked after the retry was already spent")
        self.assertTrue(any('retry already spent' in str(c) for c in self.mod.logger.info.call_args_list),
                        "no 'retry already spent' log: the repeat was not treated as an ended stream")
        # No traceback spam for the terminating chunk: it is an expected end, not an error
        self.assertFalse(any('Error downloading chunk' in str(c) for c in self.mod.logger.error.call_args_list))

    def test_first_live_from_start_error_still_triggers_single_retry(self):
        """Regression guard: the first occurrence must still run the dedicated retry."""
        _SeqYDL.errors = [yt_dlp.utils.DownloadError(LFS_MSG),
                          yt_dlp.utils.DownloadError("ERROR: Read timed out")]
        # chunk 1: attempt + retry (fails with a transport error -> continue);
        # chunk 2: plain transport error -> continue; StopIteration ends the test.
        with mock.patch.object(_SeqYDL, 'download', side_effect=[
                yt_dlp.utils.DownloadError(LFS_MSG),
                yt_dlp.utils.DownloadError("ERROR: Read timed out")]) as dl:
            self._run()
        self.assertEqual(dl.call_count, 3)
        self.assertFalse(any('retry already spent' in str(c) for c in self.mod.logger.info.call_args_list))


if __name__ == '__main__':
    unittest.main()
