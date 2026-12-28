"""Scoped yt-dlp post-processing diagnostics and conservative output recovery.

Do not print raw FFmpeg stderr or commands: they can contain paths, URLs,
headers and user data. Only fixed diagnostic labels are emitted.
"""
import json
import math
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from yt_dlp import YoutubeDL
from yt_dlp.utils import PostProcessingError


_CAUSES = (
    ("unsupported_codec", r"could not find tag for codec|codec not currently supported|unsupported codec"),
    ("truncated_container", r"moov atom not found|end of file|partial file"),
    ("io_error", r"input/output error|i/o error"),
    ("decoder_error", r"error while decoding|error submitting packet to decoder"),
    ("encoder_error", r"error while opening encoder|error submitting a frame to the encoder|unknown encoder"),
    ("invalid_stream", r"invalid data found|invalid (?:nal unit|bitstream|extradata)|could not find codec parameters"),
    ("missing_stream", r"stream map .*matches no streams|matches no streams|does not contain any stream"),
    ("muxer_header", r"could not write header|error initializing output stream"),
    ("missing_file", r"no such file or directory"),
    ("permission_denied", r"permission denied"),
    ("disk_full", r"no space left on device|disk quota exceeded"),
    ("invalid_argument", r"invalid argument"),
    ("output_open", r"error opening output files?"),
)
_STAGES = frozenset({
    "Merger", "Metadata", "EmbedThumbnail", "VideoRemuxer", "VideoConvertor",
    "FixupM4a", "FixupM3u8", "FixupTimestamp", "FixupDuration",
    "ExtractAudio", "EmbedSubtitle", "MoveFiles", "MoveFilesAfterDownload",
})
_OPTIONAL = frozenset({"Metadata", "EmbedThumbnail"})
_MEDIA_EXTS = frozenset({".mp4", ".m4v", ".mkv", ".webm", ".mov", ".avi", ".ts",
                         ".mpegts", ".flv", ".3gp", ".ogv", ".wmv", ".asf"})
_INTERMEDIATE = re.compile(r"\.(?:f\d+|temp|part|frag\d+)(?:\.|$)", re.I)


def final_media_path(filepath, download_dir, *, allow_audio=False):
    """Resolve the downloader-attested name, rejecting intermediate and foreign files."""
    if not filepath:
        return None
    try:
        root = Path(download_dir).resolve(strict=True)
        path = Path(filepath).resolve(strict=True)
        exts = _MEDIA_EXTS | ({".m4a", ".mp3", ".opus", ".aac", ".flac", ".wav"} if allow_audio else set())
        if (not path.is_relative_to(root) or not path.is_file()
                or path.suffix.lower() not in exts
                or _INTERMEDIATE.search(path.name) or path.stat().st_size <= 0):
            return None
        return str(path)
    except (OSError, ValueError, TypeError):
        return None


def verified_video_duration(path, *, audio_required=False):
    """Return a positive finite duration only for a probeable final video."""
    try:
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries",
             "stream=codec_type:stream_disposition=attached_pic:format=duration",
             "-of", "json", str(path)], capture_output=True, text=True,
            timeout=10, check=False,
        )
        if probe.returncode:
            return None
        data = json.loads(probe.stdout)
        streams = data.get("streams", [])
        video = any(s.get("codec_type") == "video"
                    and not s.get("disposition", {}).get("attached_pic") for s in streams)
        audio = any(s.get("codec_type") == "audio" for s in streams)
        duration = float(data.get("format", {}).get("duration", 0))
        if video and (audio or not audio_required) and math.isfinite(duration) and duration > 0:
            return duration
    except (OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError):
        pass
    return None


def resolve_live_chunk(expected_path, download_dir, *, audio_required=False):
    """Require an exact chunk stem and one verified final media file.

    yt-dlp may leave .part/.ytdl and split format files alongside the merged
    output; it may also change .ts to .mp4/.mkv. Never use glob()[0].
    """
    try:
        root = Path(download_dir).resolve(strict=True)
        expected = Path(expected_path)
        if expected.parent.resolve(strict=True) != root:
            return None
        candidates = []
        for file in root.iterdir():
            if file.stem != expected.stem or file.suffix.lower() not in _MEDIA_EXTS:
                continue
            path = final_media_path(file, root)
            if not path or Path(path).parent != root or Path(path).stem != expected.stem:
                continue
            duration = verified_video_duration(path, audio_required=audio_required)
            if duration is not None:
                candidates.append((path, duration))
        # Do not guess which container is current if more than one verified
        # output exists for this chunk.
        return candidates[0] if len(candidates) == 1 else None
    except (OSError, ValueError, TypeError):
        return None


def _cause_labels(message):
    if not isinstance(message, str):
        return set()
    # FFmpeg debug output includes its command line, not a diagnostic.
    if message.lstrip().startswith("ffmpeg command line:"):
        return set()
    return {label for label, pattern in _CAUSES if re.search(pattern, message, re.I)}


def split_failure_fields(exc):
    """Bound stderr inspection and return only fixed diagnostic labels."""
    stderr = getattr(exc, "stderr", None)
    sample = (stderr[:4096] + stderr[-12288:]) if isinstance(stderr, (str, bytes)) else ""
    if isinstance(sample, bytes):
        sample = sample.decode("utf-8", errors="replace")
    causes = ",".join(sorted(_cause_labels(sample))) or "unknown"
    if isinstance(exc, subprocess.TimeoutExpired):
        reason, code = "timeout", "n/a"
    elif isinstance(exc, subprocess.CalledProcessError):
        reason, code = "exit", exc.returncode
    elif isinstance(exc, OSError):
        reason, code = "os_error", exc.errno if isinstance(exc.errno, int) else "n/a"
    else:
        reason, code = "subprocess_error", "n/a"
    return f"reason={reason} exit_code={code} stderr_present={bool(stderr)} causes={causes}"


@dataclass(frozen=True)
class PostprocessingFailure:
    stage: str
    filepath: str | None
    audio_required: bool

    def recoverable_video(self, download_dir):
        """Accept only the actual optional-PP input, never a directory scan."""
        if self.stage not in _OPTIONAL or not self.filepath:
            return None
        path = final_media_path(self.filepath, download_dir)
        if path and verified_video_duration(path, audio_required=self.audio_required) is not None:
            return path
        return None


class DiagnosticYoutubeDL(YoutubeDL):
    """Per-instance instrumentation; no process-wide monkeypatch or new retry policy."""

    def __init__(self, *args, diagnostic_logger, watchdog=None, **kwargs):
        self._diagnostic_logger = diagnostic_logger
        self._download_watchdog = watchdog
        self.postprocessing_failure = None
        self.final_filepath = None
        self._pp_diagnostics = None
        super().__init__(*args, **kwargs)

    def urlopen(self, req):
        if self._download_watchdog is not None:
            return self._download_watchdog.guarded_open(super().urlopen, req)
        return super().urlopen(req)

    def write_debug(self, message, only_once=False):
        if self._pp_diagnostics is not None:
            self._pp_diagnostics.update(_cause_labels(message))
        return super().write_debug(message, only_once)

    def run_pp(self, pp, infodict):
        # Slow local merges/remuxes can have no download callbacks for a long
        # time; the network/idle watchdog must not treat that as a stalled transfer.
        if self._download_watchdog is not None:
            with self._download_watchdog.pause_for_postprocessing():
                return self._run_diagnostic_pp(pp, infodict)
        return self._run_diagnostic_pp(pp, infodict)

    def _run_diagnostic_pp(self, pp, infodict):
        key = pp.pp_key()
        stage = key if key in _STAGES else "other"
        previous = self._pp_diagnostics
        self._pp_diagnostics = set()
        try:
            result = super().run_pp(pp, infodict)
            if stage in {"MoveFiles", "MoveFilesAfterDownload"}:
                self.final_filepath = result.get("filepath")
            return result
        except PostProcessingError as exc:
            labels = self._pp_diagnostics | _cause_labels(str(exc))
            requested = infodict.get("requested_formats") or ()
            audio_required = (any(f.get("acodec") not in (None, "none") for f in requested)
                              or infodict.get("acodec") != "none")
            self.postprocessing_failure = PostprocessingFailure(
                stage, infodict.get("filepath"), audio_required)
            self._diagnostic_logger.warning(
                "[POSTPROCESSING] stage=%s causes=%s",
                stage, ",".join(sorted(labels)) or "unknown",
            )
            raise
        finally:
            self._pp_diagnostics = previous
