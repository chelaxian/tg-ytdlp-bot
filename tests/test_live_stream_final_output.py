"""Regression for a live recording that uploaded a 15 KiB .part instead of its merged MP4."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest import mock

import pytest
import yt_dlp

sys.path.insert(0, str(Path(__file__).parent))
from test_live_stream_first_chunk_terminal import _load_module
from test_live_stream_live_from_start_fallback import LFS_ERROR


class LiveFinalOutputTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.workdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.workdir.cleanup)
        self.mod = _load_module()
        self.send = mock.Mock(return_value=object())
        self.mod.send_videos = self.send
        self.calls = []

    def run_case(self, *, final=True, retry=False, result=0):
        calls = self.calls
        class Download:
            def __init__(self, opts):
                self.opts = opts
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def download(self, urls):
                calls.append(self.opts["live_from_start"])
                if retry and len(calls) == 1:
                    raise yt_dlp.utils.DownloadError(LFS_ERROR)
                if len(calls) > (2 if retry else 1):
                    raise yt_dlp.utils.DownloadError("Broadcast no longer exists")
                out = Path(self.opts["outtmpl"].replace(".%(ext)s", ""))
                out.with_suffix(".f134.mp4.part").write_bytes(b"fragment")
                if final:
                    out.with_suffix(".mp4").write_bytes(b"complete")
                return result

        patch = mock.patch.object(self.mod.yt_dlp, "YoutubeDL", Download)
        patch.start()
        self.addCleanup(patch.stop)
        probe = mock.Mock(return_value=mock.Mock(returncode=0, stdout=json.dumps({
            "streams": [{"codec_type": "video"}, {"codec_type": "audio"}],
            "format": {"duration": "3649.0"},
        })))
        patch = mock.patch("subprocess.run", probe)
        patch.start()
        self.addCleanup(patch.stop)
        return self.mod.download_live_stream_chunked(
            None, None, "https://example.invalid/live", 1, self.workdir.name,
            {"title": "t", "channel": "c", "is_live": True, "acodec": "aac"},
            0, "proc"
        )

    def test_completed_mp4_not_partial(self):
        self.assertTrue(self.run_case())
        self.send.assert_called_once()
        self.assertTrue(self.send.call_args.args[1].endswith("_001.mp4"))

    def test_partial_only_never_sent(self):
        self.assertFalse(self.run_case(final=False))
        self.send.assert_not_called()

    def test_retry_completed_mp4_not_partial(self):
        self.assertTrue(self.run_case(retry=True))
        self.send.assert_called_once()
        self.assertTrue(self.send.call_args.args[1].endswith("_001.mp4"))
        self.assertEqual(self.calls[:2], [True, False])

    def test_retry_partial_only_never_sent(self):
        self.assertFalse(self.run_case(final=False, retry=True))
        self.send.assert_not_called()
        self.assertEqual(self.calls, [True, False])

    def test_nonzero_download_result_never_sent(self):
        self.assertFalse(self.run_case(result=1))
        self.send.assert_not_called()

    def test_retry_nonzero_download_result_never_sent(self):
        self.assertFalse(self.run_case(retry=True, result=1))
        self.send.assert_not_called()
        self.assertEqual(self.calls, [True, False])


def test_resolver_does_not_probe_intermediate_or_unrelated_files(tmp_path, monkeypatch):
    from HELPERS.postprocessing_diagnostics import resolve_live_chunk
    for name in ("chunk.mp4.part", "chunk.f134.mp4", "chunk.mp4.ytdl", "chunk.f140.m4a",
                 "chunk.temp.mp4", "other.mp4", "chunk.jpg"):
        (tmp_path / name).write_bytes(b"partial")
    probe = mock.Mock(return_value=1.0)
    monkeypatch.setattr("HELPERS.postprocessing_diagnostics.verified_video_duration", probe)
    assert resolve_live_chunk(tmp_path / "chunk.ts", tmp_path) is None
    probe.assert_not_called()


def test_resolver_rejects_ambiguous_valid_files(tmp_path, monkeypatch):
    from HELPERS.postprocessing_diagnostics import resolve_live_chunk
    for name in ("chunk.ts", "chunk.mp4"):
        (tmp_path / name).write_bytes(b"complete")
    monkeypatch.setattr("HELPERS.postprocessing_diagnostics.verified_video_duration",
                        mock.Mock(return_value=1.0))
    assert resolve_live_chunk(tmp_path / "chunk.ts", tmp_path) is None


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="FFmpeg unavailable")
def test_real_video_with_stale_partial(tmp_path):
    from HELPERS.postprocessing_diagnostics import resolve_live_chunk
    target = tmp_path / "live_001.mp4"
    (tmp_path / "live_001.f134.mp4.part").write_bytes(b"\x00" * 15360)
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "color=c=blue:s=64x64:r=10",
                    "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
                    "-t", "1", "-c:v", "mpeg4", "-c:a", "aac", str(target)],
                   check=True, capture_output=True, timeout=20)
    resolved = resolve_live_chunk(tmp_path / "live_001.ts", tmp_path, audio_required=True)
    assert resolved and Path(resolved[0]) == target
    assert 0.9 <= resolved[1] <= 1.2


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="FFmpeg unavailable")
def test_corrupt_final_and_missing_audio_rejected(tmp_path):
    from HELPERS.postprocessing_diagnostics import resolve_live_chunk
    target = tmp_path / "chunk.mp4"
    target.write_bytes(b"not a video")
    assert resolve_live_chunk(tmp_path / "chunk.ts", tmp_path) is None
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "color=c=blue:s=64x64:r=10",
                    "-t", "1", "-c:v", "mpeg4", "-an", str(target)],
                   check=True, capture_output=True, timeout=20)
    assert resolve_live_chunk(tmp_path / "chunk.ts", tmp_path, audio_required=True) is None
    assert resolve_live_chunk(tmp_path / "chunk.ts", tmp_path, audio_required=False)
