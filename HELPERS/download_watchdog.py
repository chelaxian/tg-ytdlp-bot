"""Cooperative, request-local watchdog for in-process yt-dlp work.

A timer detects stalled invocations independently of progress callbacks.  It
does NOT abandon the worker or kill Python threads: only the running worker
raises at safe checkpoints (network open/read, retry, progress). The bot keeps
its slot until yt-dlp actually unwinds. Native DNS, plugins, or external
processes that never return cannot be forcibly interrupted here.
"""
import contextlib
import threading
import time


class DownloadWatchdogExpired(RuntimeError):
    """Terminal bot timeout; the existing DOWNLOAD_LIMIT classifier matches it."""


class DownloadWatchdog:
    def __init__(self, *, phase, idle_seconds, deadline=None, cancel_event=None,
                 logger=None, clock=time.monotonic, poll_seconds=1.0):
        if phase not in ("metadata", "download"):
            raise ValueError("Unknown watchdog phase")
        self.phase = phase
        self.idle_seconds = max(0, idle_seconds)
        self.deadline = deadline
        self.cancel_event = cancel_event
        self.logger = logger
        self._clock = clock
        self._poll_seconds = poll_seconds
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._last = clock()
        self._reason = None
        self._paused = 0
        self._bytes = {}
        self._thread = None
        self._logged = False
        self._socket_timeout = 60

    def __enter__(self):
        self._last = self._clock()
        self.checkpoint()
        if self.idle_seconds or self.deadline is not None or self.cancel_event is not None:
            self._thread = threading.Thread(target=self._watch, name="ytdlp-watchdog", daemon=True)
            self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self._stop.set()
        if self._thread is not None:
            self._thread.join()
        with self._lock:
            if self._reason is None and self.cancel_event is not None and self.cancel_event.is_set():
                self._reason = "cancel"
        # If a backend wrapped the exception as an ordinary transport error,
        # retain the terminal watchdog reason rather than triggering fallback.
        # Do not recompute an idle deadline after normal completion.
        self._raise_if_tripped()

    def _observe_locked(self, now):
        if self._reason is not None:
            return
        if self.cancel_event is not None and self.cancel_event.is_set():
            self._reason = "cancel"
        elif self._paused:
            return
        elif self.deadline is not None and now >= self.deadline:
            self._reason = "total"
        elif self.idle_seconds and now - self._last >= self.idle_seconds:
            self._reason = "idle"

    def _raise_if_tripped(self):
        with self._lock:
            reason = self._reason
            log_timeout = reason in ("idle", "total") and not self._logged
            if log_timeout:
                self._logged = True
                idle = int(self._clock() - self._last)
        if log_timeout and self.logger is not None:
            # Emit from the worker, not the timer; logging cannot delay joining the timer.
            self.logger.warning("[DOWNLOAD-WATCHDOG] phase=%s reason=%s idle_seconds=%d",
                                self.phase, reason, idle)
        if reason == "cancel":
            raise DownloadWatchdogExpired("Download cancelled by user (/clean)")
        if reason == "total":
            raise DownloadWatchdogExpired("Download timeout exceeded (task deadline)")
        if reason == "idle":
            raise DownloadWatchdogExpired("Download timeout exceeded (no progress)")

    def _watch(self):
        while not self._stop.wait(self._poll_seconds):
            with self._lock:
                self._observe_locked(self._clock())
                if self._reason is not None:
                    return

    def checkpoint(self):
        with self._lock:
            self._observe_locked(self._clock())
        self._raise_if_tripped()

    def progress(self, status):
        # Check the old idle interval before considering new bytes. Repeated
        # callbacks with the same byte count do not keep a broken job alive.
        self.checkpoint()
        if self.phase != "download":
            return
        if status.get("status") not in ("downloading", "finished"):
            return
        count = status.get("downloaded_bytes")
        key = status.get("filename") or status.get("tmpfilename") or ""
        if not isinstance(count, (int, float)) or count <= 0:
            return
        with self._lock:
            if count > self._bytes.get(key, 0):
                self._bytes[key] = count
                self._last = self._clock()

    def remaining(self):
        self.checkpoint()
        with self._lock:
            if self._paused:
                return None
            now = self._clock()
            left = []
            if self.idle_seconds:
                left.append(self._last + self.idle_seconds - now)
            if self.deadline is not None:
                left.append(self.deadline - now)
            return max(0.01, min(left)) if left else None

    def guarded_options(self, opts):
        """Copy per-invocation options: don't mutate another attempt's hooks."""
        scoped = dict(opts)
        self._socket_timeout = opts.get("socket_timeout") or 60
        scoped["progress_hooks"] = [self.progress, *opts.get("progress_hooks", [])]
        retry = dict(opts.get("retry_sleep_functions") or {})
        for key, func in retry.items():
            if func is not None:
                def bounded_sleep(n, _func=func):
                    remaining = self.remaining()
                    delay = _func(n)
                    return min(delay, remaining) if remaining is not None and delay is not None else delay
                retry[key] = bounded_sleep
        scoped["retry_sleep_functions"] = retry
        return scoped

    @contextlib.contextmanager
    def pause_for_postprocessing(self):
        self.checkpoint()
        with self._lock:
            self._paused += 1
        try:
            yield
        finally:
            with self._lock:
                self._paused -= 1
                if not self._paused:
                    self._last = self._clock()
            self._raise_if_tripped()

    def guarded_open(self, open_response, req):
        self.checkpoint()
        # yt-dlp Request supports per-operation timeout via extensions. Leave
        # compatibility string/urllib requests alone (their socket_timeout
        # option still bounds individual network operations).
        remaining = self.remaining()
        original_timeout = None
        had_timeout = False
        extensions = getattr(req, "extensions", None)
        if remaining is not None and isinstance(extensions, dict):
            had_timeout = "timeout" in extensions
            original_timeout = extensions.get("timeout")
            if original_timeout is None or isinstance(original_timeout, (int, float)):
                extensions["timeout"] = min(original_timeout or self._socket_timeout, remaining)
        try:
            try:
                response = open_response(req)
            except Exception:
                self.checkpoint()
                raise
        finally:
            if remaining is not None and isinstance(extensions, dict):
                if had_timeout:
                    extensions["timeout"] = original_timeout
                else:
                    extensions.pop("timeout", None)
        try:
            self.checkpoint()
        except DownloadWatchdogExpired:
            with contextlib.suppress(Exception):
                response.close()
            raise
        read = response.read

        def guarded_read(*args, **kwargs):
            try:
                self.checkpoint()
                try:
                    data = read(*args, **kwargs)
                except Exception:
                    self.checkpoint()
                    raise
                self.checkpoint()
                return data
            except DownloadWatchdogExpired:
                with contextlib.suppress(Exception):
                    response.close()
                raise

        # yt-dlp Response is a Python object; retain its concrete type and
        # headers/metadata/read interfaces rather than substituting a proxy.
        response.read = guarded_read
        return response
