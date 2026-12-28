import threading
import subprocess
from types import SimpleNamespace

import pytest

from HELPERS.download_watchdog import DownloadWatchdog, DownloadWatchdogExpired
from HELPERS.postprocessing_diagnostics import split_failure_fields


def make_guard(clock, **kwargs):
    return DownloadWatchdog(phase="download", idle_seconds=10, clock=lambda: clock[0], **kwargs)


def test_first_progress_stall_and_worker_join():
    clock = [0]
    guard = make_guard(clock)
    with pytest.raises(DownloadWatchdogExpired, match="no progress"):
        with guard:
            clock[0] = 11
            guard.progress({"status": "downloading", "downloaded_bytes": 100})
    assert not guard._thread.is_alive()


def test_healthy_slow_transfer_and_no_fake_progress():
    clock = [0]
    with pytest.raises(DownloadWatchdogExpired, match="no progress"):
        with make_guard(clock) as guard:
            for count in range(1, 8):
                clock[0] += 8
                guard.progress({"status": "downloading", "downloaded_bytes": count})
            clock[0] += 8
            guard.progress({"status": "downloading", "downloaded_bytes": 7})
            clock[0] += 3
            guard.checkpoint()


def test_deadline_is_shared_across_invocations_not_users():
    clock = [0]
    with make_guard(clock, deadline=20) as guard:
        clock[0] = 8
        guard.progress({"status": "downloading", "downloaded_bytes": 10})
    clock[0] = 12
    with pytest.raises(DownloadWatchdogExpired, match="task deadline"):
        with make_guard(clock, deadline=20) as second:
            clock[0] = 21
            second.checkpoint()
    with make_guard(clock) as other:
        other.checkpoint()


def test_cancellation_closes_current_response_and_joins_timer():
    clock = [0]
    cancelled = threading.Event()
    response = SimpleNamespace(read=lambda: b"data", close=lambda: closed.append(True))
    closed = []
    req = SimpleNamespace(extensions={})
    guard = make_guard(clock, cancel_event=cancelled)
    with pytest.raises(DownloadWatchdogExpired, match="cancelled"):
        with guard:
            guard.guarded_open(lambda _: response, req)
            cancelled.set()
            response.read()
    assert closed == [True]
    assert not guard._thread.is_alive()
    assert req.extensions == {}


def test_postprocessing_does_not_trip_idle_guard():
    clock = [0]
    with make_guard(clock) as guard:
        with guard.pause_for_postprocessing():
            clock[0] = 99
            guard.checkpoint()
        clock[0] = 105
        guard.checkpoint()


def test_network_timeout_and_failure_are_terminal():
    clock = [0]
    req = SimpleNamespace(extensions={"timeout": 60})
    with pytest.raises(DownloadWatchdogExpired, match="no progress"):
        with make_guard(clock) as guard:
            def fake_open(request):
                assert request.extensions["timeout"] <= 10
                clock[0] = 11
                raise OSError("socket timeout")
            guard.guarded_open(fake_open, req)
    assert req.extensions == {"timeout": 60}


def test_ffmpeg_diagnostics_never_expose_stderr_or_command():
    exc = subprocess.CalledProcessError(1, ["ffmpeg", "https://secret.example/token"],
        stderr=b"secret/path cookie=token " + b"x" * 50000 + b" moov atom not found")
    result = split_failure_fields(exc)
    assert "truncated_container" in result
    assert "exit_code=1" in result
    assert "secret" not in result and "token" not in result
    assert "reason=timeout" in split_failure_fields(subprocess.TimeoutExpired("secret", 1))


def test_timeout_is_terminal_but_cookie_retry_still_allowed():
    from HELPERS.ytdlp_errors import classify_retryability
    assert classify_retryability("Download timeout exceeded (no progress)") == "DOWNLOAD_LIMIT"
    assert classify_retryability("Sign in to confirm you’re not a bot") == "AUTH_REQUIRED"


def test_actual_ydl_network_entrypoint_uses_request_timeout(monkeypatch):
    import io
    import logging
    from yt_dlp import YoutubeDL
    from yt_dlp.networking.common import Request, Response
    from HELPERS.postprocessing_diagnostics import DiagnosticYoutubeDL

    req = Request("https://example.invalid/file.mp4")
    clock = [0]
    def backend(self, request):
        assert request.extensions["timeout"] <= 10
        return Response(io.BytesIO(b"test"), request.url, {})
    monkeypatch.setattr(YoutubeDL, "urlopen", backend)
    with pytest.raises(DownloadWatchdogExpired, match="no progress"):
        with make_guard(clock) as guard:
            with DiagnosticYoutubeDL(guard.guarded_options({"quiet": True}),
                    diagnostic_logger=logging.getLogger(__name__), watchdog=guard) as ydl:
                response = ydl.urlopen(req)
                assert response.read(1) == b"t"
                clock[0] = 10
                response.read(1)


def test_real_split_failure_paths_are_bounded_and_sanitized(tmp_path, caplog):
    import ast
    import os
    import logging
    from pathlib import Path
    from unittest.mock import Mock

    path = Path(__file__).parents[1] / "DOWN_AND_UP" / "ffmpeg.py"
    code = ast.parse(path.read_text(encoding="utf8"))
    node = next(n for n in code.body if getattr(n, "name", None) == "_extract_split_part")
    failure = subprocess.CalledProcessError(1, ["secret-path"], stderr=b"secret-url moov atom not found")
    fake = SimpleNamespace(run=Mock(side_effect=failure), SubprocessError=subprocess.SubprocessError)
    env = dict(os=os, subprocess=fake, logger=logging.getLogger(__name__),
               get_ffmpeg_path=lambda: "ffmpeg", split_failure_fields=split_failure_fields)
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec"), env)
    assert not env["_extract_split_part"]("secret-path", 0, 1, str(tmp_path / "secret-output.mp4"))
    assert fake.run.call_count == 2
    assert "phase=copy" in caplog.text and "phase=reencode" in caplog.text
    assert "truncated_container" in caplog.text and "secret" not in caplog.text
