"""Total disk space one user's downloads may take at the same time.

MAX_FILE_SIZE_GB limits a single file only. With several parallel downloads one
user filled the server disk (65 GB in users/<id>, 1 GB left, 2026-12-27) and
other users' downloads were refused or failed.
"""
import os
import threading
import time

from CONFIG.limits import LimitsConfig
from HELPERS.limitter import get_file_size_limit_bytes, should_apply_limits_to_admin
from HELPERS.logger import logger

_GIB = 1024 ** 3
_CHECK_INTERVAL = 10  # seconds between directory scans of one user
_TICK_TTL = 60        # a task without progress for this long is not downloading now
_GRACE = 60           # after an abort: time to remove its files before the next one
_LEFTOVER_AGE = 120   # files of a finished task may be removed after this long
_KEEP = ('.txt', '.json', '.jpg', '.jpeg', '.png')  # settings and Always Ask menu data

_lock = threading.Lock()
_users = {}  # user_id -> {'next': time of the next scan, 'tasks': {task: [first, last progress]}}


def limit_bytes(message=None):
    """MAX_USER_DISK_GB, for groups times the same multiplier as the file limit; 0 = no limit."""
    limit = float(getattr(LimitsConfig, 'MAX_USER_DISK_GB', 16) or 0) * _GIB
    private = get_file_size_limit_bytes()
    return int(limit * get_file_size_limit_bytes(message) / private) if private else int(limit)


def disk_usage(user_id):
    """Bytes in users/<id>; a hard-linked file counts once."""
    total, seen = 0, set()
    for root, _dirs, files in os.walk(os.path.join("users", str(user_id))):
        for name in files:
            try:
                st = os.lstat(os.path.join(root, name))
            except OSError:
                continue  # removed while scanning
            if st.st_nlink > 1:
                if (st.st_dev, st.st_ino) in seen:
                    continue
                seen.add((st.st_dev, st.st_ino))
            total += st.st_size
    return total


def _remove_leftovers(user_id):
    """Delete media that failed tasks left in downloads/<name>: it must not count against
    the user's next download. Directories of running tasks are registered and stay untouched."""
    from HELPERS.filesystem_hlp import is_directory_protected
    root = os.path.join("users", str(user_id), "downloads")
    freed = 0
    try:
        dirs = [e.path for e in os.scandir(root) if e.is_dir(follow_symlinks=False)]
    except OSError:
        return
    for path in dirs:
        for sub, _dirs, files in os.walk(path):
            for name in files:
                file_path = os.path.join(sub, name)
                try:
                    st = os.lstat(file_path)
                    # ctime: yt-dlp may set mtime to the upload date of the video
                    if (name.lower().endswith(_KEEP) or name == "do_not_delete_me"
                            or time.time() - st.st_ctime < _LEFTOVER_AGE or is_directory_protected(path)):
                        continue
                    os.remove(file_path)
                    freed += st.st_size
                except OSError:
                    continue
    if freed:
        logger.info(f"USER DISK LIMIT user_id={user_id}: removed {freed / _GIB:.2f} GiB left by finished tasks")


def _usage_over(user_id, allowed):
    """Bytes used when they exceed allowed even without leftovers, otherwise 0."""
    if disk_usage(user_id) <= allowed:
        return 0
    _remove_leftovers(user_id)
    used = disk_usage(user_id)
    return used if used > allowed else 0


def can_start(user_id, message, expected_bytes, active_downloads):
    """False when a further parallel download would not fit; a lone download always may start."""
    limit = limit_bytes(message)
    if active_downloads <= 1 or not limit or not should_apply_limits_to_admin(user_id=user_id):
        return True
    # The estimate assumes the best quality, but a file above the file limit is stopped anyway.
    expected = min(expected_bytes or 0, get_file_size_limit_bytes(message))
    used = _usage_over(user_id, limit - expected)
    if not used:
        return True
    logger.warning(f"USER DISK LIMIT user_id={user_id} not started: {used / _GIB:.2f} GiB used, {expected / _GIB:.2f} GiB expected, limit {limit / _GIB:.0f} GB")
    return False


def check_progress(user_id, message, task):
    """Call from a yt-dlp progress hook. Raises in the user's newest running download
    while all of them together exceed the limit, so the older ones can finish."""
    limit = limit_bytes(message)
    if not limit or not should_apply_limits_to_admin(user_id=user_id):
        return
    now = time.monotonic()
    with _lock:
        user = _users.setdefault(user_id, {'next': 0, 'tasks': {}})
        tasks = user['tasks']
        tasks.setdefault(task, [now, now])[1] = now
        for old in [t for t, (_first, last) in tasks.items() if now - last > _TICK_TTL]:
            del tasks[old]
        if now < user['next'] or task is not max(tasks, key=lambda t: tasks[t][0]):
            return
        user['next'] = now + _CHECK_INTERVAL
    used = _usage_over(user_id, limit)
    if not used:
        return
    with _lock:
        user['next'] = now + _GRACE
    logger.warning(f"USER DISK LIMIT user_id={user_id} aborted the newest download: {used / _GIB:.2f} GiB used, limit {limit / _GIB:.0f} GB")
    # Matched by DOWNLOAD_LIMIT_INDICATORS in HELPERS/ytdlp_errors.py
    raise Exception(f"Download aborted: your downloads take more than {limit / _GIB:.0f} GB in total. "
                    "Wait until the other downloads finish and try again.")


def forget_task(user_id, task):
    """Call when a download ends."""
    with _lock:
        user = _users.get(user_id)
        if user:
            user['tasks'].pop(task, None)
            if not user['tasks']:
                del _users[user_id]
