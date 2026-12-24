"""Postprocessing recovery must never upload a failed merger's split stream."""
import ast
import json
import logging
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from yt_dlp.utils import PostProcessingError

from HELPERS.postprocessing_diagnostics import (
    DiagnosticYoutubeDL, PostprocessingFailure, final_media_path,
)


def _probe(monkeypatch, streams, duration="1.2"):
    result = SimpleNamespace(returncode=0, stdout=json.dumps({
        "streams": streams, "format": {"duration": duration},
    }))
    mock = Mock(return_value=result)
    monkeypatch.setattr("HELPERS.postprocessing_diagnostics.subprocess.run", mock)
    return mock


def test_merger_never_recovers_split_stream(tmp_path, monkeypatch):
    part = tmp_path / "vid_ID.f606.mp4"
    part.write_bytes(b"video-only")
    mock = _probe(monkeypatch, [{"codec_type": "video"}])
    assert PostprocessingFailure("Merger", str(part), True).recoverable_video(tmp_path) is None
    assert final_media_path(str(part), tmp_path) is None
    mock.assert_not_called()


@pytest.mark.parametrize("name", ["vid_ID.temp.mp4", "vid_ID.mp4.part", "vid_ID.f140.m4a"])
def test_retry_hint_rejects_intermediates(tmp_path, name):
    path = tmp_path / name
    path.write_bytes(b"partial")
    assert final_media_path(str(path), tmp_path, allow_audio=True) is None


def test_optional_thumbnail_can_recover_verified_final(tmp_path, monkeypatch):
    path = tmp_path / "vid_ID.mp4"
    path.write_bytes(b"completed")
    mock = _probe(monkeypatch, [{"codec_type": "video"}, {"codec_type": "audio"}])
    assert PostprocessingFailure("EmbedThumbnail", str(path), True).recoverable_video(tmp_path) == str(path)
    mock.assert_called_once()
    assert mock.call_args.kwargs["timeout"] == 10


@pytest.mark.parametrize("streams", [
    [{"codec_type": "video"}],
    [{"codec_type": "video", "disposition": {"attached_pic": 1}}, {"codec_type": "audio"}],
    [{"codec_type": "audio"}],
])
def test_optional_failure_rejects_missing_required_stream(tmp_path, monkeypatch, streams):
    path = tmp_path / "vid_ID.mp4"
    path.write_bytes(b"not-valid-final")
    _probe(monkeypatch, streams)
    assert PostprocessingFailure("Metadata", str(path), True).recoverable_video(tmp_path) is None


def test_intentionally_silent_video_allowed(tmp_path, monkeypatch):
    path = tmp_path / "vid_ID.mp4"
    path.write_bytes(b"silent-video")
    _probe(monkeypatch, [{"codec_type": "video"}])
    assert PostprocessingFailure("Metadata", str(path), False).recoverable_video(tmp_path) == str(path)


def test_other_request_file_not_accepted(tmp_path):
    root = tmp_path / "request"
    root.mkdir()
    other = tmp_path / "other.mp4"
    other.write_bytes(b"other")
    assert final_media_path(str(other), root) is None


def test_diagnostic_records_stage_and_fixed_causes_without_private_data(caplog):
    class BrokenMerger:
        def pp_key(self):
            return "Merger"
        def run(self, info):
            ydl.write_debug("Could not find tag for codec privatefile in stream 0\n"
                            "https://private.invalid/token=secret")
            ydl.write_debug("ffmpeg command line: secret no space left on device")
            raise PostProcessingError("Error opening output files: Invalid argument")
    log = logging.getLogger("diagnostic-test")
    with DiagnosticYoutubeDL({"quiet": True}, diagnostic_logger=log) as ydl:
        with pytest.raises(PostProcessingError):
            ydl.run_pp(BrokenMerger(), {"filepath": "private.mp4", "acodec": "aac"})
        assert ydl.postprocessing_failure.stage == "Merger"
        assert ydl.postprocessing_failure.audio_required
    assert "stage=Merger" in caplog.text
    assert "unsupported_codec" in caplog.text
    assert "invalid_argument" in caplog.text
    assert "disk_full" not in caplog.text
    assert "secret" not in caplog.text
    assert "private" not in caplog.text


def test_movefiles_attests_successful_retry_path(tmp_path):
    path = tmp_path / "final.mp4"
    path.write_bytes(b"complete")
    class Move:
        def pp_key(self):
            return "MoveFiles"
        def run(self, info):
            return [], {**info, "filepath": str(path)}
    with DiagnosticYoutubeDL({"quiet": True}, diagnostic_logger=Mock()) as ydl:
        ydl.run_pp(Move(), {})
        assert final_media_path(ydl.final_filepath, tmp_path) == str(path)


def test_actual_download_error_branch_retries_even_with_split_file(tmp_path):
    """Execute actual handler branch with synthetic failed-merger state."""
    path = tmp_path / "vid_ID.f606.mp4"
    path.write_bytes(b"video-only")
    tree = ast.parse((Path(__file__).parents[1] / "DOWN_AND_UP/down_and_up.py").read_text(encoding="utf-8"))
    branch = next(n for n in ast.walk(tree) if isinstance(n, ast.If)
                  and ast.unparse(n.test) == "'Postprocessing' in error_message")
    fn = ast.parse("def run(error_message, info_dict, did_no_pp_retry=False, error_message_sent=False):\n    pass")
    fn.body[0].body = [branch]
    retry_result = {"id": "test", "filepath": "verified.mp4"}
    retry = Mock(return_value=retry_result)
    state = {
        "postprocessing_download": SimpleNamespace(postprocessing_failure=PostprocessingFailure("Merger", str(path), True)),
        "user_dir_name": str(tmp_path), "logger": Mock(), "_video_file_exists_on_disk": lambda: True,
        "_retry_without_ffmpeg_processing": retry, "send_error_to_user": Mock(),
        "_postprocessing_error_text": lambda: "processing error", "message": object(),
    }
    exec(compile(ast.fix_missing_locations(fn), "<branch>", "exec"), state)
    error = "ERROR: Postprocessing: Error opening output files: Invalid argument"
    assert state["run"](error, {"id": "test"}) is retry_result
    retry.assert_called_once()
    assert state["run"](error, {"id": "test"}, did_no_pp_retry=True) == "POSTPROCESSING_ERROR"
    retry.assert_called_once()


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="FFmpeg unavailable")
def test_real_silent_synthetic_clip(tmp_path):
    path = tmp_path / "vid_ID.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "color=c=blue:s=64x64:r=10",
                    "-t", "1", "-c:v", "mpeg4", "-an", str(path)],
                   check=True, capture_output=True, timeout=20)
    assert PostprocessingFailure("Metadata", str(path), False).recoverable_video(tmp_path) == str(path)
    assert PostprocessingFailure("Metadata", str(path), True).recoverable_video(tmp_path) is None


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="FFmpeg unavailable")
def test_real_failed_merger_logs_cause_and_never_accepts_input(tmp_path, caplog):
    from yt_dlp.postprocessor.ffmpeg import FFmpegMergerPP

    video = tmp_path / "vid_ID.f606.ogv"
    audio = tmp_path / "vid_ID.f140.m4a"
    final = tmp_path / "vid_ID.mp4"
    encode = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                             "-f", "lavfi", "-i", "color=c=blue:s=64x64:r=10",
                             "-t", "1", "-c:v", "libtheora", "-an", str(video)],
                            capture_output=True, timeout=20)
    if encode.returncode:
        pytest.skip("Theora encoder unavailable")
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
                    "-t", "1", "-c:a", "aac", str(audio)],
                   capture_output=True, check=True, timeout=20)
    info = {
        "filepath": str(final), "ext": "mp4", "acodec": "aac", "vcodec": "theora",
        "requested_formats": [
            {"filepath": str(video), "vcodec": "theora", "acodec": "none", "protocol": "https"},
            {"filepath": str(audio), "vcodec": "none", "acodec": "aac", "protocol": "https"},
        ],
        "__files_to_merge": [str(video), str(audio)],
    }
    with DiagnosticYoutubeDL({"quiet": True}, diagnostic_logger=logging.getLogger("real-ffmpeg-test")) as ydl:
        with pytest.raises(PostProcessingError):
            ydl.run_pp(FFmpegMergerPP(ydl), info)
        assert ydl.postprocessing_failure.stage == "Merger"
        assert ydl.postprocessing_failure.recoverable_video(tmp_path) is None
        assert video.is_file() and audio.is_file()
        assert "stage=Merger" in caplog.text and "unsupported_codec" in caplog.text
        assert str(tmp_path) not in caplog.text
