"""TikTok's playback variants use short-side quality and may be HEVC-only.

Keep the menu, actual selector and cache identities consistent. Never infer HD
from a codec label or silently fall back to another advertised resolution.
"""
import math
import re
from urllib.parse import urlparse


def is_tiktok_quality_url(url):
    try:
        host = (urlparse(url).hostname or '').lower().rstrip('.')
    except (TypeError, ValueError):
        return False
    return any(host == d or host.endswith('.' + d)
               for d in ('tiktok.com', 'tiktokv.com', 'tiktok.ru'))


def is_tiktok_quality_key(key):
    return isinstance(key, str) and (key == 'best' or re.fullmatch(r'\d{3,4}p', key) is not None)


def _number(value):
    try:
        value = float(value or 0)
        return max(0, value) if math.isfinite(value) else 0
    except (ValueError, TypeError, OverflowError):
        return 0


def tiktok_quality_key(fmt):
    if fmt.get('vcodec') in (None, '', 'none') or fmt.get('vcodec', '').startswith('images'):
        return None
    w, h = _number(fmt.get('width')), _number(fmt.get('height'))
    side = min(w, h)
    return f'{int(side)}p' if 100 <= side <= 9999 else None


def _codec_family(codec):
    codec = (codec or '').lower()
    if codec.startswith(('h264', 'avc')):
        return 'avc1'
    if codec.startswith(('h265', 'hevc', 'hev1', 'hvc1', 'bytevc1')):
        return 'hevc'
    if codec.startswith(('av01', 'av1')):
        return 'av01'
    if codec.startswith(('vp9', 'vp09')):
        return 'vp9'
    return codec


def tiktok_format_rank(fmt, preferred_codec='avc1'):
    q = tiktok_quality_key(fmt)
    quality = int(q[:-1]) if q else 0
    return (
        quality,
        _number(fmt.get('fps')),
        'watermarked' not in (fmt.get('format_note') or '').lower(),
        _codec_family(fmt.get('vcodec')) == _codec_family(preferred_codec),
        _number(fmt.get('tbr') or fmt.get('vbr')),
        _number(fmt.get('filesize') or fmt.get('filesize_approx')),
    )


def tiktok_preferred_codec(selector):
    match = re.search(r'\[vcodec\*?=(avc1|av01|vp9|h265|hevc)\]', selector or '')
    return match.group(1) if match else 'avc1'


def select_tiktok_format(formats, quality, preferred_codec='avc1'):
    candidates = []
    for fmt in formats or []:
        if not isinstance(fmt, dict):
            continue
        q = tiktok_quality_key(fmt)
        fid = fmt.get('format_id')
        if not q or (quality != 'best' and quality != q):
            continue
        if not isinstance(fid, str) or not re.fullmatch(r'[A-Za-z0-9_.-]+', fid):
            continue
        candidates.append(fmt)
    return max(candidates, key=lambda f: tiktok_format_rank(f, preferred_codec), default=None)


def tiktok_quality_selector(quality, fmt=None):
    """Prefer an actual variant, with same-quality alternatives if its ID rotates.

    Generic selectors work for playlists too: short edge == selected quality,
    regardless of orientation. Explicit quality never falls back to unbounded best.
    """
    if quality == 'best' and fmt is None:
        return 'bv*+ba/b'
    if fmt is not None:
        w, h = int(_number(fmt.get('width'))), int(_number(fmt.get('height')))
        fps = _number(fmt.get('fps'))
        fps_filter = f'[fps>={fps:g}]' if fps > 0 else ''
        bounds = [f'[width={w}][height={h}]{fps_filter}']
        fid = fmt['format_id']
        pinned = f'{fid}+ba' if fmt.get('acodec') == 'none' else fid
        parts = [pinned]
    else:
        side = int(quality[:-1])
        bounds = [f'[width={side}][height>={side}]',
                  f'[height={side}][width>={side}]']
        parts = []
    parts += [f'bv*{b}+ba' for b in bounds] + [f'b{b}' for b in bounds]
    # Muted video is last, and kept at the same advertised resolution.
    parts += [f'bv*{b}' for b in bounds]
    if quality == 'best':
        parts.append('bv*+ba/b')
    return '/'.join(parts)


def tiktok_metadata_is_fresh(url, info, now):
    # Existing non-TikTok metadata cache behavior is unchanged.
    if not is_tiktok_quality_url(url):
        return True
    age = now - _number(info.get('tiktok_fetched_at'))
    return 0 <= age <= 900


_CACHE_PREFIX = 'tkq2_'


def tiktok_cache_key(url, key):
    """Version only semantic TikTok video keys; preserve explicit IDs/audio."""
    if is_tiktok_quality_url(url) and isinstance(key, str) and is_tiktok_quality_key(key.split('@', 1)[0]):
        return _CACHE_PREFIX + key
    return key


def tiktok_visible_cache_keys(url, keys):
    if not is_tiktok_quality_url(url):
        return set(keys)
    return {k[len(_CACHE_PREFIX):] if k.startswith(_CACHE_PREFIX) else k
            for k in keys
            if k.startswith(_CACHE_PREFIX) or not is_tiktok_quality_key(k.split('@', 1)[0])}
