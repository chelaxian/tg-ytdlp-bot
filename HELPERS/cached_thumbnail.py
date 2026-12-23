"""Only reuse validated local thumbnails on latency-critical bot paths."""
from pathlib import Path
import re
from urllib.parse import urlparse

_SAFE_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
_YT_ID = re.compile(r"[A-Za-z0-9_-]{11}\Z")
_MAX_BYTES = 1024 * 1024
_MAX_PIXELS = 16_000_000


def _valid_jpeg(path):
    """The existing download code caps external thumbnails at 1 MiB."""
    try:
        if path.is_symlink() or not path.is_file():
            return False
        if not 0 < path.stat().st_size <= _MAX_BYTES:
            return False
        from PIL import Image
        with Image.open(path) as img:
            if img.format != "JPEG" or not (0 < img.width * img.height <= _MAX_PIXELS):
                return False
            # JPEG verify() does not always decode the compressed payload.
            # The byte/pixel caps keep a full local decode bounded.
            img.load()
        return True
    except Exception:
        return False


def find_cached_thumbnail(directory, url, video_id, *, user_root):
    """Return an exact-item local JPEG or None. No HTTP, retries or extraction.

    A missing/ambiguous video ID must not reuse some other video's cover.
    Both menu and send paths can safely continue without a network thumbnail.
    """
    if not isinstance(video_id, str) or not _SAFE_ID.fullmatch(video_id) or video_id.lower() in {"unknown", "none", "null", "default"}:
        return None
    if not directory or not isinstance(url, str):
        return None
    try:
        host = (urlparse(url).hostname or "").lower()
        base = Path(directory)
    except (TypeError, ValueError):
        return None
    names = []
    if host in ("youtube.com", "youtu.be") or host.endswith((".youtube.com", ".youtu.be")):
        if not _YT_ID.fullmatch(video_id):
            return None
        names.append(f"yt_thumb_{video_id}.jpg")
    else:
        try:
            from URL_PARSERS.thumbnail_downloader import extract_service_info
            service, _ = extract_service_info(url)
            if isinstance(service, str) and service != "unknown" and _SAFE_ID.fullmatch(service):
                names.append(f"{service}_thumb_{video_id}.jpg")
        except Exception:
            pass
    try:
        user_base = Path(user_root)
        trusted_parent = user_base.parent.resolve(strict=True)
        trusted_root = user_base.resolve(strict=True)
        # A user directory itself must not redirect into a different user's
        # directory. Existing in-user directory links are allowed only if
        # their resolved destination remains within this user's root.
        if trusted_root != trusted_parent / user_base.name:
            return None
        parent = base.resolve(strict=True)
        if not parent.is_relative_to(trusted_root):
            return None
    except (OSError, RuntimeError, TypeError):
        return None
    for name in names:
        candidate = base / name
        try:
            # Do not follow a local symlink to another user's file.
            resolved = candidate.resolve(strict=True)
            if resolved.parent != parent:
                continue
        except (OSError, RuntimeError):
            continue
        if _valid_jpeg(candidate):
            return str(resolved)
    return None
