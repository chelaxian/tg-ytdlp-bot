# Command to Set Browser Cookies and Auto-Update YouTube Cookies
from HELPERS.safe_messeger import safe_callback_answer
from pyrogram import filters, enums
from CONFIG.config import Config
from CONFIG.limits import LimitsConfig
from CONFIG.messages import safe_get_messages
from CONFIG.logger_msg import LoggerMsg
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton, ReplyParameters

from HELPERS.app_instance import get_app

from HELPERS.decorators import reply_with_keyboard, background_handler, light_only
from HELPERS.limitter import is_user_in_channel
from HELPERS.logger import send_to_logger, logger, send_to_user, send_to_all, sanitize_error_message
from HELPERS.filesystem_hlp import create_directory
from HELPERS.cookie_file import validate_cookie_bytes, validate_cookie_file, ensure_valid_cookie_file, write_cookie_file
from HELPERS.ask_latency import interactive_http_policy, stage
from HELPERS.ytdlp_errors import is_local_file_error, is_missing_local_file
from HELPERS.safe_messeger import fake_message, safe_send_message, safe_edit_message_text
from pyrogram.errors import FloodWait
import os
import re
import contextlib
from functools import lru_cache
import json
import requests
import re
import time
from requests import Session
from requests.adapters import HTTPAdapter
import yt_dlp
import random
from HELPERS.pot_helper import add_pot_to_ytdl_opts
from HELPERS.proxy_helper import add_proxy_to_ytdl_opts
from URL_PARSERS.youtube import is_youtube_url
# Get app instance for decorators
app = get_app()

# Cache for YouTube cookie validation results
# Format: {user_id: {'result': bool, 'timestamp': float, 'cookie_path': str, 'task_id': str, 'active': bool}}
_youtube_cookie_cache = {}

# Global cache for tracking checked cookie sources per user to prevent infinite loops
# Format: {user_id: {'checked_sources': set, 'last_reset': float}}
_checked_cookie_sources = {}

# Cache for non-YouTube cookie validation results
# Format: {cache_key: {'result': bool, 'timestamp': float, 'cookie_path': str, 'task_id': str, 'active': bool}}
_non_youtube_cookie_cache = {}
# Guard to prevent recursive fallback loops (e.g., when download_func re-triggers fallback)
_non_youtube_fallback_active = set()

# Active task tracking for cookie validation
# Format: {task_id: {'user_id': int, 'start_time': float, 'url': str, 'service': str}}
_active_cookie_tasks = {}

# Round-robin pointer for YouTube cookie sources
_yt_round_robin_index = 0

# YouTube cookie retry tracking per user
# Format: {user_id: {'attempts': [timestamp1, timestamp2, ...], 'last_reset': timestamp}}
_youtube_cookie_retry_tracking = {}

# Cache of successful proxies per (user_id, url) so that within one download task
# (e.g. building Always Ask menu + subsequent quality button press) the bot can
# reuse the same working proxy instead of starting the sequence from scratch.
# Format: {(user_id, url): {'proxy_url': str, 'timestamp': float}}
_proxy_success_cache = {}

# Per-task (user_id, url) set of proxy URLs already tried and failed in this download task.
# Ensures each proxy is tried at most once per task (no infinite loop).
_proxy_failed_for_task = {}

# --------------------------------------------------------------------------------------
# Persistence for window-based limits / caches (survive bot restarts)
# --------------------------------------------------------------------------------------

_COOKIES_STATE_FILE = "CONFIG/.cookies_state.json"
_cookies_state_lock = None
try:
    import threading as _threading  # local alias to avoid name clashes in this huge module
    _cookies_state_lock = _threading.Lock()
except Exception:
    _cookies_state_lock = None


def _cookies_state_cleanup(now_ts: float) -> None:
    """
    Purge expired entries based on configured windows so the file doesn't grow unbounded.
    """
    global _youtube_cookie_cache, _non_youtube_cookie_cache, _checked_cookie_sources, _youtube_cookie_retry_tracking

    max_lifetime = getattr(LimitsConfig, "COOKIE_CACHE_MAX_LIFETIME", 7200)
    retry_window = getattr(LimitsConfig, "YOUTUBE_COOKIE_RETRY_WINDOW", 3600)

    # Cookie validation caches
    try:
        _youtube_cookie_cache = {
            int(uid): entry
            for uid, entry in _youtube_cookie_cache.items()
            if isinstance(entry, dict) and (now_ts - float(entry.get("timestamp", 0)) <= max_lifetime)
        }
    except Exception:
        _youtube_cookie_cache = {}

    try:
        _non_youtube_cookie_cache = {
            str(k): entry
            for k, entry in _non_youtube_cookie_cache.items()
            if isinstance(entry, dict) and (now_ts - float(entry.get("timestamp", 0)) <= max_lifetime)
        }
    except Exception:
        _non_youtube_cookie_cache = {}

    # Checked cookie sources (kept for ~1 hour like runtime cleanup)
    try:
        _checked_cookie_sources = {
            int(uid): data
            for uid, data in _checked_cookie_sources.items()
            if isinstance(data, dict) and (now_ts - float(data.get("last_reset", 0)) <= 3600)
        }
    except Exception:
        _checked_cookie_sources = {}

    # Retry tracking window
    try:
        cleaned = {}
        for uid, data in _youtube_cookie_retry_tracking.items():
            if not isinstance(data, dict):
                continue
            attempts = data.get("attempts", [])
            if not isinstance(attempts, list):
                continue
            attempts = [float(t) for t in attempts if (now_ts - float(t) <= retry_window)]
            if attempts:
                cleaned[int(uid)] = {"attempts": attempts, "last_reset": float(data.get("last_reset", now_ts))}
        _youtube_cookie_retry_tracking = cleaned
    except Exception:
        _youtube_cookie_retry_tracking = {}


def _load_cookies_state_from_disk() -> None:
    global _youtube_cookie_cache, _non_youtube_cookie_cache, _checked_cookie_sources, _youtube_cookie_retry_tracking

    now_ts = time.time()
    if not os.path.exists(_COOKIES_STATE_FILE):
        _cookies_state_cleanup(now_ts)
        return

    try:
        with open(_COOKIES_STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f) or {}
    except Exception as exc:
        logger.error(f"Failed to load cookies state: {exc}")
        _cookies_state_cleanup(now_ts)
        return

    try:
        yc = data.get("youtube_cookie_cache", {}) or {}
        _youtube_cookie_cache = {int(k): v for k, v in yc.items() if isinstance(v, dict)}
    except Exception:
        _youtube_cookie_cache = {}

    try:
        nyc = data.get("non_youtube_cookie_cache", {}) or {}
        _non_youtube_cookie_cache = {str(k): v for k, v in nyc.items() if isinstance(v, dict)}
    except Exception:
        _non_youtube_cookie_cache = {}

    try:
        ccs = data.get("checked_cookie_sources", {}) or {}
        # stored as list in json, restored to set in runtime
        restored = {}
        for k, v in ccs.items():
            if not isinstance(v, dict):
                continue
            sources = v.get("checked_sources", [])
            if not isinstance(sources, list):
                sources = []
            restored[int(k)] = {
                "checked_sources": set(int(x) for x in sources),
                "last_reset": float(v.get("last_reset", now_ts)),
            }
        _checked_cookie_sources = restored
    except Exception:
        _checked_cookie_sources = {}

    try:
        rt = data.get("youtube_cookie_retry_tracking", {}) or {}
        restored = {}
        for k, v in rt.items():
            if not isinstance(v, dict):
                continue
            attempts = v.get("attempts", [])
            if not isinstance(attempts, list):
                attempts = []
            restored[int(k)] = {
                "attempts": [float(t) for t in attempts],
                "last_reset": float(v.get("last_reset", now_ts)),
            }
        _youtube_cookie_retry_tracking = restored
    except Exception:
        _youtube_cookie_retry_tracking = {}

    _cookies_state_cleanup(now_ts)


def _save_cookies_state_to_disk() -> None:
    now_ts = time.time()
    _cookies_state_cleanup(now_ts)

    payload = {
        "saved_at": now_ts,
        "youtube_cookie_cache": {str(k): v for k, v in _youtube_cookie_cache.items()},
        "non_youtube_cookie_cache": {str(k): v for k, v in _non_youtube_cookie_cache.items()},
        "checked_cookie_sources": {
            str(k): {
                "checked_sources": sorted(list(v.get("checked_sources", set()))),
                "last_reset": float(v.get("last_reset", now_ts)),
            }
            for k, v in _checked_cookie_sources.items()
            if isinstance(v, dict)
        },
        "youtube_cookie_retry_tracking": {str(k): v for k, v in _youtube_cookie_retry_tracking.items()},
    }

    try:
        os.makedirs(os.path.dirname(_COOKIES_STATE_FILE), exist_ok=True)
        tmp = _COOKIES_STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
        os.replace(tmp, _COOKIES_STATE_FILE)
    except Exception as exc:
        logger.error(f"Failed to save cookies state: {exc}")
        try:
            tmp = _COOKIES_STATE_FILE + ".tmp"
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass


# Load persisted state on module import
try:
    if _cookies_state_lock:
        with _cookies_state_lock:
            _load_cookies_state_from_disk()
    else:
        _load_cookies_state_from_disk()
except Exception:
    pass

def generate_task_id(user_id: int, url: str, service: str = None) -> str:
    """
    Генерирует уникальный ID задачи для отслеживания состояния.
    
    Args:
        user_id (int): ID пользователя
        url (str): URL для скачивания
        service (str, optional): Название сервиса
        
    Returns:
        str: Уникальный ID задачи
    """
    import hashlib
    task_data = f"{user_id}_{url}_{service}_{time.time()}"
    return hashlib.sha256(task_data.encode()).hexdigest()[:16]

def start_cookie_task(user_id: int, url: str, service: str = None) -> str:
    """
    Начинает отслеживание задачи проверки куки.
    
    Args:
        user_id (int): ID пользователя
        url (str): URL для скачивания
        service (str, optional): Название сервиса
        
    Returns:
        str: ID задачи
    """
    global _active_cookie_tasks
    
    task_id = generate_task_id(user_id, url, service)
    _active_cookie_tasks[task_id] = {
        'user_id': user_id,
        'start_time': time.time(),
        'url': url,
        'service': service
    }
    
    logger.info(f"Started cookie task {task_id} for user {user_id}, URL: {url}")
    return task_id

def finish_cookie_task(task_id: str, success: bool, cookie_path: str = None):
    """
    Завершает задачу проверки куки и обновляет кэш.
    
    Args:
        task_id (str): ID задачи
        success (bool): Успешность проверки
        cookie_path (str, optional): Путь к файлу куки
    """
    global _active_cookie_tasks, _youtube_cookie_cache, _non_youtube_cookie_cache
    
    if task_id not in _active_cookie_tasks:
        logger.warning(f"Task {task_id} not found in active tasks")
        return
    
    task_info = _active_cookie_tasks[task_id]
    user_id = task_info['user_id']
    url = task_info['url']
    service = task_info['service']
    
    # Обновляем кэш в зависимости от типа сервиса
    if service == 'youtube' or (service is None and is_youtube_url(url)):
        _youtube_cookie_cache[user_id] = {
            'result': success,
            'timestamp': time.time(),
            'cookie_path': cookie_path,
            'task_id': task_id,
            'active': False
        }
    else:
        cache_key = get_cookie_cache_key(user_id, url, service)
        _non_youtube_cookie_cache[cache_key] = {
            'result': success,
            'timestamp': time.time(),
            'cookie_path': cookie_path,
            'task_id': task_id,
            'active': False
        }
    
    # Удаляем задачу из активных
    del _active_cookie_tasks[task_id]
    
    logger.info(f"Finished cookie task {task_id} for user {user_id}, success: {success}")
    try:
        if _cookies_state_lock:
            with _cookies_state_lock:
                _save_cookies_state_to_disk()
        else:
            _save_cookies_state_to_disk()
    except Exception:
        pass

def is_cookie_task_active(user_id: int, url: str, service: str = None) -> bool:
    """
    Проверяет, активна ли задача проверки куки для пользователя.
    
    Args:
        user_id (int): ID пользователя
        url (str): URL для скачивания
        service (str, optional): Название сервиса
        
    Returns:
        bool: True если задача активна
    """
    global _active_cookie_tasks
    
    for task_id, task_info in _active_cookie_tasks.items():
        if (task_info['user_id'] == user_id and 
            task_info['url'] == url and 
            task_info['service'] == service):
            return True
    return False

def cleanup_expired_tasks():
    """
    Очищает истекшие задачи и принудительно деактивирует кэш.
    """
    global _active_cookie_tasks, _youtube_cookie_cache, _non_youtube_cookie_cache
    
    from CONFIG.limits import LimitsConfig
    current_time = time.time()
    max_lifetime = LimitsConfig.COOKIE_CACHE_MAX_LIFETIME
    
    # Очищаем истекшие активные задачи
    expired_tasks = []
    for task_id, task_info in _active_cookie_tasks.items():
        if current_time - task_info['start_time'] > max_lifetime:
            expired_tasks.append(task_id)
    
    for task_id in expired_tasks:
        logger.warning(f"Forcefully deactivating expired cookie task {task_id}")
        del _active_cookie_tasks[task_id]
    
    # Очищаем истекшие записи кэша
    expired_youtube_cache = []
    for user_id, cache_entry in _youtube_cookie_cache.items():
        if current_time - cache_entry['timestamp'] > max_lifetime:
            expired_youtube_cache.append(user_id)
    
    for user_id in expired_youtube_cache:
        logger.warning(f"Forcefully deactivating expired YouTube cookie cache for user {user_id}")
        del _youtube_cookie_cache[user_id]
    
    expired_non_youtube_cache = []
    for cache_key, cache_entry in _non_youtube_cookie_cache.items():
        if current_time - cache_entry['timestamp'] > max_lifetime:
            expired_non_youtube_cache.append(cache_key)
    
    for cache_key in expired_non_youtube_cache:
        logger.warning(f"Forcefully deactivating expired non-YouTube cookie cache {cache_key}")
        del _non_youtube_cookie_cache[cache_key]
    
    # Очищаем истекшие записи о проверенных источниках (старше 1 часа)
    global _checked_cookie_sources
    expired_checked_users = []
    for user_id, checked_data in _checked_cookie_sources.items():
        if current_time - checked_data.get('last_reset', 0) > 3600:  # 1 hour
            expired_checked_users.append(user_id)
    
    for user_id in expired_checked_users:
        del _checked_cookie_sources[user_id]
        logger.info(f"Cleared expired checked cookie sources for user {user_id}")
    try:
        if _cookies_state_lock:
            with _cookies_state_lock:
                _save_cookies_state_to_disk()
        else:
            _save_cookies_state_to_disk()
    except Exception:
        pass

def get_checked_cookie_sources(user_id: int) -> set:
    """Получает множество уже проверенных источников куки для пользователя."""
    global _checked_cookie_sources
    if user_id not in _checked_cookie_sources:
        _checked_cookie_sources[user_id] = {'checked_sources': set(), 'last_reset': time.time()}
    return _checked_cookie_sources[user_id]['checked_sources']

def mark_cookie_source_checked(user_id: int, source_index: int):
    """Отмечает источник куки как проверенный для пользователя."""
    global _checked_cookie_sources
    if user_id not in _checked_cookie_sources:
        _checked_cookie_sources[user_id] = {'checked_sources': set(), 'last_reset': time.time()}
    _checked_cookie_sources[user_id]['checked_sources'].add(source_index)
    try:
        if _cookies_state_lock:
            with _cookies_state_lock:
                _save_cookies_state_to_disk()
        else:
            _save_cookies_state_to_disk()
    except Exception:
        pass

def reset_checked_cookie_sources(user_id: int):
    """Сбрасывает список проверенных источников куки для пользователя."""
    global _checked_cookie_sources
    if user_id in _checked_cookie_sources:
        _checked_cookie_sources[user_id] = {'checked_sources': set(), 'last_reset': time.time()}
        logger.info(f"Reset checked cookie sources for user {user_id}")
        try:
            if _cookies_state_lock:
                with _cookies_state_lock:
                    _save_cookies_state_to_disk()
            else:
                _save_cookies_state_to_disk()
        except Exception:
            pass

def reset_all_checked_cookie_sources():
    """Сбрасывает список проверенных источников куки для всех пользователей."""
    global _checked_cookie_sources
    _checked_cookie_sources.clear()
    logger.info("Reset checked cookie sources for all users")
    try:
        if _cookies_state_lock:
            with _cookies_state_lock:
                _save_cookies_state_to_disk()
        else:
            _save_cookies_state_to_disk()
    except Exception:
        pass

def check_youtube_cookie_retry_limit(user_id: int) -> bool:
    """
    Проверяет, не превышен ли лимит попыток перебора YouTube куки для пользователя.
    
    Args:
        user_id (int): ID пользователя
        
    Returns:
        bool: True если лимит не превышен, False если превышен
    """
    global _youtube_cookie_retry_tracking
    
    from CONFIG.limits import LimitsConfig
    
    current_time = time.time()
    
    # Очищаем старые записи
    if user_id in _youtube_cookie_retry_tracking:
        user_data = _youtube_cookie_retry_tracking[user_id]
        # Удаляем попытки старше окна времени
        user_data['attempts'] = [
            attempt_time for attempt_time in user_data['attempts']
            if current_time - attempt_time < LimitsConfig.YOUTUBE_COOKIE_RETRY_WINDOW
        ]
        
        # Если нет попыток в окне, удаляем запись пользователя
        if not user_data['attempts']:
            del _youtube_cookie_retry_tracking[user_id]
            return True
    
    # Проверяем лимит
    if user_id in _youtube_cookie_retry_tracking:
        attempts_count = len(_youtube_cookie_retry_tracking[user_id]['attempts'])
        if attempts_count >= LimitsConfig.YOUTUBE_COOKIE_RETRY_LIMIT_PER_HOUR:
            logger.warning(f"YouTube cookie retry limit exceeded for user {user_id}: {attempts_count}/{LimitsConfig.YOUTUBE_COOKIE_RETRY_LIMIT_PER_HOUR}")
            return False
    
    return True

def record_youtube_cookie_retry_attempt(user_id: int):
    """
    Записывает попытку перебора YouTube куки для пользователя.
    
    Args:
        user_id (int): ID пользователя
    """
    global _youtube_cookie_retry_tracking
    
    current_time = time.time()
    
    if user_id not in _youtube_cookie_retry_tracking:
        _youtube_cookie_retry_tracking[user_id] = {
            'attempts': [],
            'last_reset': current_time
        }
    
    _youtube_cookie_retry_tracking[user_id]['attempts'].append(current_time)
    logger.info(f"Recorded YouTube cookie retry attempt for user {user_id}")
    try:
        if _cookies_state_lock:
            with _cookies_state_lock:
                _save_cookies_state_to_disk()
        else:
            _save_cookies_state_to_disk()
    except Exception:
        pass

def get_youtube_cookie_retry_status(user_id: int) -> dict:
    """
    Возвращает статус попыток перебора YouTube куки для пользователя.
    
    Args:
        user_id (int): ID пользователя
        
    Returns:
        dict: Статус попыток
    """
    global _youtube_cookie_retry_tracking
    
    from CONFIG.limits import LimitsConfig
    
    current_time = time.time()
    
    if user_id in _youtube_cookie_retry_tracking:
        user_data = _youtube_cookie_retry_tracking[user_id]
        # Очищаем старые попытки
        user_data['attempts'] = [
            attempt_time for attempt_time in user_data['attempts']
            if current_time - attempt_time < LimitsConfig.YOUTUBE_COOKIE_RETRY_WINDOW
        ]
        
        attempts_count = len(user_data['attempts'])
        remaining_attempts = max(0, LimitsConfig.YOUTUBE_COOKIE_RETRY_LIMIT_PER_HOUR - attempts_count)
        
        return {
            'user_id': user_id,
            'attempts_count': attempts_count,
            'limit': LimitsConfig.YOUTUBE_COOKIE_RETRY_LIMIT_PER_HOUR,
            'remaining_attempts': remaining_attempts,
            'window_seconds': LimitsConfig.YOUTUBE_COOKIE_RETRY_WINDOW,
            'oldest_attempt': user_data['attempts'][0] if user_data['attempts'] else None,
            'can_retry': remaining_attempts > 0
        }
    else:
        return {
            'user_id': user_id,
            'attempts_count': 0,
            'limit': LimitsConfig.YOUTUBE_COOKIE_RETRY_LIMIT_PER_HOUR,
            'remaining_attempts': LimitsConfig.YOUTUBE_COOKIE_RETRY_LIMIT_PER_HOUR,
            'window_seconds': LimitsConfig.YOUTUBE_COOKIE_RETRY_WINDOW,
            'oldest_attempt': None,
            'can_retry': True
        }

def reset_youtube_cookie_retry_tracking(user_id: int = None):
    """
    Сбрасывает отслеживание попыток перебора YouTube куки.
    
    Args:
        user_id (int, optional): ID пользователя. Если None, сбрасывает для всех пользователей.
    """
    global _youtube_cookie_retry_tracking
    
    if user_id is None:
        _youtube_cookie_retry_tracking.clear()
        logger.info("Reset YouTube cookie retry tracking for all users")
    else:
        if user_id in _youtube_cookie_retry_tracking:
            del _youtube_cookie_retry_tracking[user_id]
            logger.info(f"Reset YouTube cookie retry tracking for user {user_id}")
        else:
            logger.info(f"No YouTube cookie retry tracking found for user {user_id}")
    try:
        if _cookies_state_lock:
            with _cookies_state_lock:
                _save_cookies_state_to_disk()
        else:
            _save_cookies_state_to_disk()
    except Exception:
        pass

def get_unchecked_cookie_sources(user_id: int, cookie_urls: list) -> list:
    """Возвращает список непроверенных источников куки для пользователя."""
    checked_sources = get_checked_cookie_sources(user_id)
    unchecked_indices = []
    
    for i, url in enumerate(cookie_urls):
        if i not in checked_sources:
            unchecked_indices.append(i)
    
    return unchecked_indices

def _save_live_browser_cookies(message, user_id, services=None):
    """Live browser cookies for a user; never raises.

    The web dashboard and its browser are optional. Without them (or when anything about them fails)
    this answers "unavailable" and the caller carries on with its usual menu / backup source.
    """
    try:
        return _save_live_browser_cookies_impl(message, user_id, services)
    except Exception as e:
        logger.warning(f"[cookies] live browser cookies unavailable: {type(e).__name__}: {e}")
        return "unavailable"


def _save_live_browser_cookies_impl(message, user_id, services=None):
    """Save the CURRENT cookies of the admin's live browser session as the user's cookie.txt.

    services: None = every cookie of the session (/cookies_from_browser), else a
    list of service names from browser_session.SERVICE_DOMAINS (the /cookie buttons).
    Returns "saved", "empty" (browser is up but has nothing for these services) or
    "unavailable" (feature off, browser not running, error) - callers fall back
    to their previous behaviour in the last two cases.
    """
    from HELPERS import browser_session
    if not browser_session.enabled():
        return "unavailable"
    user_id = str(user_id)
    # Optional: hand the admin's logins to admins only (Config.BROWSER_COOKIES_ADMIN_ONLY = True)
    if getattr(Config, "BROWSER_COOKIES_ADMIN_ONLY", False) and int(user_id) not in Config.ADMIN:
        return "unavailable"
    explicit = bool(services)                    # a /cookie button asked for one service
    # only the five services (all their domains), never the rest of the browser session
    services = [name for name in (services or browser_session.COOKIE_SERVICES) if name in browser_session.SERVICE_DOMAINS]
    label = ", ".join(services) if len(services) < len(browser_session.COOKIE_SERVICES) else "YouTube, X, Instagram, VK, TikTok"
    try:
        if not browser_session.is_running():
            return "unavailable"
        content, count, domains = browser_session.export_netscape(services=services)
    except browser_session.BrowserError as e:
        logger.warning(f"[cookies] live browser unavailable: {e}")
        return "unavailable"
    except Exception as e:
        logger.error(f"[cookies] live browser export failed: {type(e).__name__}: {e}")
        return "unavailable"
    if not content:
        if explicit:                              # the caller falls back to the static file: say so, the answer differs
            send_to_user(message, safe_get_messages(user_id).COOKIES_LIVE_BROWSER_EMPTY_MSG.format(service=label))
        return "empty"
    ok, reason = validate_cookie_bytes(content, require_entries=True)
    if not ok:
        logger.warning(f"[cookies] live browser export rejected: {reason}")
        return "unavailable"
    user_dir = os.path.join(".", "users", user_id)
    create_directory(user_dir)
    cookie_path = os.path.join(user_dir, os.path.basename(Config.COOKIE_FILE_PATH))
    try:
        write_cookie_file(cookie_path, content)
    except (OSError, ValueError) as e:
        logger.error(f"[cookies] could not write live browser cookies for {user_id}: {e}")
        return "unavailable"
    msgs = safe_get_messages(user_id)
    # service + count only: the host list leaks the browser session's footprint
    send_to_user(message, msgs.COOKIES_LIVE_BROWSER_SAVED_MSG.format(service=label, count=count))
    send_to_logger(message, msgs.COOKIES_LIVE_BROWSER_LOG_MSG.format(user_id=user_id, service=label, count=count))
    return "saved"


# --------------------------------------------------------------------------------------
# Live browser of the dashboard as a cascade step (YouTube / X / Instagram / VK / TikTok)
# --------------------------------------------------------------------------------------
_BROWSER_STEP_SERVICES = frozenset({"youtube", "twitter", "instagram", "vk", "tiktok"})


def _export_live_browser_cookies(user_id, service):
    """Cookies of ONE service from the dashboard's live browser -> a per-attempt temp file path.

    None whenever the step does not apply: unknown service, feature off, browser not running,
    nothing logged in for the service, invalid export, any error. Never raises. The user's own
    cookie.txt is never touched - callers delete the temp file after the attempt.
    """
    if service not in _BROWSER_STEP_SERVICES:
        return None
    try:
        from HELPERS import browser_session
        if not browser_session.enabled():
            return None
        if getattr(Config, "BROWSER_COOKIES_ADMIN_ONLY", False) and int(user_id) not in Config.ADMIN:
            return None
        if not browser_session.is_running():
            return None
        content, count, _domains = browser_session.export_netscape(services=[service])
        if not content or not count:
            return None
        if not validate_cookie_bytes(content, require_entries=True)[0]:
            logger.warning(f"[COOKIES] live browser export for {service} rejected (invalid Netscape)")
            return None
        user_dir = os.path.join("users", str(user_id))
        create_directory(user_dir)
        import uuid
        path = os.path.join(user_dir, f"temp_browser_{service}_{uuid.uuid4().hex[:8]}_cookie.txt")
        write_cookie_file(path, content)
        logger.info(f"[COOKIES] live browser: {count} {service} cookies for a download attempt (user {user_id})")
        return path
    except Exception as e:
        # BrowserError (not running) is routine; everything else is logged but never breaks a download
        logger.info(f"[COOKIES] live browser step skipped for {service}: {type(e).__name__}: {e}")
        return None


@contextlib.contextmanager
def _live_browser_cookie_file(user_id, service):
    """`with _live_browser_cookie_file(uid, 'twitter') as path:` - path or None; the file is removed on exit."""
    path = _export_live_browser_cookies(user_id, service)
    try:
        yield path
    finally:
        if path:
            try:
                os.remove(path)
            except OSError:
                pass


@app.on_message(filters.command("cookies_from_browser") & filters.private)
@background_handler(label="cookies_from_browser", heavy_if=light_only)
def cookies_from_browser(app, message):
    """
    Позволяет пользователю выбрать браузер для извлечения куки.
    
    Функционал:
    - Определяет установленные браузеры
    - Показывает меню выбора
    - Fallback на COOKIE_URL если браузеры не найдены
    
    Args:
        app: Экземпляр приложения
        message: Сообщение команды
    """
    user_id = message.chat.id
    is_admin = int(user_id) in Config.ADMIN
    
    # Check if user is ignored (even admins can be ignored, but ignore/unignore commands are always allowed) - highest priority
    text = getattr(message, 'text', '').strip() if hasattr(message, 'text') else ''
    is_ignore_command = text.startswith(Config.IGNORE_USER_COMMAND) or text.startswith(Config.UNIGNORE_USER_COMMAND)
    
    if not is_ignore_command:
        from DATABASE.firebase_init import is_user_ignored
        if is_user_ignored(message):
            return  # User is ignored, no response at all (even for admins)
    
    # Check if user is blocked (except for admins)
    if not is_admin:
        from DATABASE.firebase_init import is_user_blocked
        if is_user_blocked(message):
            return  # User is blocked, message already sent by is_user_blocked
    
    # For non-admins, we check the subscription
    if not is_admin and not is_user_in_channel(app, message):
        return

    # Logging a request for cookies from browser
    send_to_logger(message, safe_get_messages(user_id).COOKIES_BROWSER_REQUESTED_LOG_MSG)

    # Path to the User's Directory, E.G. "./users/1234567"
    user_dir = os.path.join(".", "users", str(user_id))
    create_directory(user_dir)  # Ensure The User's Folder Exists

    # The admin's live, logged-in browser session (dashboard "Browser" tab) wins:
    # its current cookies, from every tab and service, are taken on each call.
    if _save_live_browser_cookies(message, user_id) == "saved":
        return

    # Dictionary with Browsers and Their Paths
    browsers = {
        "brave": "~/.config/BraveSoftware/Brave-Browser/",
        "chrome": "~/.config/google-chrome/",
        "chromium": "~/.config/chromium/",
        "edge": "~/.config/microsoft-edge/",
        "firefox": "~/.mozilla/firefox/",
        "opera": "~/.config/opera/",
        "safari": "~/Library/Safari/",
        "vivaldi": "~/.config/vivaldi/",
        "whale": ["~/.config/Whale/", "~/.config/naver-whale/"]
    }

    # Create a list of only installed browsers
    installed_browsers = []
    for browser, path in browsers.items():
        if browser == "safari":
            exists = False
        elif isinstance(path, list):
            exists = any(os.path.exists(os.path.expanduser(p)) for p in path)
        else:
            exists = os.path.exists(os.path.expanduser(path))
        if exists:
            installed_browsers.append(browser)

    # Always show menu, even if no browsers found

    # Create buttons for installed browsers
    buttons = []
    for browser in installed_browsers:
        display_name = browser.capitalize()
        button = InlineKeyboardButton(safe_get_messages(user_id).COOKIES_BROWSER_BUTTON_MSG.format(browser_name=display_name), callback_data=f"browser_choice|{browser}")
        buttons.append([button])

    # Add a button to download from remote URL (always available)
    fallback_url = getattr(Config, "COOKIE_URL", None)
    if fallback_url:
        buttons.append([InlineKeyboardButton(safe_get_messages(user_id).DOWNLOAD_FROM_URL_BUTTON_MSG, callback_data="browser_choice|download_from_url")])

    # Add a button to open browser monitoring page
    miniapp_url = getattr(Config, 'MINIAPP_URL', None)
    # Use the URL as a regular link instead of WebApp
    if miniapp_url and miniapp_url.startswith('https://t.me/'):
        logger.info(safe_get_messages(user_id).COOKIES_ADDING_BROWSER_MONITORING_MSG.format(miniapp_url=miniapp_url))
        buttons.append([InlineKeyboardButton(safe_get_messages(user_id).BROWSER_OPEN_BUTTON_MSG, url=miniapp_url)])
    else:
        logger.warning(safe_get_messages(user_id).COOKIES_BROWSER_MONITORING_URL_NOT_CONFIGURED_MSG.format(miniapp_url=miniapp_url))

    # Add a close button
    buttons.append([InlineKeyboardButton(safe_get_messages(user_id).BTN_CLOSE, callback_data="browser_choice|close")])
    keyboard = InlineKeyboardMarkup(buttons)

    # Choose message based on whether browsers are found
    if installed_browsers:
        message_text = safe_get_messages(user_id).SELECT_BROWSER_MSG
    else:
        message_text = safe_get_messages(user_id).SELECT_BROWSER_NO_BROWSERS_MSG
    
    if miniapp_url and miniapp_url.startswith('https://t.me/'):
        message_text += f"\n\n{safe_get_messages(user_id).BROWSER_MONITOR_HINT_MSG}"

    safe_send_message(
        user_id,
        message_text,
        reply_markup=keyboard,
        message=message
    )
    send_to_logger(message, safe_get_messages(user_id).COOKIES_BROWSER_SELECTION_SENT_LOG_MSG)

# Callback Handler for Browser Selection
@app.on_callback_query(filters.regex(r"^browser_choice\|"))
# heavy (download/network): own pool, never the dispatcher threads
@background_handler(label="browser_choice_callback")
def browser_choice_callback(app, callback_query):
    """
    Обрабатывает выбор браузера для извлечения куки.
    
    Функционал:
    - Извлекает куки из выбранного браузера
    - Проверяет работоспособность куки
    - Сохраняет только рабочие куки
    
    Args:
        app: Экземпляр приложения
        callback_query: Callback запрос с выбором браузера
    """
    user_id = callback_query.from_user.id
    logger.info(safe_get_messages(user_id).COOKIES_BROWSER_CALLBACK_MSG.format(callback_data=callback_query.data))
    data = callback_query.data.split("|")[1]  # E.G. "Chromium", "Firefox", or "Close"
    # Path to the User's Directory, E.G. "./users/1234567"
    user_dir = os.path.join(".", "users", str(user_id))
    create_directory(user_dir)
    cookie_file = os.path.join(user_dir, "cookie.txt")

    if data == "close":
        try:
            callback_query.message.delete()
        except Exception:
            callback_query.edit_message_reply_markup(reply_markup=None)
        safe_callback_answer(callback_query, safe_get_messages(user_id).COOKIES_MENU_CLOSED_MSG)
        send_to_logger(callback_query.message, safe_get_messages(user_id).COOKIES_BROWSER_SELECTION_CLOSED_LOG_MSG)
        return

    if data == "download_from_url":
        # Handle download from remote URL
        fallback_url = getattr(Config, "COOKIE_URL", None)
        if not fallback_url:
            safe_edit_message_text(callback_query.message.chat.id, callback_query.message.id, safe_get_messages(user_id).COOKIES_NO_BROWSERS_NO_URL_MSG)
            safe_callback_answer(callback_query, safe_get_messages(user_id).COOKIES_NO_REMOTE_URL_MSG)
            return

        # Update message to show downloading
        safe_edit_message_text(callback_query.message.chat.id, callback_query.message.id, safe_get_messages(user_id).COOKIES_DOWNLOADING_FROM_URL_MSG)
        
        try:
            ok, status, content, err = _download_content(fallback_url, timeout=30, user_id=user_id)
            if ok:
                # basic validation
                if not fallback_url.lower().endswith('.txt'):
                    safe_edit_message_text(callback_query.message.chat.id, callback_query.message.id, safe_get_messages(user_id).COOKIE_FALLBACK_URL_NOT_TXT_MSG)
                    safe_callback_answer(callback_query, safe_get_messages(user_id).COOKIES_INVALID_FILE_FORMAT_MSG)
                    return
                if len(content or b"") > 100 * 1024:
                    safe_edit_message_text(callback_query.message.chat.id, callback_query.message.id, safe_get_messages(user_id).COOKIE_FALLBACK_TOO_LARGE_MSG)
                    safe_callback_answer(callback_query, safe_get_messages(user_id).COOKIES_FILE_TOO_LARGE_CALLBACK_MSG)
                    return
                write_cookie_file(cookie_file, content)
                safe_edit_message_text(callback_query.message.chat.id, callback_query.message.id, safe_get_messages(user_id).COOKIE_YT_FALLBACK_SAVED_MSG)
                safe_callback_answer(callback_query, safe_get_messages(user_id).COOKIES_DOWNLOADED_SUCCESSFULLY_MSG)
                send_to_logger(callback_query.message, safe_get_messages(user_id).COOKIES_FALLBACK_SUCCESS_LOG_MSG)
            else:
                if status is not None:
                    safe_edit_message_text(callback_query.message.chat.id, callback_query.message.id, safe_get_messages(user_id).COOKIE_FALLBACK_UNAVAILABLE_MSG.format(status=status))
                    safe_callback_answer(callback_query, safe_get_messages(user_id).COOKIES_SERVER_ERROR_MSG.format(status=status))
                else:
                    safe_edit_message_text(callback_query.message.chat.id, callback_query.message.id, safe_get_messages(user_id).COOKIE_FALLBACK_ERROR_MSG)
                    safe_callback_answer(callback_query, safe_get_messages(user_id).COOKIES_DOWNLOAD_FAILED_MSG)
                send_to_logger(callback_query.message, safe_get_messages(user_id).COOKIES_FALLBACK_FAILED_LOG_MSG.format(status=status))
        except Exception as e:
            safe_edit_message_text(callback_query.message.chat.id, callback_query.message.id, safe_get_messages(user_id).COOKIE_FALLBACK_UNEXPECTED_MSG)
            safe_callback_answer(callback_query, safe_get_messages(user_id).COOKIES_UNEXPECTED_ERROR_MSG)
            send_to_logger(callback_query.message, safe_get_messages(user_id).COOKIES_FALLBACK_UNEXPECTED_ERROR_LOG_MSG.format(error_type=type(e).__name__, error=str(e)))
        return

    browser_option = data

    # Dictionary with Browsers and Their Paths (Same as ABOVE)
    browsers = {
        "brave": "~/.config/BraveSoftware/Brave-Browser/",
        "chrome": "~/.config/google-chrome/",
        "chromium": "~/.config/chromium/",
        "edge": "~/.config/microsoft-edge/",
        "firefox": "~/.mozilla/firefox/",
        "opera": "~/.config/opera/",
        "safari": "~/Library/Safari/",
        "vivaldi": "~/.config/vivaldi/",
        "whale": ["~/.config/Whale/", "~/.config/naver-whale/"]
    }
    if browser_option not in browsers:
        # Only the names offered in the menu; never pass arbitrary callback data to yt-dlp
        safe_callback_answer(callback_query, safe_get_messages(user_id).COOKIES_BROWSER_NOT_INSTALLED_CALLBACK_MSG)
        return
    path = browsers.get(browser_option)
    # If the browser is not installed, we inform the user and do not execute the command
    if (browser_option == "safari") or (
            isinstance(path, list) and not any(os.path.exists(os.path.expanduser(p)) for p in path)
    ) or (isinstance(path, str) and not os.path.exists(os.path.expanduser(path))):
        safe_edit_message_text(callback_query.message.chat.id, callback_query.message.id, safe_get_messages(user_id).COOKIES_BROWSER_NOT_INSTALLED_MSG.format(browser=browser_option.capitalize()))
        try:
            safe_callback_answer(callback_query, safe_get_messages(user_id).COOKIES_BROWSER_NOT_INSTALLED_CALLBACK_MSG)
        except Exception:
            pass
        send_to_logger(callback_query.message, safe_get_messages(user_id).COOKIES_BROWSER_NOT_INSTALLED_LOG_MSG.format(browser=browser_option))
        return

    # Extract cookies from browser using yt-dlp Python API
    try:
        from yt_dlp.cookies import extract_cookies_from_browser
        cookie_jar = extract_cookies_from_browser(browser_option)
        cookie_jar.save(cookie_file)
        safe_edit_message_text(callback_query.message.chat.id, callback_query.message.id, safe_get_messages(user_id).COOKIES_SAVED_USING_BROWSER_MSG.format(browser=browser_option))
        send_to_logger(callback_query.message, safe_get_messages(user_id).COOKIES_SAVED_BROWSER_LOG_MSG.format(browser=browser_option))
    except Exception as e:
        safe_edit_message_text(callback_query.message.chat.id, callback_query.message.id, safe_get_messages(user_id).COOKIES_FAILED_TO_SAVE_MSG.format(error=str(e)))
        send_to_logger(callback_query.message,
                       f"Failed to save cookies using browser {browser_option}: {e}")

    safe_callback_answer(callback_query, safe_get_messages(user_id).COOKIES_BROWSER_CHOICE_UPDATED_MSG)

#############################################################################################################################

# SEND COOKIE VIA Document
# Принимаем cookie.txt не только в личке, но и в группах/топиках
@app.on_message(filters.document)
@reply_with_keyboard
@background_handler(label="cookie_document")
def save_my_cookie(app, message):
    """
    Сохраняет куки, загруженные пользователем как документ.
    
    Проверяет:
    - Размер файла (максимум 100KB)
    - Расширение (.txt)
    - Формат (Netscape HTTP Cookie File)
    
    Args:
        app: Экземпляр приложения
        message: Сообщение с документом
    """
    user_id = str(message.chat.id)
    # Check file size
    if message.document.file_size > 100 * 1024:
        send_to_all(message, safe_get_messages(user_id).COOKIES_FILE_TOO_LARGE_MSG)
        return
    # Check extension (documents may come without a file name)
    if not (message.document.file_name or '').lower().endswith('.txt'):
        send_to_all(message, safe_get_messages(user_id).COOKIES_INVALID_FORMAT_MSG)
        return
    # Download the file to a temporary folder to check the contents
    import tempfile
    with tempfile.TemporaryDirectory() as tmpdir:
        # Fixed name: the sender-controlled file name never becomes part of a path
        tmp_path = os.path.join(tmpdir, "upload.txt")
        app.download_media(message, file_name=tmp_path)
        try:
            with open(tmp_path, 'rb') as f:
                raw_cookie = f.read()
        except OSError as e:
            send_to_all(message, safe_get_messages(user_id).COOKIES_ERROR_READING_MSG.format(error=e))
            return
        # yt-dlp requires the Netscape header on the FIRST line; a header found
        # further down passed the old substring check but was rejected on every
        # request (issue #478).
        cookie_ok, cookie_reason = validate_cookie_bytes(raw_cookie, require_entries=True)
        if not cookie_ok:
            logger.info(f"[cookies] Rejected uploaded cookie file for user {user_id}: {cookie_reason}")
            send_to_all(message, safe_get_messages(user_id).COOKIES_INVALID_COOKIE_MSG)
            return
        # If all checks are passed - save the file to the user's folder
        user_folder = f"./users/{user_id}"
        create_directory(user_folder)
        cookie_filename = os.path.basename(Config.COOKIE_FILE_PATH)
        cookie_file_path = os.path.join(user_folder, cookie_filename)
        try:
            write_cookie_file(cookie_file_path, raw_cookie)
        except OSError as e:
            send_to_all(message, safe_get_messages(user_id).COOKIES_ERROR_READING_MSG.format(error=e))
            return
    send_to_user(message, safe_get_messages(user_id).COOKIES_FILE_SAVED_MSG)
    send_to_logger(message, safe_get_messages(user_id).COOKIES_FILE_SAVED_USER_LOG_MSG.format(user_id=user_id))

@app.on_callback_query(filters.regex(r"^download_cookie\|"))
# heavy (download/network): own pool, never the dispatcher threads
@background_handler(label="download_cookie_callback")
def download_cookie_callback(app, callback_query):
    """
    Обрабатывает выбор сервиса для скачивания куки.
    
    Поддерживаемые сервисы:
    - YouTube (с проверкой работоспособности)
    - Instagram, Twitter, TikTok, Facebook
    - Собственные куки пользователя
    - Извлечение из браузера
    
    Args:
        app: Экземпляр приложения
        callback_query: Callback запрос с выбором сервиса
    """
    user_id = callback_query.from_user.id
    data = callback_query.data.split("|")[1]

    if data == "youtube":
        # Send initial message about starting the process
        safe_edit_message_text(
            callback_query.message.chat.id, 
            callback_query.message.id, 
            safe_get_messages(user_id).COOKIES_YOUTUBE_TEST_START_MSG
        )
        download_and_validate_youtube_cookies(app, callback_query, user_id=user_id)
    elif data == "instagram":
        if _save_live_browser_cookies(callback_query.message, user_id, ["instagram"]) != "saved":
            download_and_save_cookie(app, callback_query, Config.INSTAGRAM_COOKIE_URL, "instagram")
    elif data == "twitter":
        if _save_live_browser_cookies(callback_query.message, user_id, ["twitter"]) != "saved":
            download_and_save_cookie(app, callback_query, Config.TWITTER_COOKIE_URL, "twitter")
    elif data == "tiktok":
        if _save_live_browser_cookies(callback_query.message, user_id, ["tiktok"]) != "saved":
            download_and_save_cookie(app, callback_query, Config.TIKTOK_COOKIE_URL, "tiktok")
    elif data == "vk":
        if _save_live_browser_cookies(callback_query.message, user_id, ["vk"]) != "saved":
            download_and_save_cookie(app, callback_query, Config.VK_COOKIE_URL, "vk")
    elif data == "check_cookie":
        try:
            # Run cookie checking directly using a fake message
            checking_cookie_file(app, fake_message(Config.CHECK_COOKIE_COMMAND, user_id))
            try:
                safe_callback_answer(callback_query)
            except Exception:
                pass
        except Exception as e:
            logger.error(LoggerMsg.COOKIES_FAILED_START_BROWSER_LOG_MSG.format(e=e))
            try:
                safe_callback_answer(callback_query, safe_get_messages(user_id).COOKIES_FAILED_RUN_CHECK_MSG, show_alert=False)
            except Exception:
                pass
    #elif data == "facebook":
        #download_and_save_cookie(app, callback_query, Config.FACEBOOK_COOKIE_URL, "facebook")
    elif data == "own":
        try:
            safe_callback_answer(callback_query)
        except Exception:
            pass
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton(safe_get_messages(user_id).URL_EXTRACTOR_SAVE_AS_COOKIE_HINT_CLOSE_BUTTON_MSG, callback_data="save_as_cookie_hint|close")]
        ])
        from HELPERS.safe_messeger import safe_send_message
        safe_send_message(
            callback_query.message.chat.id,
            safe_get_messages(user_id).SAVE_AS_COOKIE_HINT,
            reply_parameters=ReplyParameters(message_id=callback_query.message.id if hasattr(callback_query.message, 'id') else None),
            reply_markup=keyboard,
            _callback_query=callback_query,
            _fallback_notice=safe_get_messages(user_id).FLOOD_LIMIT_TRY_LATER_MSG
        )
    elif data == "from_browser":
        try:
            cookies_from_browser(app, fake_message("/cookies_from_browser", user_id))
        except FloodWait as e:
            from HELPERS.safe_messeger import _write_flood_wait_file
            _write_flood_wait_file(user_id, e.value)
            try:
                safe_callback_answer(callback_query, safe_get_messages(user_id).COOKIES_FLOOD_LIMIT_MSG, show_alert=False)
            except Exception:
                pass
        except Exception as e:
            logger.error(LoggerMsg.COOKIES_FAILED_START_BROWSER_LOG_MSG.format(e=e))
            try:
                safe_callback_answer(callback_query, safe_get_messages(user_id).COOKIES_FAILED_OPEN_BROWSER_MSG, show_alert=True)
            except Exception:
                pass
    elif data == "close":
        try:
            callback_query.message.delete()
        except Exception:
            callback_query.edit_message_reply_markup(reply_markup=None)
        safe_callback_answer(callback_query, safe_get_messages(user_id).COOKIES_MENU_CLOSED_MSG)
        return

@app.on_callback_query(filters.regex(r"^save_as_cookie_hint\|"))
def save_as_cookie_hint_callback(app, callback_query):
    """
    Обрабатывает закрытие подсказки о сохранении куки.
    
    Args:
        app: Экземпляр приложения
        callback_query: Callback запрос
    """
    user_id = callback_query.from_user.id
    data = callback_query.data.split("|")[1]
    if data == "close":
        try:
            callback_query.message.delete()
        except Exception:
            callback_query.edit_message_reply_markup(reply_markup=None)
        safe_callback_answer(callback_query, safe_get_messages(user_id).COOKIES_HINT_CLOSED_MSG)
        send_to_logger(callback_query.message, safe_get_messages(user_id).COOKIES_SAVE_AS_HINT_CLOSED_MSG)
        return

# Called from url_distractor - no decorator needed
def checking_cookie_file(app, message):
    """
    Проверяет существующий файл куки пользователя.
    
    Проверяет:
    - Существование файла куки
    - Правильность формата (Netscape HTTP Cookie File)
    - Наличие YouTube доменов
    - Работоспособность куки через test_youtube_cookies()
    """
    user_id = str(message.chat.id)
    cookie_filename = os.path.basename(Config.COOKIE_FILE_PATH)
    file_path = os.path.join("users", user_id, cookie_filename)

    if os.path.exists(file_path):
        with open(file_path, "r", encoding="utf-8", errors="replace") as cookie:
            cookie_content = cookie.read()
        # Same header rule yt-dlp applies ("#( Netscape)? HTTP Cookie File" on line 1)
        if validate_cookie_file(file_path)[0]:
            # Check the functionality of YouTube cookies
            from HELPERS.safe_messeger import safe_send_message
            initial_msg = safe_send_message(message.chat.id, safe_get_messages(user_id).COOKIES_FILE_EXISTS_MSG, parse_mode=enums.ParseMode.HTML)
            
            # Check if the file contains YouTube cookies (by domain column)
            def _has_youtube_domain(text: str) -> bool:
                for raw in text.split('\n'):
                    line = raw.strip()
                    if not line or line.startswith('#'):
                        continue
                    # Split by tabs or spaces, domain is the first column
                    parts = line.split('\t') if '\t' in line else line.split()
                    if not parts:
                        continue
                    domain = parts[0].lower()
                    # Безопасная проверка домена через urlparse
                    try:
                        from urllib.parse import urlparse
                        parsed_domain = urlparse(f"https://{domain}")
                        domain_hostname = (parsed_domain.hostname or '').lower()
                        if domain_hostname in ('youtube.com', 'www.youtube.com', 'youtu.be', 'www.youtu.be') or \
                           domain_hostname.endswith('.youtube.com') or domain_hostname.endswith('.youtu.be'):
                            return True
                    except Exception:
                        pass
                return False
            if _has_youtube_domain(cookie_content):
                if test_youtube_cookies(file_path, user_id=user_id):
                    if initial_msg is not None and hasattr(initial_msg, 'id'):
                        safe_edit_message_text(message.chat.id, initial_msg.id, safe_get_messages(user_id).COOKIES_YOUTUBE_WORKING_PROPERLY_MSG)
                    send_to_logger(message, safe_get_messages(user_id).COOKIES_FILE_WORKING_LOG_MSG)
                else:
                    if initial_msg is not None and hasattr(initial_msg, 'id'):
                        safe_edit_message_text(message.chat.id, initial_msg.id, safe_get_messages(user_id).COOKIES_YOUTUBE_EXPIRED_INVALID_MSG)
                    send_to_logger(message, safe_get_messages(user_id).COOKIES_FILE_EXPIRED_LOG_MSG)
            else:
                send_to_user(message, safe_get_messages(user_id).COOKIES_SKIPPED_VALIDATION_MSG)
                send_to_logger(message, safe_get_messages(user_id).COOKIES_FILE_CORRECT_FORMAT_LOG_MSG)
        else:
            send_to_user(message, safe_get_messages(user_id).COOKIES_INCORRECT_FORMAT_MSG)
            send_to_logger(message, safe_get_messages(user_id).COOKIES_FILE_INCORRECT_FORMAT_LOG_MSG)
    else:
        send_to_user(message, safe_get_messages(user_id).COOKIES_FILE_NOT_FOUND_MSG)
        send_to_logger(message, safe_get_messages(user_id).COOKIES_FILE_NOT_FOUND_LOG_MSG)


def download_cookie(app, message):
    """
    Показывает меню с кнопками для скачивания файлов куки с разных сервисов.
    
    Поддерживаемые сервисы:
    - YouTube, Instagram, Twitter/X, TikTok, Facebook
    - Собственные куки пользователя
    - Извлечение из браузера
    
    Args:
        app: Экземпляр приложения
        message: Сообщение команды
    """
    user_id = str(message.chat.id)
    
    # Check for fast command with arguments: /cookie youtube, /cookie youtube <n>, /cookie instagram, etc.
    try:
        parts = (message.text or "").split()
        if len(parts) >= 2:
            service = parts[1].lower()
            if service == "youtube":
                # Handle YouTube cookies directly
                user_id = str(message.chat.id)
                user_dir = os.path.join("users", user_id)
                create_directory(user_dir)
                cookie_filename = os.path.basename(Config.COOKIE_FILE_PATH)
                cookie_file_path = os.path.join(user_dir, cookie_filename)
                
                # Send initial message
                send_to_user(message, safe_get_messages(user_id).COOKIES_YOUTUBE_TEST_START_MSG)
                
                # Check existing cookies first
                if os.path.exists(cookie_file_path):
                    if test_youtube_cookies(cookie_file_path, user_id=user_id):
                        send_to_user(message, safe_get_messages(user_id).COOKIES_YOUTUBE_WORKING_MSG)
                        return
                    else:
                        send_to_user(message, safe_get_messages(user_id).COOKIES_YOUTUBE_EXPIRED_MSG)
                # Optional specific index: /cookie youtube <n>
                selected_index = None
                if len(parts) >= 3 and parts[2].isdigit():
                    try:
                        selected_index = int(parts[2])
                    except Exception:
                        selected_index = None
                # Download and validate new cookies (optionally a specific source)
                download_and_validate_youtube_cookies(app, message, selected_index=selected_index, user_id=user_id)
                return
            elif service in ["instagram", "twitter", "tiktok", "facebook", "own", "from_browser", "vk"]:
                # Fast command - directly call the callback
                fake_callback = fake_message(f"/cookie {service}", user_id)
                fake_callback.data = f"download_cookie|{service}"
                fake_callback.from_user = message.from_user
                fake_callback.message = message
                download_cookie_callback(app, fake_callback)
                return
    except Exception as e:
        logger.error(LoggerMsg.COOKIES_ERROR_FAST_COMMAND_LOG_MSG.format(e=e))
        pass
    
    # Buttons for services
    buttons = [
        [
            InlineKeyboardButton(
                safe_get_messages(user_id).COOKIES_YOUTUBE_BUTTON_MSG.format(max=max(1, len(get_youtube_cookie_urls()))),
                callback_data="download_cookie|youtube"
            ),
            InlineKeyboardButton(safe_get_messages(user_id).COOKIES_FROM_BROWSER_BUTTON_MSG, callback_data="download_cookie|from_browser"),            
        ],
        [
            InlineKeyboardButton(safe_get_messages(user_id).COOKIES_TWITTER_BUTTON_MSG, callback_data="download_cookie|twitter"),
            InlineKeyboardButton(safe_get_messages(user_id).COOKIES_TIKTOK_BUTTON_MSG, callback_data="download_cookie|tiktok"),
        ],
        [
            InlineKeyboardButton(safe_get_messages(user_id).COOKIES_VK_BUTTON_MSG, callback_data="download_cookie|vk"),
            InlineKeyboardButton(safe_get_messages(user_id).COOKIES_INSTAGRAM_BUTTON_MSG, callback_data="download_cookie|instagram"),
        ],
        [

            InlineKeyboardButton(safe_get_messages(user_id).COOKIES_CHECK_COOKIE_BUTTON_MSG, callback_data="download_cookie|check_cookie"),
            InlineKeyboardButton(safe_get_messages(user_id).COOKIES_YOUR_OWN_BUTTON_MSG, callback_data="download_cookie|own"),            
        ],
        [         
            InlineKeyboardButton(safe_get_messages(user_id).URL_EXTRACTOR_HELP_CLOSE_BUTTON_MSG, callback_data="download_cookie|close")
        ],
    ]
    keyboard = InlineKeyboardMarkup(buttons)
    messages = safe_get_messages(user_id)
    text = f"""
{messages.COOKIE_MENU_TITLE_MSG}

{messages.COOKIE_MENU_DESCRIPTION_MSG}
{messages.COOKIE_MENU_SAVE_INFO_MSG}

<blockquote>
{messages.COOKIE_MENU_TIP_HEADER_MSG}
{messages.COOKIE_MENU_TIP_YOUTUBE_MSG}
{messages.COOKIE_MENU_TIP_YOUTUBE_INDEX_MSG.format(max_index=len(get_youtube_cookie_urls()))}
{messages.COOKIE_MENU_TIP_VERIFY_MSG}
</blockquote>
"""
    from HELPERS.safe_messeger import safe_send_message
    safe_send_message(
        chat_id=user_id,
        text=text,
        reply_markup=keyboard,
        reply_parameters=ReplyParameters(message_id=message.id),
        message=message
    )




def _sanitize_error_detail(detail: str, url: str) -> str:
    """
    Очищает детали ошибки от чувствительной информации (URL).
    
    Args:
        detail (str): Детали ошибки
        url (str): URL для скрытия
        
    Returns:
        str: Очищенная строка ошибки
    """
    try:
        return (detail or "").replace(url or "", "<hidden-url>")
    except Exception:
        return "<hidden>"

@lru_cache(maxsize=None)
def _get_trusted_cookie_urls() -> frozenset[str]:
    """Exact cookie-fetch URLs the admin configured in Config.*COOKIE_URL are trusted.
    Substring match (not endswith) covers both COOKIE_URL and YOUTUBE_COOKIE_URL_1..10,
    while correctly skipping YOUTUBE_COOKIE_TEST_URL / YOUTUBE_COOKIE_ORDER (no 'COOKIE_URL' substring).
    Cached (frozenset): Config.*COOKIE_URL are static at runtime — config.py changes need a restart."""
    urls = set()
    for attr in dir(Config):
        if "COOKIE_URL" in attr:
            val = getattr(Config, attr, None)
            if isinstance(val, str) and val:
                urls.add(val)
    return frozenset(urls)


def _download_content(url: str, timeout: int = 30, user_id: int | None = None, allow_domain_fallback: bool = True):
    """Скачивает бинарный контент, при необходимости используя пользовательский прокси."""
    if not url:
        return False, None, None, "empty-url"
    
    # Валидация URL для предотвращения SSRF
    try:
        from services.lists_service import _validate_url_for_ssrf
        is_valid, error_msg = _validate_url_for_ssrf(url, allowed_urls=_get_trusted_cookie_urls())
        if not is_valid:
            logger.warning(f"[COOKIES] Blocked SSRF attempt: {error_msg}")
            return False, None, None, f"invalid-url: {error_msg}"
    except Exception as e:
        logger.warning(f"[COOKIES] URL validation error: {e}")
        return False, None, None, f"validation-error: {str(e)}"
    
    sess = Session()
    sess.trust_env = False
    proxy_reason = None
    proxies = None
    
    if user_id is not None:
        try:
            from COMMANDS.proxy_cmd import get_requests_proxies
            proxies, proxy_reason = get_requests_proxies(user_id=user_id, url=url, allow_domain_fallback=allow_domain_fallback)
            if proxies:
                logger.info(f"[COOKIES] Using {proxy_reason or 'user'} proxy for {_sanitize_error_detail(url, url)} download (user_id={user_id})")
        except Exception as e:
            logger.warning(f"[COOKIES] Failed to build proxy config for user {user_id}: {e}")
            proxies = None
            proxy_reason = None
    
    try:
        sess.headers.update({'User-Agent': 'tg-ytdlp-bot/1.0', 'Connection': 'close'})
        http_timeout, http_retries = interactive_http_policy(timeout, 2)
        adapter = HTTPAdapter(pool_connections=2, pool_maxsize=4, max_retries=http_retries, pool_block=False)
        sess.mount('http://', adapter)
        sess.mount('https://', adapter)
        with stage('credential_http'):
            resp = sess.get(url, timeout=http_timeout, proxies=proxies)
        status = resp.status_code
        if status == 200:
            data = resp.content
            resp.close()
            return True, status, data, None
        else:
            resp.close()
            return False, status, None, f"http-status-{status}"
    except requests.exceptions.RequestException as e:
        return False, None, None, f"{type(e).__name__}: {e}"
    finally:
        try:
            sess.close()
        except Exception:
            pass

def download_and_save_cookie(app, callback_query, url, service):
    """
    Скачивает и сохраняет куки для указанного сервиса.
    
    Args:
        app: Экземпляр приложения
        callback_query: Callback запрос
        url (str): URL для скачивания куки
        service (str): Название сервиса (youtube, instagram, etc.)
    """
    user_id = str(callback_query.from_user.id)

    # Validate config
    if not url:
        send_to_user(callback_query.message, safe_get_messages(user_id).COOKIES_SOURCE_NOT_CONFIGURED_MSG.format(service=service.capitalize()))
        send_to_logger(callback_query.message, safe_get_messages(user_id).COOKIES_SERVICE_URL_EMPTY_LOG_MSG.format(service=service.capitalize(), user_id=user_id))
        return

    try:
        ok, status, content, err = _download_content(url, timeout=30, user_id=user_id)
        if ok:
            # Optional: validate extension (do not expose URL); keep internal check
            if not url.lower().endswith('.txt'):
                send_to_user(callback_query.message, safe_get_messages(user_id).COOKIES_SOURCE_MUST_BE_TXT_MSG.format(service=service.capitalize()))
                send_to_logger(callback_query.message, safe_get_messages(user_id).COOKIES_SERVICE_URL_NOT_TXT_LOG_MSG.format(service=service.capitalize()))
                return
            # size check (max 100KB)
            content_size = len(content or b"")
            if content_size and content_size > 100 * 1024:
                send_to_user(callback_query.message, safe_get_messages(user_id).COOKIES_FILE_TOO_LARGE_DOWNLOAD_MSG.format(service=service.capitalize(), size=content_size // 1024))
                send_to_logger(callback_query.message, safe_get_messages(user_id).COOKIES_SERVICE_FILE_TOO_LARGE_LOG_MSG.format(service=service.capitalize(), size=content_size))
                return
            # Save to user folder
            user_dir = os.path.join("users", user_id)
            create_directory(user_dir)
            cookie_filename = os.path.basename(Config.COOKIE_FILE_PATH)
            file_path = os.path.join(user_dir, cookie_filename)
            write_cookie_file(file_path, content)
            send_to_user(callback_query.message, safe_get_messages(user_id).COOKIES_FILE_DOWNLOADED_MSG.format(service=service.capitalize()))
            send_to_logger(callback_query.message, safe_get_messages(user_id).COOKIES_SERVICE_FILE_DOWNLOADED_LOG_MSG.format(service=service.capitalize(), user_id=user_id))
        else:
            # Do not leak URL in user-facing errors
            if status is not None:
                send_to_user(callback_query.message, safe_get_messages(user_id).COOKIES_SOURCE_UNAVAILABLE_MSG.format(service=service.capitalize(), status=status))
                send_to_logger(callback_query.message, safe_get_messages(user_id).COOKIES_DOWNLOAD_FAILED_LOG_MSG.format(service=service.capitalize(), status=status))
            else:
                send_to_user(callback_query.message, safe_get_messages(user_id).COOKIES_ERROR_DOWNLOADING_MSG.format(service=service.capitalize()))
                safe_err = _sanitize_error_detail(err or "", url)
                send_to_logger(callback_query.message, safe_get_messages(user_id).COOKIES_DOWNLOAD_ERROR_LOG_MSG.format(service=service.capitalize(), error=safe_err))
    except Exception as e:
        send_to_user(callback_query.message, safe_get_messages(user_id).COOKIES_ERROR_DOWNLOADING_MSG.format(service=service.capitalize()))
        send_to_logger(callback_query.message, safe_get_messages(user_id).COOKIES_DOWNLOAD_UNEXPECTED_ERROR_LOG_MSG.format(service=service.capitalize(), error_type=type(e).__name__, error=e))

# Updating The Cookie File.
def save_as_cookie_file(app, message):
    """
    Сохраняет куки, предоставленные пользователем в текстовом виде.
    
    Обрабатывает:
    - Текст в блоках кода (```)
    - Обычный текст
    - Автоматически заменяет множественные пробелы на табуляцию
    
    Args:
        app: Экземпляр приложения
        message: Сообщение с куки
    """
    user_id = str(message.chat.id)
    content = message.text[len(Config.SAVE_AS_COOKIE_COMMAND):]
    # "/save_as_cookie@BotName ..." in groups: drop the bot mention
    content = re.sub(r'^@\w+', '', content).strip()
    new_cookie = ""

    if content.startswith("```"):
        lines = content.splitlines()
        if lines[0].startswith("```"):
            if lines[-1].strip() == "```":
                lines = lines[1:-1]
            else:
                lines = lines[1:]
            new_cookie = "\n".join(lines).strip()
        else:
            new_cookie = content
    else:
        new_cookie = content

    processed_lines = []
    for line in new_cookie.splitlines():
        if "\t" not in line:
            parts = line.split()
            if (len(parts) == 7 and parts[1] in ('TRUE', 'FALSE') and parts[3] in ('TRUE', 'FALSE')):
                # Telegram clients may turn the tabs into single spaces too
                line = "\t".join(parts)
            else:
                line = re.sub(r' {2,}', '\t', line)
        processed_lines.append(line)
    final_cookie = "\n".join(processed_lines)
    # Pasted cookies often lack the "# Netscape HTTP Cookie File" header that
    # yt-dlp requires on line 1 (issue #478): add it, then validate.
    if final_cookie and not validate_cookie_bytes(final_cookie.encode("utf-8"), require_entries=False)[0]:
        final_cookie = "# Netscape HTTP Cookie File\n" + final_cookie
    if final_cookie and not validate_cookie_bytes(final_cookie.encode("utf-8"), require_entries=True)[0]:
        final_cookie = ""

    if final_cookie:
        send_to_all(message, safe_get_messages(user_id).COOKIES_USER_PROVIDED_MSG)
        user_dir = os.path.join("users", user_id)
        create_directory(user_dir)
        cookie_filename = os.path.basename(Config.COOKIE_FILE_PATH)
        file_path = os.path.join(user_dir, cookie_filename)
        write_cookie_file(file_path, final_cookie)
        # HTML-escaped and capped: a raw "&"/"<" in a value broke the HTML message,
        # and the 4000-char cut of safe_send_message could split the <code> tag
        import html as _html
        preview = final_cookie if len(final_cookie) <= 3000 else final_cookie[:3000] + "\n…"
        send_to_user(message, safe_get_messages(user_id).COOKIES_SUCCESSFULLY_UPDATED_MSG.format(final_cookie=_html.escape(preview)))
        send_to_logger(message, safe_get_messages(user_id).COOKIES_FILE_UPDATED_LOG_MSG.format(user_id=user_id))
    else:
        send_to_user(message, safe_get_messages(user_id).COOKIES_NOT_VALID_MSG)
        send_to_logger(message, safe_get_messages(user_id).COOKIES_INVALID_CONTENT_LOG_MSG.format(user_id=user_id))

def test_youtube_cookies_on_url(cookie_file_path: str, url: str, user_id: int | None = None) -> bool:
    """
    Проверяет работоспособность YouTube куки на конкретном URL пользователя.
    
    Args:
        cookie_file_path (str): Путь к файлу куки
        url (str): URL для проверки
        
    Returns:
        bool: True если куки работают на этом URL, False если нет
    """
    if not ensure_valid_cookie_file(cookie_file_path):
        # Missing, or broken and now quarantined (issue #478)
        logger.info(f"[cookies] Cookie file {cookie_file_path} is missing or invalid, skipping URL test")
        return False
    try:
        ydl_opts = {
            'quiet': True,
            'no_warnings': True,
            'skip_download': True,
            'noplaylist': True,
            # Не указываем format, чтобы избежать "Requested format is not available"
            # Нас интересует только возможность извлечь info с активными куками.
            'ignore_no_formats_error': True,
            'cookiefile': cookie_file_path,
            # player_client не форсируем: с 2026-11 YouTube отдаёт tv-клиенту с WARP-egress
            # только storyboard-форматы (sb*), из-за чего валидные куки браковались
            # ("session is not authenticated"). Реальные загрузки клиент тоже не форсируют.
            'retries': 2,
            'extractor_retries': 1,
        }
        
        # Add proxy configuration (important for Docker)
        ydl_opts = add_proxy_to_ytdl_opts(ydl_opts, url, user_id=user_id)
        # Add PO token provider for YouTube domains
        ydl_opts = add_pot_to_ytdl_opts(ydl_opts, url)
        # Add timeout for Docker network stability
        if 'socket_timeout' not in ydl_opts:
            ydl_opts['socket_timeout'] = 60
        
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
            
        # Проверяем, что получили информацию о видео
        if not info:
            logger.warning(LoggerMsg.COOKIES_YOUTUBE_TEST_FAILED_NO_INFO_LOG_MSG.format(cookie_file_path=cookie_file_path))
            return False
            
        # Проверяем наличие основных полей
        # Для YouTube Shorts duration может отсутствовать, поэтому проверяем только title
        if not info.get('title'):
            logger.warning(LoggerMsg.COOKIES_YOUTUBE_TEST_FAILED_MISSING_INFO_LOG_MSG.format(cookie_file_path=cookie_file_path))
            return False
        
        # Duration может отсутствовать для Shorts или live streams, это нормально
        duration = info.get('duration')
        if duration is not None and (duration <= 0 or duration > 86400):
            logger.warning(f"Invalid duration {duration} for cookie test, but continuing...")
            # Не возвращаем False, так как для Shorts это может быть нормально
        
        # Форматы здесь проверяем мягко: даже если их мало, это чаще проблема формата/PO,
        # а не самих кук, поэтому не считаем это падением теста.
        formats = info.get('formats', [])
        # Storyboard-only formats (sb0/sb1/... — preview thumbnails) are served
        # to completely unauthenticated clients. When they are the ONLY formats
        # returned, the session is effectively logged out / bot-flagged and the
        # download itself will fail: treat that as a failed test (observed in
        # production: "test passed - 4 formats available" where all 4 were sb0-sb3).
        _downloadable = [f for f in formats if not str(f.get('format_id', '')).startswith('sb')]
        if formats and not _downloadable:
            logger.warning(
                f"Cookie test: only storyboard formats ({[f.get('format_id') for f in formats]}) "
                f"available for {cookie_file_path} - session is not authenticated, treating as failed"
            )
            return False
        if len(formats) < 1:
            logger.warning(LoggerMsg.COOKIES_YOUTUBE_TEST_FAILED_INSUFFICIENT_FORMATS_LOG_MSG.format(formats_count=len(formats), cookie_file_path=cookie_file_path))
            # Но всё равно считаем куки рабочими, раз info извлекается.

        logger.info(LoggerMsg.COOKIES_YOUTUBE_COOKIES_WORK_LOG_MSG.format(cookie_file_path=cookie_file_path))
        return True
        
    except Exception as e:
        # Специальный кейс: ошибки формата НЕ считаем падением кук.
        emsg = str(e)
        if "Requested format is not available" in emsg or "Use --list-formats for a list of available formats" in emsg:
            logger.warning(
                f"YouTube cookie test on URL reported format error but cookies are likely fine: {emsg}. "
                f"Treating cookies as working for {cookie_file_path}."
            )
            return True
        
        logger.warning(LoggerMsg.COOKIES_YOUTUBE_TEST_FAILED_USER_URL_LOG_MSG.format(cookie_file_path=cookie_file_path, e=e))
        return False

_PLACEHOLDER_HEAD_WORDS = frozenset(
    ('youtube', 'video', 'vid', 'vdeo', 'v\u00eddeo', 'v\u00eddeos', 'yt',
     'de', 'da', 'di', 'du', 'von', 'op', 'z', 'za', 'na', 'the')
)


def _is_placeholder_video_title(title, video_id=None) -> bool:
    """yt-dlp's generic entry when YouTube returns no real metadata (deleted or removed
    test video, bot-check): the title is literally '<youtube video> #<id>' in the request
    locale and nothing else is extracted.  That proves nothing about the cookie file, so
    the test must not pass on it."""
    if not title or not video_id:
        return False
    t = str(title).strip()
    if video_id not in t:
        return False
    head = re.sub(r'[^\w\s]', ' ', t.split(video_id, 1)[0]).lower()
    words = head.split()
    return bool(words) and len(words) <= 4 and all(w in _PLACEHOLDER_HEAD_WORDS for w in words)


def test_youtube_cookies(cookie_file_path: str, user_id: int | None = None) -> bool:
    """
    Тщательно проверяет работоспособность YouTube куки.
    
    Проверяет:
    - Получение полной информации о видео (title, duration, uploader, view_count, like_count, upload_date)
    - Наличие доступных форматов для скачивания
    - Качество полученной информации (длина заголовка, разумная длительность)
    - Минимальное количество форматов (не менее 3)
    
    Returns:
        bool: True если куки работают корректно, False если нет
    """
    if not ensure_valid_cookie_file(cookie_file_path):
        # Missing, or broken and now quarantined (issue #478)
        logger.info(f"[cookies] Cookie file {cookie_file_path} is missing or invalid, skipping test")
        return False
    try:
        # Test URL - use a short YouTube video for testing
        test_url = Config.YOUTUBE_COOKIE_TEST_URL
        
        ydl_opts = {
            'quiet': True,
            'no_warnings': True,
            'skip_download': True,
            'noplaylist': True,
            # Don't specify format to avoid "Requested format is not available" errors
            # We only need to check if info can be extracted, not if formats can be processed
            'ignore_no_formats_error': True,  # Ignore format errors - we only check if info is extractable
            'cookiefile': cookie_file_path,
            # player_client не форсируем (см. комментарий в test_youtube_cookies_on_url):
            # tv-клиент с WARP-egress получает только sb*-форматы => ложный "expired"
            'retries': 3,
            'extractor_retries': 2,
        }
        
        # Add proxy configuration (important for Docker) 
        ydl_opts = add_proxy_to_ytdl_opts(ydl_opts, test_url, user_id=user_id)
        # Add PO token provider for YouTube domains
        ydl_opts = add_pot_to_ytdl_opts(ydl_opts, test_url)
        # Add timeout for Docker network stability 
        if 'socket_timeout' not in ydl_opts:
            ydl_opts['socket_timeout'] = 60
        
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(test_url, download=False)
            
        # Проверяем, что получили полную информацию о видео 
        # Для YouTube Shorts некоторые поля могут отсутствовать (duration, upload_date и т.д.)
        # Поэтому проверяем только критически важные поля 
        required_fields = ['title']  # title - обязательное поле
        optional_fields = ['duration', 'uploader', 'view_count', 'like_count', 'upload_date']  # эти поля желательны, но не обязательны
        
        if not info:
            logger.warning(LoggerMsg.COOKIES_YOUTUBE_TEST_FAILED_NO_INFO_RETURNED_LOG_MSG.format(cookie_file_path=cookie_file_path))
            return False
            
        # Проверяем наличие обязательных полей
        missing_required = [field for field in required_fields if field not in info or not info[field]]
        if missing_required:
            logger.warning(LoggerMsg.COOKIES_YOUTUBE_TEST_FAILED_MISSING_FIELDS_LOG_MSG.format(missing_fields=missing_required, cookie_file_path=cookie_file_path))
            logger.warning(LoggerMsg.COOKIES_YOUTUBE_TEST_FAILED_AVAILABLE_FIELDS_LOG_MSG.format(available_fields=list(info.keys())))
            return False
        
        # Проверяем наличие опциональных полей (для логирования)
        missing_optional = [field for field in optional_fields if field not in info or not info[field]]
        if missing_optional:
            logger.info(f"Optional fields missing (this is OK for Shorts/live streams): {missing_optional}")
            logger.info(f"Available fields: {list(info.keys())}")
            
        # Проверяем, что есть доступные форматы для скачивания
        # Note: formats might be empty if nsig extraction failed, but that's not necessarily a cookie issue
        # We check if formats exist, but don't fail if they're empty - we rely on other fields instead
        formats = info.get('formats', [])
        if not formats:
            # If no formats but we have other required fields, cookies might still be working
            # This can happen if nsig extraction fails (not a cookie issue)
            logger.warning(LoggerMsg.COOKIES_YOUTUBE_TEST_FAILED_NO_FORMATS_LOG_MSG.format(cookie_file_path=cookie_file_path))
            logger.warning(LoggerMsg.COOKIES_YOUTUBE_TEST_FAILED_INFO_KEYS_LOG_MSG.format(info_keys=list(info.keys())))
            # Don't fail immediately - check if we have enough info to consider cookies valid
            # For Shorts/live streams, duration may be missing, so check only title
            if not info.get('title'):
                return False
            # A placeholder title ('youtube video #<id>') means yt-dlp got no real metadata at
            # all (test video unavailable / bot-check): that is not a working-cookie proof
            if _is_placeholder_video_title(info.get('title', ''), info.get('id')):
                logger.warning(
                    f"Cookie test: only a placeholder title {info.get('title')!r} and no formats for "
                    f"{cookie_file_path} - no real metadata extracted, treating as failed"
                )
                return False
            # If we have basic info but no formats, it might be a format extraction issue, not cookie issue
            # Log warning but don't fail - cookies might still be valid
            logger.warning(f"Cookies test: No formats available but basic info extracted - might be format extraction issue, not cookie issue")
            # Continue to check other fields
            
        # Проверяем качество полученной информации
        title = info.get('title', '')
        if len(title) < 5:  # Заголовок должен быть достаточно длинным
            logger.warning(LoggerMsg.COOKIES_YOUTUBE_TEST_FAILED_TITLE_TOO_SHORT_LOG_MSG.format(title=title, cookie_file_path=cookie_file_path))
            logger.warning(LoggerMsg.COOKIES_YOUTUBE_TEST_FAILED_TITLE_LENGTH_LOG_MSG.format(title_length=len(title)))
            return False
            
        # Проверяем, что duration разумная (если присутствует)
        # Для Shorts и live streams duration может отсутствовать - это нормально
        duration = info.get('duration')
        if duration is not None:
            if duration <= 0 or duration > 86400:  # Больше 24 часов
                logger.warning(LoggerMsg.COOKIES_YOUTUBE_TEST_FAILED_INVALID_DURATION_LOG_MSG.format(duration=duration, cookie_file_path=cookie_file_path))
                logger.warning(LoggerMsg.COOKIES_YOUTUBE_TEST_FAILED_DURATION_SECONDS_LOG_MSG.format(duration=duration))
                return False
        else:
            logger.info("Duration not available (likely Shorts or live stream), skipping duration validation")
            
        # Проверяем количество форматов (должно быть достаточно для выбора)
        # Only check if formats exist - if they don't, we already handled that above
        # Storyboard-only (sb*) formats are served to unauthenticated clients too;
        # without a real video/audio format the session cannot download anything,
        # so the test must fail (see test_youtube_cookies_on_url).
        _downloadable_formats = [f for f in formats if not str(f.get('format_id', '')).startswith('sb')]
        if formats and not _downloadable_formats:
            logger.warning(
                f"Cookie test: only storyboard formats ({[f.get('format_id') for f in formats]}) "
                f"available for {cookie_file_path} - session is not authenticated, treating as failed"
            )
            return False
        formats = _downloadable_formats or formats
        formats_count = len(formats) if formats else 0
        if formats_count > 0 and formats_count < 3:  # Минимум 3 формата для выбора (только если форматы есть)
            logger.warning(LoggerMsg.COOKIES_YOUTUBE_TEST_FAILED_TOO_FEW_FORMATS_LOG_MSG.format(formats_count=formats_count, cookie_file_path=cookie_file_path))
            logger.warning(LoggerMsg.COOKIES_YOUTUBE_TEST_FAILED_AVAILABLE_FORMATS_LOG_MSG.format(available_formats=[f.get('format_id', 'unknown') for f in formats[:5]]))
            logger.warning(LoggerMsg.COOKIES_YOUTUBE_TEST_FAILED_ALL_FORMAT_IDS_LOG_MSG.format(all_format_ids=[f.get('format_id', 'unknown') for f in formats]))
            # If we have formats but too few, it might still be a cookie issue
            # But if we have all required fields, cookies are likely working
            if not all(field in info and info[field] for field in ['title', 'duration', 'uploader', 'view_count', 'like_count', 'upload_date']):
                return False
            # If we have all required fields, cookies are working even if formats are limited
            logger.info(f"Cookies test: Few formats ({formats_count}) but all required fields present - cookies likely valid")
            
        logger.info(LoggerMsg.COOKIES_YOUTUBE_TEST_PASSED_LOG_MSG.format(cookie_file_path=cookie_file_path, formats_count=formats_count))
        logger.info(LoggerMsg.COOKIES_YOUTUBE_TEST_TITLE_LOG_MSG.format(title=title))
        logger.info(LoggerMsg.COOKIES_YOUTUBE_TEST_DURATION_LOG_MSG.format(duration=duration))
        logger.info(LoggerMsg.COOKIES_YOUTUBE_TEST_UPLOADER_LOG_MSG.format(uploader=info.get('uploader', 'N/A')))
        logger.info(LoggerMsg.COOKIES_YOUTUBE_TEST_VIEW_COUNT_LOG_MSG.format(view_count=info.get('view_count', 'N/A')))
        logger.info(LoggerMsg.COOKIES_YOUTUBE_TEST_UPLOAD_DATE_LOG_MSG.format(upload_date=info.get('upload_date', 'N/A')))
        logger.info(LoggerMsg.COOKIES_YOUTUBE_TEST_LIKE_COUNT_LOG_MSG.format(like_count=info.get('like_count', 'N/A')))
        if formats:
            logger.info(LoggerMsg.COOKIES_YOUTUBE_TEST_FORMAT_IDS_LOG_MSG.format(format_ids=[f.get('format_id', 'unknown') for f in formats[:10]]))
        else:
            logger.info("Cookies test: No formats available but all required fields present - cookies are valid")
        return True
            
    except yt_dlp.utils.DownloadError as e:
        error_text = str(e).lower()
        
        # Check for specific YouTube errors that are not cookie-related
        if any(keyword in error_text for keyword in [
            'video is private', 'private video', 'members only', 'premium content'
        ]):
            # These are content availability issues, not cookie issues
            logger.info(LoggerMsg.COOKIES_YOUTUBE_TEST_UNAVAILABLE_LOG_MSG.format(e=e))
            return False
        elif any(keyword in error_text for keyword in [
            'sign in', 'login required', 'age restricted', 'cookies', 
            'authentication', 'unable to extract'
        ]):
            logger.warning(LoggerMsg.COOKIES_YOUTUBE_TEST_AUTH_ERROR_LOG_MSG.format(e=e))
            return False
        elif 'format not found' in error_text or 'no formats found' in error_text or 'requested format is not available' in error_text:
            # Format errors might be due to nsig extraction issues, not necessarily cookie issues
            # Try to extract info without format selection to verify cookies
            logger.warning(f"Format error detected (might be nsig issue, not cookie issue): {e}")
            # Try again without format selection
            try:
                ydl_opts_no_format = {
                    'quiet': True,
                    'no_warnings': True,
                    'skip_download': True,
                    'noplaylist': True,
                    'ignore_no_formats_error': True,
                    'cookiefile': cookie_file_path,
                    # player_client не форсируем (см. test_youtube_cookies_on_url)
                    'retries': 2,
                    'extractor_retries': 1,
                    'socket_timeout': 60,
                }
                ydl_opts_no_format = add_pot_to_ytdl_opts(ydl_opts_no_format, test_url)
                with yt_dlp.YoutubeDL(ydl_opts_no_format) as ydl:
                    info_retry = ydl.extract_info(test_url, download=False)
                # Check if we can get basic info
                if info_retry and info_retry.get('title') and info_retry.get('duration'):
                    logger.info(f"Cookies test: Format error but basic info extractable - cookies are valid")
                    return True
                else:
                    logger.warning(LoggerMsg.COOKIES_YOUTUBE_TEST_AUTH_ERROR_LOG_MSG.format(e=e))
                    return False
            except Exception as retry_e:
                logger.warning(LoggerMsg.COOKIES_YOUTUBE_TEST_AUTH_ERROR_LOG_MSG.format(e=retry_e))
                return False
        else:
            # Other errors may not be related to cookies
            logger.warning(LoggerMsg.COOKIES_YOUTUBE_TEST_OTHER_ERROR_LOG_MSG.format(e=e))
            return False
            
    except Exception as e:
        logger.error(LoggerMsg.COOKIES_YOUTUBE_TEST_EXCEPTION_LOG_MSG.format(e=e))
        logger.error(LoggerMsg.COOKIES_YOUTUBE_TEST_EXCEPTION_TYPE_LOG_MSG.format(exception_type=type(e).__name__))
        return False

def get_youtube_cookie_urls() -> list:
    """
    Возвращает список URL для YouTube куки в порядке приоритета.
    
    Проверяет:
    - Основной YOUTUBE_COOKIE_URL
    - Пронумерованные YOUTUBE_COOKIE_URL_1, YOUTUBE_COOKIE_URL_2, etc.
    
    Returns:
        list: Список URL для скачивания куки
    """
    urls = []
    
    # Check the main URLs in order of priority
    if hasattr(Config, 'YOUTUBE_COOKIE_URL') and Config.YOUTUBE_COOKIE_URL:
        urls.append(Config.YOUTUBE_COOKIE_URL)
    
    # Add numbered URLs
    for i in range(1, 10):  # Support up to 9 URLs
        url_attr = f'YOUTUBE_COOKIE_URL_{i}'
        if hasattr(Config, url_attr):
            url_value = getattr(Config, url_attr)
            if url_value:
                urls.append(url_value)
    
    return urls

def download_and_validate_youtube_cookies(app, message, selected_index: int | None = None, user_id: int = None) -> bool:
    """
    Скачивает и проверяет YouTube куки из всех доступных источников.
    
    Процесс:
    1. Проверяет лимит попыток перебора куки для пользователя
    2. Скачивает куки из каждого источника по очереди
    3. Тщательно проверяет их работоспособность через test_youtube_cookies()
    4. Сохраняет только рабочие куки
    5. Если ни один источник не работает, сообщает об ошибке
    
    Args:
        app: Экземпляр приложения
        message: Сообщение команды или callback_query
    
    Returns:
        bool: True если найдены рабочие куки, False если нет
    """
    # Handle both message and callback_query objects
    if hasattr(message, 'chat') and hasattr(message.chat, 'id'):
        user_id = str(message.chat.id)
    elif hasattr(message, 'from_user') and hasattr(message.from_user, 'id'):
        user_id = str(message.from_user.id)
    else:
        logger.error(LoggerMsg.COOKIES_CANNOT_DETERMINE_USER_ID_LOG_MSG)
        return False
    
    # Проверяем лимит попыток перебора YouTube куки
    if not check_youtube_cookie_retry_limit(int(user_id)):
        # Создаем функцию для отправки сообщения о превышении лимита
        def send_limit_message():
            from CONFIG.limits import LimitsConfig
            try:
                # Получаем сообщение и форматируем его
                messages = safe_get_messages(user_id)
                limit_value = LimitsConfig.YOUTUBE_COOKIE_RETRY_LIMIT_PER_HOUR
                
                # Проверяем, что сообщение существует
                if hasattr(messages, 'COOKIES_YOUTUBE_RETRY_LIMIT_EXCEEDED_MSG'):
                    limit_message = messages.COOKIES_YOUTUBE_RETRY_LIMIT_EXCEEDED_MSG.format(limit=limit_value)
                else:
                    # Fallback если сообщение не найдено
                    limit_message = f"⚠️ YouTube cookie retry limit exceeded!\n\n🔢 Maximum: {limit_value} attempts per hour\n⏰ Please try again later"
                
                # Логируем для отладки
                logger.info(f"Sending limit message to user {user_id}")
                logger.info(f"Limit value: {limit_value}")
                logger.info(f"Raw message: {messages.COOKIES_YOUTUBE_RETRY_LIMIT_EXCEEDED_MSG if hasattr(messages, 'COOKIES_YOUTUBE_RETRY_LIMIT_EXCEEDED_MSG') else 'NOT FOUND'}")
                logger.info(f"Formatted message: {limit_message}")
                
                if hasattr(message, 'chat') and hasattr(message.chat, 'id'):
                    from HELPERS.logger import send_to_user
                    send_to_user(message, limit_message)
                elif hasattr(message, 'from_user') and hasattr(message.from_user, 'id'):
                    from HELPERS.safe_messeger import safe_send_message
                    from pyrogram import enums
                    safe_send_message(message.from_user.id, limit_message, parse_mode=enums.ParseMode.HTML)
                else:
                    from HELPERS.safe_messeger import safe_send_message
                    from pyrogram import enums
                    safe_send_message(user_id, limit_message, parse_mode=enums.ParseMode.HTML)
            except Exception as e:
                logger.error(f"Error sending retry limit message: {e}")
                # Fallback сообщение без форматирования
                try:
                    fallback_message = f"⚠️ YouTube cookie retry limit exceeded!\n\n🔢 Maximum: {LimitsConfig.YOUTUBE_COOKIE_RETRY_LIMIT_PER_HOUR} attempts per hour\n⏰ Please try again later"
                    if hasattr(message, 'chat') and hasattr(message.chat, 'id'):
                        from HELPERS.logger import send_to_user
                        send_to_user(message, fallback_message)
                    elif hasattr(message, 'from_user') and hasattr(message.from_user, 'id'):
                        from HELPERS.safe_messeger import safe_send_message
                        from pyrogram import enums
                        safe_send_message(message.from_user.id, fallback_message, parse_mode=enums.ParseMode.HTML)
                    else:
                        from HELPERS.safe_messeger import safe_send_message
                        from pyrogram import enums
                        safe_send_message(user_id, fallback_message, parse_mode=enums.ParseMode.HTML)
                except Exception as e2:
                    logger.error(f"Error sending fallback limit message: {e2}")
        
        send_limit_message()
        logger.warning(f"YouTube cookie retry limit exceeded for user {user_id}")
        return False
    
    # Записываем попытку перебора куки
    record_youtube_cookie_retry_attempt(int(user_id))
    
    # Create a helper function to send messages safely
    def safe_send_to_user(msg):
        try:
            if hasattr(message, 'chat') and hasattr(message.chat, 'id'):
                # It's a Message object
                from HELPERS.logger import send_to_user
                send_to_user(message, msg)
            elif hasattr(message, 'from_user') and hasattr(message.from_user, 'id'):
                # It's a CallbackQuery object
                from HELPERS.safe_messeger import safe_send_message
                from pyrogram import enums
                safe_send_message(message.from_user.id, msg, parse_mode=enums.ParseMode.HTML)
            else:
                # Fallback - try to get user_id and send directly
                from HELPERS.safe_messeger import safe_send_message
                from pyrogram import enums
                safe_send_message(user_id, msg, parse_mode=enums.ParseMode.HTML)
        except Exception as e:
            logger.error(LoggerMsg.COOKIES_ERROR_SENDING_MESSAGE_LOG_MSG.format(e=e))
            # Try direct send as last resort
            try:
                from HELPERS.safe_messeger import safe_send_message
                from pyrogram import enums
                safe_send_message(user_id, msg, parse_mode=enums.ParseMode.HTML)
            except Exception as e2:
                logger.error(LoggerMsg.COOKIES_FINAL_FALLBACK_SEND_FAILED_LOG_MSG.format(e2=e2))
    
    cookie_urls = get_youtube_cookie_urls()
    
    if not cookie_urls:
        safe_send_to_user(safe_get_messages(user_id).COOKIES_YOUTUBE_SOURCES_NOT_CONFIGURED_MSG)
        # Safe logging
        try:
            if hasattr(message, 'chat') and hasattr(message.chat, 'id'):
                send_to_logger(message, safe_get_messages(user_id).COOKIES_YOUTUBE_URLS_EMPTY_LOG_MSG.format(user_id=user_id))
            else:
                logger.error(LoggerMsg.COOKIES_YOUTUBE_URLS_EMPTY_LOG_MSG.format(user_id=user_id))
        except Exception as e:
            logger.error(LoggerMsg.COOKIES_ERROR_LOGGING_LOG_MSG.format(e=e))
        return False
    
    # Create user folder
    user_dir = os.path.join("users", user_id)
    create_directory(user_dir)
    cookie_filename = os.path.basename(Config.COOKIE_FILE_PATH)
    cookie_file_path = os.path.join(user_dir, cookie_filename)
    
    # Send initial message and store message ID for updates
    initial_msg = None
    try:
        if hasattr(message, 'chat') and hasattr(message.chat, 'id'):
            # It's a Message object - send initial message
            from HELPERS.logger import send_to_user
            initial_msg = send_to_user(message, safe_get_messages(user_id).COOKIES_DOWNLOADING_YOUTUBE_MSG.format(attempt=1, total=len(cookie_urls)))
        elif hasattr(message, 'from_user') and hasattr(message.from_user, 'id'):
            # It's a CallbackQuery object - send initial message
            from HELPERS.safe_messeger import safe_send_message
            from pyrogram import enums
            initial_msg = safe_send_message(message.from_user.id, safe_get_messages(user_id).COOKIES_DOWNLOADING_YOUTUBE_MSG.format(attempt=1, total=len(cookie_urls)), parse_mode=enums.ParseMode.HTML)
        else:
            # Fallback - send directly
            from HELPERS.safe_messeger import safe_send_message
            from pyrogram import enums
            initial_msg = safe_send_message(user_id, safe_get_messages(user_id).COOKIES_DOWNLOADING_YOUTUBE_MSG.format(attempt=1, total=len(cookie_urls)), parse_mode=enums.ParseMode.HTML)
    except Exception as e:
        logger.error(LoggerMsg.COOKIES_ERROR_SENDING_INITIAL_MESSAGE_LOG_MSG.format(e=e))
    
    # Helper function to update the message (avoid MESSAGE_NOT_MODIFIED)
    _last_update_text = { 'text': None }
    def update_message(new_text, user_id_param=None):
        try:
            if new_text == _last_update_text['text']:
                return
            if initial_msg and hasattr(initial_msg, 'id'):
                if hasattr(message, 'chat') and hasattr(message.chat, 'id'):
                    app.edit_message_text(message.chat.id, initial_msg.id, new_text, parse_mode=enums.ParseMode.HTML)
                elif hasattr(message, 'from_user') and hasattr(message.from_user, 'id'):
                    app.edit_message_text(message.from_user.id, initial_msg.id, new_text, parse_mode=enums.ParseMode.HTML)
                else:
                    app.edit_message_text(user_id_param or user_id, initial_msg.id, new_text, parse_mode=enums.ParseMode.HTML)
                _last_update_text['text'] = new_text
        except Exception as e:
            if "MESSAGE_NOT_MODIFIED" in str(e):
                return
            logger.error(LoggerMsg.COOKIES_ERROR_UPDATING_MESSAGE_LOG_MSG.format(e=e))
    
    # Determine the order of attempts - only use unchecked sources
    unchecked_indices = get_unchecked_cookie_sources(int(user_id), cookie_urls)
    if not unchecked_indices:
        update_message(safe_get_messages(user_id).COOKIES_ALL_EXPIRED_MSG, user_id)
        logger.warning(f"All cookie sources have been checked for user {user_id}, no more sources to try")
        # Сбрасываем кэш проверенных источников для этого пользователя
        reset_checked_cookie_sources(int(user_id))
        logger.info(f"Reset checked cookie sources for user {user_id} to allow retry in future")
        return False
    
    global _yt_round_robin_index
    if selected_index is not None:
        # Use a specific 1-based index
        if 1 <= selected_index <= len(cookie_urls):
            if (selected_index - 1) in unchecked_indices:
                indices = [selected_index - 1]
            else:
                update_message(safe_get_messages(user_id).COOKIES_INVALID_YOUTUBE_INDEX_MSG.format(selected_index=selected_index, total_urls=len(cookie_urls)), user_id)
                return False
        else:
            update_message(safe_get_messages(user_id).COOKIES_INVALID_YOUTUBE_INDEX_MSG.format(selected_index=selected_index, total_urls=len(cookie_urls)), user_id)
            return False
    else:
        indices = unchecked_indices.copy()
        order = getattr(Config, 'YOUTUBE_COOKIE_ORDER', 'round_robin')
        if not order:
            order = 'round_robin'
        logger.info(LoggerMsg.COOKIES_YOUTUBE_COOKIE_ORDER_MODE_LOG_MSG.format(order=order))
        if order == 'random':
            random.shuffle(indices)
        else:
            # round_robin: rotate starting position
            if len(indices) > 0:
                start = _yt_round_robin_index % len(indices)
                indices = indices[start:] + indices[:start]
                # advance pointer for next call
                _yt_round_robin_index = (start + 1) % len(indices)
        logger.info(LoggerMsg.COOKIES_YOUTUBE_COOKIE_INDICES_ORDER_LOG_MSG.format(indices=[i+1 for i in indices]))

    # Iterate over chosen order
    for attempt_number, idx in enumerate(indices, 1):
        url = cookie_urls[idx]
        try:
            # Update message about the current attempt
            update_message(safe_get_messages(user_id).COOKIES_DOWNLOADING_CHECKING_MSG.format(attempt=attempt_number, total=len(indices)), user_id)
            
            # Отмечаем источник как проверенный
            mark_cookie_source_checked(int(user_id), idx)
            
            # Download cookies
            ok, status, content, err = _download_content(url, timeout=30, user_id=user_id)
            if not ok:
                logger.warning(LoggerMsg.COOKIES_YOUTUBE_DOWNLOAD_FAILED_LOG_MSG.format(url_index=idx + 1, status=status, error=err))
                continue
            
            # Check the format and size
            if not url.lower().endswith('.txt'):
                logger.warning(LoggerMsg.COOKIES_YOUTUBE_URL_NOT_TXT_LOG_MSG.format(url_index=idx + 1))
                continue
                
            content_size = len(content or b"")
            if content_size and content_size > 100 * 1024:
                logger.warning(LoggerMsg.COOKIES_YOUTUBE_FILE_TOO_LARGE_LOG_MSG.format(url_index=idx + 1, file_size=content_size))
                continue
            
            # Save cookies to a temporary file
            write_cookie_file(cookie_file_path, content)
            
            # Update message about testing
            update_message(safe_get_messages(user_id).COOKIES_DOWNLOADING_TESTING_MSG.format(attempt=attempt_number, total=len(indices)), user_id)
            
            # Check the functionality of cookies
            if test_youtube_cookies(cookie_file_path, user_id=user_id):
                update_message(safe_get_messages(user_id).COOKIES_SUCCESS_VALIDATED_MSG.format(source=idx + 1, total=len(cookie_urls)), user_id)
                # Safe logging
                try:
                    if hasattr(message, 'chat') and hasattr(message.chat, 'id'):
                        send_to_logger(message, safe_get_messages(user_id).COOKIES_YOUTUBE_DOWNLOADED_VALIDATED_LOG_MSG.format(user_id=user_id, source=idx + 1))
                    else:
                        logger.info(LoggerMsg.COOKIES_YOUTUBE_DOWNLOADED_VALIDATED_LOG_MSG.format(user_id=user_id, source=idx + 1))
                except Exception as e:
                    logger.error(LoggerMsg.COOKIES_ERROR_LOGGING_LOG_MSG.format(e=e))
                return True
            else:
                logger.warning(LoggerMsg.COOKIES_YOUTUBE_FROM_SOURCE_FAILED_VALIDATION_LOG_MSG.format(source_index=idx + 1))
                # Remove non-working cookies
                if os.path.exists(cookie_file_path):
                    os.remove(cookie_file_path)
                    
        except Exception as e:
            logger.error(LoggerMsg.COOKIES_YOUTUBE_DOWNLOAD_EXCEPTION_LOG_MSG.format(e=e))
            # Remove the file in case of an error
            if os.path.exists(cookie_file_path):
                os.remove(cookie_file_path)
            continue
    
    # If no source worked
    update_message(safe_get_messages(user_id).COOKIES_ALL_EXPIRED_MSG, user_id)
    # Safe logging
    try:
        if hasattr(message, 'chat') and hasattr(message.chat, 'id'):
            send_to_logger(message, safe_get_messages(user_id).COOKIES_YOUTUBE_ALL_FAILED_LOG_MSG.format(user_id=user_id))
        else:
            logger.error(LoggerMsg.COOKIES_YOUTUBE_ALL_SOURCES_FAILED_LOG_MSG.format(user_id=user_id))
    except Exception as e:
        logger.error(LoggerMsg.COOKIES_YOUTUBE_ALL_SOURCES_FAILED_ERROR_LOG_MSG.format(e=e))
    return False

def ensure_working_youtube_cookies(user_id: int) -> bool:
    """
    Обеспечивает наличие рабочих YouTube куки для пользователя.
    
    Процесс:
    1. Проверяет лимит попыток перебора куки для пользователя
    2. Проверяет кеш результатов и активные задачи
    3. Проверяет существующие куки пользователя
    4. Если не работают - скачивает новые из всех источников
    5. Если ни один источник не работает - удаляет куки и возвращает False
    
    Args:
        user_id (int): ID пользователя
        
    Returns:
        bool: True если есть рабочие куки, False если нет
    """
    global _youtube_cookie_cache
    
    from CONFIG.limits import LimitsConfig
    
    # Проверяем лимит попыток перебора YouTube куки
    if not check_youtube_cookie_retry_limit(user_id):
        logger.warning(f"YouTube cookie retry limit exceeded for user {user_id}")
        return False
    
    # Очищаем истекшие задачи перед проверкой
    cleanup_expired_tasks()
    
    # Check cache first
    current_time = time.time()
    if user_id in _youtube_cookie_cache:
        cache_entry = _youtube_cookie_cache[user_id]
        
        # Проверяем, не истек ли максимальный срок жизни кэша
        if current_time - cache_entry['timestamp'] > LimitsConfig.COOKIE_CACHE_MAX_LIFETIME:
            logger.warning(f"Forcefully deactivating expired YouTube cookie cache for user {user_id}")
            del _youtube_cookie_cache[user_id]
        elif current_time - cache_entry['timestamp'] < LimitsConfig.COOKIE_CACHE_DURATION:
            # Проверяем, не активна ли уже задача для этого пользователя
            if not cache_entry.get('active', False):
                # Check if cookie file still exists and hasn't changed
                if ensure_valid_cookie_file(cache_entry['cookie_path']):
                    logger.info(LoggerMsg.COOKIES_YOUTUBE_CACHE_VALID_LOG_MSG.format(user_id=user_id, cache_duration=LimitsConfig.COOKIE_CACHE_DURATION))
                    return cache_entry['result']
                else:
                    # Cookie file was deleted, remove from cache
                    del _youtube_cookie_cache[user_id]
            else:
                logger.info(f"Cookie validation task is already active for user {user_id}")
                return False
    
    # Начинаем новую задачу проверки куки
    task_id = start_cookie_task(user_id, Config.YOUTUBE_COOKIE_TEST_URL, 'youtube')
    
    try:
        logger.info(LoggerMsg.COOKIES_YOUTUBE_STARTING_ENSURE_LOG_MSG.format(user_id=user_id))
        user_dir = os.path.join("users", str(user_id))
        create_directory(user_dir)
        cookie_filename = os.path.basename(Config.COOKIE_FILE_PATH)
        cookie_file_path = os.path.join(user_dir, cookie_filename)
        
        # Проверяем существующие куки
        if os.path.exists(cookie_file_path):
            logger.info(LoggerMsg.COOKIES_YOUTUBE_CHECKING_EXISTING_LOG_MSG.format(user_id=user_id))
            if test_youtube_cookies(cookie_file_path, user_id=user_id):
                logger.info(LoggerMsg.COOKIES_YOUTUBE_EXISTING_WORKING_LOG_MSG.format(user_id=user_id))
                logger.info(LoggerMsg.COOKIES_YOUTUBE_FINISHED_EXISTING_WORKING_LOG_MSG.format(user_id=user_id))
                # Завершаем задачу успешно
                finish_cookie_task(task_id, True, cookie_file_path)
                return True
            else:
                logger.warning(LoggerMsg.COOKIES_YOUTUBE_EXISTING_FAILED_LOG_MSG.format(user_id=user_id))
    
        # Если куки нет или не работают, пробуем скачать новые
        cookie_urls = get_youtube_cookie_urls()
        if not cookie_urls:
            logger.warning(LoggerMsg.COOKIES_YOUTUBE_NO_SOURCES_CONFIGURED_LOG_MSG.format(user_id=user_id))
            # Удаляем нерабочие куки
            if os.path.exists(cookie_file_path):
                os.remove(cookie_file_path)
            # Завершаем задачу неуспешно
            finish_cookie_task(task_id, False, cookie_file_path)
            return False
    
        # Получаем только непроверенные источники для этого пользователя
        unchecked_indices = get_unchecked_cookie_sources(user_id, cookie_urls)
        if not unchecked_indices:
            logger.warning(f"All cookie sources have been checked for user {user_id}, no more sources to try")
            # Сбрасываем кэш проверенных источников для этого пользователя
            reset_checked_cookie_sources(user_id)
            logger.info(f"Reset checked cookie sources for user {user_id} to allow retry in future")
            # Удаляем нерабочие куки
            if os.path.exists(cookie_file_path):
                os.remove(cookie_file_path)
            # Завершаем задачу неуспешно
            finish_cookie_task(task_id, False, cookie_file_path)
            return False
        
        logger.info(LoggerMsg.COOKIES_YOUTUBE_ATTEMPTING_DOWNLOAD_LOG_MSG.format(user_id=user_id, sources_count=len(unchecked_indices)))
        
        # Записываем попытку перебора куки только если начинаем скачивание новых
        record_youtube_cookie_retry_attempt(user_id)
        
        for i, idx in enumerate(unchecked_indices, 1):
            url = cookie_urls[idx]
            try:
                logger.info(LoggerMsg.COOKIES_YOUTUBE_TRYING_SOURCE_LOG_MSG.format(source_index=idx + 1, total_sources=len(cookie_urls), user_id=user_id))
                
                # Отмечаем источник как проверенный
                mark_cookie_source_checked(user_id, idx)
                
                # Скачиваем куки
                ok, status, content, err = _download_content(url, timeout=30, user_id=user_id)
                if not ok:
                    logger.warning(LoggerMsg.COOKIES_YOUTUBE_DOWNLOAD_FAILED_LOG_MSG.format(url_index=idx + 1, status=status, error=err))
                    continue
                
                # Проверяем формат и размер
                if not url.lower().endswith('.txt'):
                    logger.warning(LoggerMsg.COOKIES_YOUTUBE_URL_NOT_TXT_LOG_MSG.format(url_index=idx + 1))
                    continue
                    
                content_size = len(content or b"")
                if content_size and content_size > 100 * 1024:
                    logger.warning(LoggerMsg.COOKIES_YOUTUBE_FILE_TOO_LARGE_LOG_MSG.format(url_index=idx + 1, file_size=content_size))
                    continue
                
                # Сохраняем куки
                write_cookie_file(cookie_file_path, content)
                
                # Проверяем работоспособность
                if test_youtube_cookies(cookie_file_path, user_id=user_id):
                    logger.info(LoggerMsg.COOKIES_YOUTUBE_SOURCE_WORKING_LOG_MSG.format(source_index=idx + 1, user_id=user_id))
                    logger.info(LoggerMsg.COOKIES_YOUTUBE_FINISHED_WORKING_FOUND_LOG_MSG.format(user_id=user_id, source_index=idx + 1))
                    # Завершаем задачу успешно
                    finish_cookie_task(task_id, True, cookie_file_path)
                    return True
                else:
                    logger.warning(LoggerMsg.COOKIES_YOUTUBE_SOURCE_FAILED_VALIDATION_LOG_MSG.format(source_index=idx + 1, user_id=user_id))
                    # Удаляем нерабочие куки
                    if os.path.exists(cookie_file_path):
                        os.remove(cookie_file_path)
                        
            except Exception as e:
                logger.error(LoggerMsg.COOKIES_YOUTUBE_PROCESSING_ERROR_LOG_MSG.format(source_index=idx + 1, user_id=user_id, e=e))
                # Удаляем файл в случае ошибки
                if os.path.exists(cookie_file_path):
                    os.remove(cookie_file_path)
                continue
    
        # Если ни один источник не сработал
        logger.warning(LoggerMsg.COOKIES_YOUTUBE_ALL_SOURCES_FAILED_REMOVING_LOG_MSG.format(user_id=user_id))
        if os.path.exists(cookie_file_path):
            os.remove(cookie_file_path)
        logger.info(LoggerMsg.COOKIES_YOUTUBE_FINISHED_NO_WORKING_LOG_MSG.format(user_id=user_id))
        # Завершаем задачу неуспешно
        finish_cookie_task(task_id, False, cookie_file_path)
        return False
        
    except Exception as e:
        logger.error(LoggerMsg.COOKIES_YOUTUBE_ALL_SOURCES_FAILED_ERROR_LOG_MSG.format(e=e))
        # Завершаем задачу неуспешно при ошибке
        finish_cookie_task(task_id, False)
        return False

def is_youtube_cookie_error(error_message: str) -> bool:
    """
    Определяет, связана ли ошибка скачивания с проблемами куков YouTube.
    
    Args:
        error_message (str): Сообщение об ошибке от yt-dlp
        
    Returns:
        bool: True если ошибка связана с куками, False если нет
    """
    error_lower = error_message.lower()
    
    # Проверяем на ошибки недоступности контента, которые МОГУТ быть связаны с куками
    # "Video unavailable" может быть из-за невалидных cookies, поэтому пробуем перебор
    content_unavailable_keywords = [
        'video is private', 'private video', 'members only', 'premium content',
        'this video is not available', 'copyright', 'dmca'
    ]
    
    if any(keyword in error_lower for keyword in content_unavailable_keywords):
        return False  # Это точно не ошибка куков
    
    # "Video unavailable" и "content isn't available" МОГУТ быть из-за невалидных cookies
    # Поэтому НЕ исключаем их из перебора cookies
    
    # Ключевые слова, указывающие на проблемы с куками/авторизацией
    cookie_related_keywords = [
        'sign in', 'login required', 'age restricted', 'cookies', 
        'authentication', 'format not found', 'no formats found', 'unable to extract', 
        'http error 403', 'http error 401', 'forbidden', 'unauthorized', 'access denied',
        'subscription required'
    ]
    
    return any(keyword in error_lower for keyword in cookie_related_keywords)

def is_youtube_geo_error(error_message: str) -> bool:
    """
    Определяет, связана ли ошибка скачивания с региональными ограничениями YouTube.
    
    Args:
        error_message (str): Сообщение об ошибке от yt-dlp
        
    Returns:
        bool: True если ошибка связана с региональными ограничениями, False если нет
    """
    error_lower = error_message.lower()
    
    # Ключевые слова, указывающие на региональные ограничения
    geo_related_keywords = [
        'region blocked', 'geo-blocked', 'country restricted', 'not available in your country',
        'this video is not available in your country', 'video unavailable in your region',
        'blocked in your region', 'geographic restriction', 'location restricted',
        'not available in this region', 'country not supported', 'regional restriction',
        'blocked it in your country', 'blocked in your country on copyright grounds',
        'has not made this video available', 'not made this video available',
        'this video is available in', 'available in'
    ]
    
    return any(keyword in error_lower for keyword in geo_related_keywords)

def _get_proxy_cache_key(user_id: int, url: str) -> tuple:
    """Build cache key for proxy success cache."""
    return (user_id, url)


def retry_download_with_proxy(user_id: int, url: str, download_func, *args, error_message: str = None, **kwargs):
    """
    Повторяет скачивание через прокси при региональных ошибках.
    Использует прокси из TXT/proxy.txt файла, если он существует и не пустой.
    
    Args:
        user_id (int): ID пользователя
        url (str): URL для скачивания
        download_func: Функция скачивания для повторного вызова
        error_message (str): Сообщение об ошибке от yt-dlp
        *args, **kwargs: Аргументы для функции скачивания
        
    Returns:
        Результат успешного скачивания или None если все попытки неудачны
    """
    from URL_PARSERS.youtube import is_youtube_url
    from CONFIG.limits import LimitsConfig
    import time
    
    # Проверяем только для YouTube URL
    if not is_youtube_url(url):
        return None
    
    logger.info(LoggerMsg.COOKIES_YOUTUBE_RETRY_PROXY_LOG_MSG.format(user_id=user_id))
    
    # Пробуем использовать прокси из файла TXT/proxy.txt
    try:
        from HELPERS.proxy_file_helper import (
            parse_proxy_file,
            extract_available_countries,
            find_matching_proxies,
            get_all_proxies_from_file,
            test_proxy_url,
        )
        from HELPERS.proxy_helper import PROXY_TEST_TIMEOUT
        
        proxy_file_path = "TXT/proxy.txt"
        proxies_from_file = parse_proxy_file(proxy_file_path)
        
        if proxies_from_file:
            logger.info(f"Found {len(proxies_from_file)} proxies in {proxy_file_path}")
            
            # Пытаемся извлечь список доступных стран из ошибки
            available_countries = None
            if error_message:
                available_countries = extract_available_countries(error_message)
            
            proxies_to_try = []
            
            if available_countries:
                # Если есть список доступных стран, ищем совпадения
                logger.info(f"Extracted available countries from error: {available_countries[:10]}...")  # Log first 10
                matching_proxies = find_matching_proxies(available_countries, proxies_from_file)
                
                if matching_proxies:
                    logger.info(f"Found {len(matching_proxies)} matching proxies for available countries")
                    # Группируем по стране и внутри каждой страны случайно перемешиваем прокси,
                    # а сами страны перебираем в алфавитном порядке.
                    country_groups = {}
                    for p in matching_proxies:
                        country_groups.setdefault(p['country'], []).append(p)
                    for group in country_groups.values():
                        random.shuffle(group)
                    # Применяем лимиты на количество прокси:
                    # - не более MAX_PROXIES_PER_COUNTRY на страну
                    # - не более MAX_PROXIES_PER_TASK суммарно по всем странам
                    max_per_country = getattr(LimitsConfig, "MAX_PROXIES_PER_COUNTRY", 3)
                    max_total = getattr(LimitsConfig, "MAX_PROXIES_PER_TASK", 10)
                    proxies_to_try = []
                    # Перебираем страны в случайном порядке, чтобы при общем лимите
                    # MAX_PROXIES_PER_TASK не зацикливаться только на первых по алфавиту
                    country_list = list(country_groups.keys())
                    random.shuffle(country_list)
                    for country_name in country_list:
                        group = country_groups[country_name][:max_per_country]
                        for p in group:
                            proxies_to_try.append(p)
                            if len(proxies_to_try) >= max_total:
                                break
                        if len(proxies_to_try) >= max_total:
                            break
                else:
                    # Если нет подходящих прокси для указанных стран, не пробуем все прокси
                    logger.warning(f"No matching proxies found for available countries: {available_countries[:5]}...")
                    logger.warning("Will not try other proxies - only matching proxies are used")
                    proxies_to_try = []  # Не пробуем прокси, если нет подходящих
            else:
                # В режиме АВТО (без выбранной страны) не перебираем все прокси — только по списку стран из ошибки
                from COMMANDS.proxy_cmd import get_user_selected_country
                if get_user_selected_country(user_id) is None:
                    logger.info("AUTO mode: no country list in error, will not try all proxies (only matching countries from YouTube error)")
                    proxies_to_try = []
                else:
                    logger.info("No available countries list found in error, will try all proxies sequentially")
                    proxies_to_try = get_all_proxies_from_file(proxy_file_path)

            # Если ранее уже находили рабочий прокси для этого (user_id, url) – пробуем его первым
            cache_key = _get_proxy_cache_key(user_id, url)
            cached = _proxy_success_cache.get(cache_key)
            if cached:
                cached_url = cached.get('proxy_url')
                if cached_url:
                    # Проверяем, что этот прокси всё ещё есть в списке и живой
                    if any(p['proxy_url'] == cached_url for p in proxies_to_try) and test_proxy_url(cached_url, timeout=PROXY_TEST_TIMEOUT):
                        logger.info(f"Using cached successful proxy first for user {user_id}: {cached_url}")
                        proxies_to_try = [p for p in proxies_to_try if p['proxy_url'] == cached_url] + \
                                         [p for p in proxies_to_try if p['proxy_url'] != cached_url]
            
            # В рамках одной задачи каждый прокси пробуем только один раз (не повторяем уже неуспешные)
            task_key = (user_id, url)
            failed_for_task = _proxy_failed_for_task.setdefault(task_key, set())
            proxies_to_try = [p for p in proxies_to_try if p['proxy_url'] not in failed_for_task]
            if not proxies_to_try:
                logger.info(f"All proxies for this task were already tried and failed ({len(failed_for_task)}), skipping")
                _proxy_failed_for_task.pop(task_key, None)
                return None
            
            # Предрасчёт количества прокси по странам для корректного счётчика (N/M) внутри одной страны
            country_totals = {}
            for p in proxies_to_try:
                c = p['country']
                country_totals[c] = country_totals.get(c, 0) + 1
            country_indices = {}
            
            # Пробуем каждый прокси по очереди
            total_proxies = len(proxies_to_try)
            for i, proxy_info in enumerate(proxies_to_try):
                proxy_url = proxy_info['proxy_url']
                proxy_country = proxy_info['country']
                proxy_type = proxy_info['type']
                if not test_proxy_url(proxy_url, timeout=PROXY_TEST_TIMEOUT):
                    logger.warning(f"Skipping proxy (unreachable): {proxy_country} ({proxy_type})")
                    failed_for_task.add(proxy_url)
                    continue
                # Сообщение пользователю: пробуем прокси такой-то страны (без технических деталей)
                try:
                    messages = safe_get_messages(user_id)
                    msg_template = getattr(messages, 'PROXY_TRYING_COUNTRY_MSG', None)
                    if msg_template:
                        # Номер прокси внутри текущей страны и общее количество прокси этой страны
                        country_indices[proxy_country] = country_indices.get(proxy_country, 0) + 1
                        current_in_country = country_indices[proxy_country]
                        total_in_country = country_totals.get(proxy_country, total_proxies)
                        safe_send_message(
                            user_id,
                            msg_template.format(country=proxy_country, current=current_in_country, total=total_in_country),
                        )
                except Exception as notify_e:
                    logger.debug("Could not send proxy progress to user: %s", notify_e)
                # Avoid logging proxy URLs (even redacted) to reduce risk of credential leakage.
                logger.info(f"Trying proxy {i+1}/{len(proxies_to_try)}: {proxy_country} ({proxy_type})")
                logger.info(f"Proxy details: IP={proxy_info.get('ip', 'unknown')}, Port={proxy_info.get('port', 'unknown')}")
                
                try:
                    # download_func принимает (url, attempt_opts), где attempt_opts - это словарь опций yt-dlp
                    # Создаем копию attempt_opts с добавленным прокси
                    if len(args) >= 2 and isinstance(args[1], dict):
                        # Если args содержит (url, attempt_opts)
                        attempt_opts = args[1].copy()
                        attempt_opts['proxy'] = proxy_url
                        # Убеждаемся, что geo_bypass включен
                        if 'geo_bypass' not in attempt_opts:
                            attempt_opts['geo_bypass'] = True
                        
                        # Добавляем PO token provider для YouTube (если еще не добавлен)
                        if is_youtube_url(url):
                            attempt_opts = add_pot_to_ytdl_opts(attempt_opts, url)
                        
                        # Сначала пробуем с cookies
                        logger.info(f"Trying proxy {proxy_country} ({proxy_type}) with cookies first")
                        logger.info(f"Proxy IP: {proxy_info.get('ip', 'unknown')}, Port: {proxy_info.get('port', 'unknown')}")
                        logger.info(
                            "yt-dlp opts: proxy=[redacted], "
                            f"geo_bypass={attempt_opts.get('geo_bypass', 'None')}, "
                            f"cookiefile={'set' if attempt_opts.get('cookiefile') else 'None'}"
                        )
                        new_args = (args[0], attempt_opts) + args[2:]
                        
                        try:
                            result = download_func(*new_args, **kwargs)
                            if result is not None:
                                # Сохраняем успешный прокси в кэш для этого (user_id, url),
                                # чтобы при повторных действиях (например, нажатие качества) не начинать перебор с нуля
                                _proxy_success_cache[_get_proxy_cache_key(user_id, url)] = {
                                    'proxy_url': proxy_url,
                                    'timestamp': time.time(),
                                }
                                _proxy_failed_for_task.pop(task_key, None)
                                logger.info(f"Successfully downloaded with proxy {proxy_country} ({proxy_type}) using cookies")
                                return result
                        except Exception as e:
                            error_text = str(e).lower()
                            # Если получили LOGIN_REQUIRED или "sign in", пробуем без cookies с альтернативными клиентами
                            if 'login_required' in error_text or 'sign in' in error_text or 'bot' in error_text:
                                logger.info(f"Cookies failed with proxy {proxy_country} ({proxy_type}), trying without cookies using alternative YouTube clients")
                                
                                # Пробуем без cookies, но с альтернативными клиентами YouTube
                                attempt_opts_no_cookies = attempt_opts.copy()
                                # Временно отключаем cookies
                                original_cookiefile = attempt_opts_no_cookies.pop('cookiefile', None)
                                
                                # Добавляем PO token provider для YouTube (если еще не добавлен)
                                if is_youtube_url(url):
                                    attempt_opts_no_cookies = add_pot_to_ytdl_opts(attempt_opts_no_cookies, url)
                                
                                # Используем альтернативные клиенты YouTube, которые менее требовательны к cookies
                                if 'extractor_args' not in attempt_opts_no_cookies:
                                    attempt_opts_no_cookies['extractor_args'] = {}
                                if 'youtube' not in attempt_opts_no_cookies['extractor_args']:
                                    attempt_opts_no_cookies['extractor_args']['youtube'] = {}
                                
                                # Пробуем разные клиенты по очереди
                                youtube_clients = ['tv', 'android', 'web']
                                for client in youtube_clients:
                                    try:
                                        attempt_opts_no_cookies['extractor_args']['youtube']['player_client'] = [client]
                                        logger.info(f"Trying proxy {proxy_country} ({proxy_type}) without cookies using YouTube client: {client}")
                                        new_args_no_cookies = (args[0], attempt_opts_no_cookies) + args[2:]
                                        result = download_func(*new_args_no_cookies, **kwargs)
                                        if result is not None:
                                            _proxy_success_cache[_get_proxy_cache_key(user_id, url)] = {
                                                'proxy_url': proxy_url,
                                                'timestamp': time.time(),
                                            }
                                            _proxy_failed_for_task.pop(task_key, None)
                                            logger.info(f"Successfully downloaded with proxy {proxy_country} ({proxy_type}) without cookies using client: {client}")
                                            return result
                                    except Exception as client_error:
                                        logger.debug(f"Client {client} failed: {str(client_error)[:100]}")
                                        continue
                                
                                # Если все клиенты не сработали, пробуем без cookies и без специальных клиентов
                                logger.info(f"All YouTube clients failed, trying proxy {proxy_country} ({proxy_type}) without cookies and without special clients")
                                attempt_opts_no_cookies['extractor_args']['youtube'].pop('player_client', None)
                                # Убеждаемся, что PO token provider все еще добавлен
                                if is_youtube_url(url):
                                    attempt_opts_no_cookies = add_pot_to_ytdl_opts(attempt_opts_no_cookies, url)
                                new_args_no_cookies = (args[0], attempt_opts_no_cookies) + args[2:]
                                try:
                                    result = download_func(*new_args_no_cookies, **kwargs)
                                    if result is not None:
                                        _proxy_success_cache[_get_proxy_cache_key(user_id, url)] = {
                                            'proxy_url': proxy_url,
                                            'timestamp': time.time(),
                                        }
                                        _proxy_failed_for_task.pop(task_key, None)
                                        logger.info(f"Successfully downloaded with proxy {proxy_country} ({proxy_type}) without cookies")
                                        return result
                                except Exception:
                                    pass  # Продолжаем пробовать следующий прокси
                                
                                # Если ничего не помогло, продолжаем пробовать следующий прокси
                                logger.debug(f"Proxy {proxy_country} ({proxy_type}) failed, trying next proxy")
                                failed_for_task.add(proxy_url)
                                continue
                            else:
                                # Если ошибка не связана с авторизацией, продолжаем пробовать следующий прокси
                                logger.debug(f"Proxy {proxy_country} ({proxy_type}) failed with non-auth error, trying next proxy")
                                failed_for_task.add(proxy_url)
                                continue
                        
                        # Если дошли сюда без исключения, но result is None, продолжаем пробовать следующий прокси
                        logger.debug(f"Proxy {proxy_country} ({proxy_type}) returned None, trying next proxy")
                        failed_for_task.add(proxy_url)
                        continue
                    else:
                        # Если структура другая, пробуем через kwargs
                        kwargs_copy = kwargs.copy()
                        if 'attempt_opts' in kwargs_copy and isinstance(kwargs_copy['attempt_opts'], dict):
                            kwargs_copy['attempt_opts'] = kwargs_copy['attempt_opts'].copy()
                            kwargs_copy['attempt_opts']['proxy'] = proxy_url
                            # Убеждаемся, что geo_bypass включен
                            if 'geo_bypass' not in kwargs_copy['attempt_opts']:
                                kwargs_copy['attempt_opts']['geo_bypass'] = True
                            
                            # Сначала пробуем с cookies
                            logger.info(f"Trying proxy {proxy_country} ({proxy_type}) with cookies first (kwargs)")
                            logger.info(f"Proxy IP: {proxy_info.get('ip', 'unknown')}, Port: {proxy_info.get('port', 'unknown')}")
                            logger.info(f"yt-dlp opts: proxy={kwargs_copy['attempt_opts'].get('proxy', 'None')}, geo_bypass={kwargs_copy['attempt_opts'].get('geo_bypass', 'None')}, cookiefile={'set' if kwargs_copy['attempt_opts'].get('cookiefile') else 'None'}")
                            
                            try:
                                result = download_func(*args, **kwargs_copy)
                                if result is not None:
                                    _proxy_failed_for_task.pop(task_key, None)
                                    logger.info(f"Successfully downloaded with proxy {proxy_country} ({proxy_type}) using cookies (kwargs)")
                                    return result
                            except Exception as e:
                                error_text = str(e).lower()
                                # Если получили LOGIN_REQUIRED или "sign in", пробуем без cookies с альтернативными клиентами
                                if 'login_required' in error_text or 'sign in' in error_text or 'bot' in error_text:
                                    logger.info(f"Cookies failed with proxy {proxy_country} ({proxy_type}), trying without cookies using alternative YouTube clients (kwargs)")
                                    
                                    # Пробуем без cookies, но с альтернативными клиентами YouTube
                                    kwargs_no_cookies = kwargs_copy.copy()
                                    kwargs_no_cookies['attempt_opts'] = kwargs_copy['attempt_opts'].copy()
                                    # Временно отключаем cookies
                                    original_cookiefile = kwargs_no_cookies['attempt_opts'].pop('cookiefile', None)
                                    
                                    # Используем альтернативные клиенты YouTube
                                    if 'extractor_args' not in kwargs_no_cookies['attempt_opts']:
                                        kwargs_no_cookies['attempt_opts']['extractor_args'] = {}
                                    if 'youtube' not in kwargs_no_cookies['attempt_opts']['extractor_args']:
                                        kwargs_no_cookies['attempt_opts']['extractor_args']['youtube'] = {}
                                    
                                    # Пробуем разные клиенты по очереди
                                    youtube_clients = ['tv', 'android', 'web']
                                    for client in youtube_clients:
                                        try:
                                            kwargs_no_cookies['attempt_opts']['extractor_args']['youtube']['player_client'] = [client]
                                            logger.info(f"Trying proxy {proxy_country} ({proxy_type}) without cookies using YouTube client: {client} (kwargs)")
                                            result = download_func(*args, **kwargs_no_cookies)
                                            if result is not None:
                                                logger.info(f"Successfully downloaded with proxy {proxy_country} ({proxy_type}) without cookies using client: {client} (kwargs)")
                                                return result
                                        except Exception as client_error:
                                            logger.debug(f"Client {client} failed (kwargs): {str(client_error)[:100]}")
                                            continue
                                    
                                    # Если все клиенты не сработали, пробуем без cookies и без специальных клиентов
                                    logger.info(f"All YouTube clients failed, trying proxy {proxy_country} ({proxy_type}) without cookies and without special clients (kwargs)")
                                    kwargs_no_cookies['attempt_opts']['extractor_args']['youtube'].pop('player_client', None)
                                    result = download_func(*args, **kwargs_no_cookies)
                                    if result is not None:
                                        _proxy_failed_for_task.pop(task_key, None)
                                        logger.info(f"Successfully downloaded with proxy {proxy_country} ({proxy_type}) without cookies (kwargs)")
                                        return result
                                    
                                    # Если ничего не помогло, пробрасываем оригинальную ошибку
                                    failed_for_task.add(proxy_url)
                                    raise e
                                else:
                                    # Если ошибка не связана с авторизацией, пробрасываем её дальше
                                    raise e
                            
                            result = None  # Если дошли сюда, значит не удалось
                        else:
                            # Создаем новый attempt_opts
                            kwargs_copy['attempt_opts'] = {'proxy': proxy_url, 'geo_bypass': True}
                            result = download_func(*args, **kwargs_copy)
                    
                    if result is not None:
                        _proxy_failed_for_task.pop(task_key, None)
                        logger.info(f"Successfully downloaded with proxy {i+1}/{len(proxies_to_try)}: {proxy_country} ({proxy_type})")
                        return result
                    else:
                        logger.warning(f"Download returned None with proxy {i+1}/{len(proxies_to_try)}: {proxy_country} ({proxy_type})")
                        failed_for_task.add(proxy_url)
                        
                except Exception as e:
                    # yt-dlp errors can quote the proxy URL with its credentials: mask before truncating
                    error_text = sanitize_error_message(str(e))
                    logger.warning(f"Failed with proxy {i+1}/{len(proxies_to_try)} ({proxy_country}, {proxy_type}): {type(e).__name__}: {error_text[:200]}")
                    failed_for_task.add(proxy_url)
                    continue
            
            if proxies_to_try:
                logger.warning(f"All {len(proxies_to_try)} proxies from file failed")
                _proxy_failed_for_task.pop(task_key, None)
                # Если все прокси из файла не помогли, возвращаем None (не пробуем fallback из Config)
                return None
            else:
                logger.warning(f"No matching proxies found for available countries, cannot retry with proxy")
                return None
        else:
            logger.info(f"Proxy file {proxy_file_path} is empty or does not exist, falling back to default proxy")
    except Exception as e:
        logger.warning(f"Error using proxies from file: {e}, falling back to default proxy")
    
    # Fallback: используем стандартную конфигурацию прокси из Config
    try:
        from COMMANDS.proxy_cmd import get_proxy_config
        proxy_config = get_proxy_config()
        
        if not proxy_config or 'type' not in proxy_config or 'ip' not in proxy_config or 'port' not in proxy_config:
            logger.warning(LoggerMsg.COOKIES_YOUTUBE_NO_PROXY_CONFIG_LOG_MSG.format(user_id=user_id))
            return None
        
        # Строим URL прокси
        if proxy_config['type'] == 'http':
            if proxy_config.get('user') and proxy_config.get('password'):
                proxy_url = f"http://{proxy_config['user']}:{proxy_config['password']}@{proxy_config['ip']}:{proxy_config['port']}"
            else:
                proxy_url = f"http://{proxy_config['ip']}:{proxy_config['port']}"
        elif proxy_config['type'] == 'https':
            if proxy_config.get('user') and proxy_config.get('password'):
                proxy_url = f"https://{proxy_config['user']}:{proxy_config['password']}@{proxy_config['ip']}:{proxy_config['port']}"
            else:
                proxy_url = f"https://{proxy_config['ip']}:{proxy_config['port']}"
        elif proxy_config['type'] in ['socks4', 'socks5', 'socks5h']:
            if proxy_config.get('user') and proxy_config.get('password'):
                proxy_url = f"{proxy_config['type']}://{proxy_config['user']}:{proxy_config['password']}@{proxy_config['ip']}:{proxy_config['port']}"
            else:
                proxy_url = f"{proxy_config['type']}://{proxy_config['ip']}:{proxy_config['port']}"
        else:
            if proxy_config.get('user') and proxy_config.get('password'):
                proxy_url = f"http://{proxy_config['user']}:{proxy_config['password']}@{proxy_config['ip']}:{proxy_config['port']}"
            else:
                proxy_url = f"http://{proxy_config['ip']}:{proxy_config['port']}"
        
        # log the endpoint only: proxy_url may carry the proxy login and password
        logger.info(LoggerMsg.COOKIES_YOUTUBE_RETRY_PROXY_URL_LOG_MSG.format(
            proxy_url=f"{proxy_config.get('type')}://{proxy_config.get('ip')}:{proxy_config.get('port')}"))
        
        # Повторяем скачивание с прокси
        try:
            # download_func принимает (url, attempt_opts), где attempt_opts - это словарь опций yt-dlp
            # Создаем копию attempt_opts с добавленным прокси
            if len(args) >= 2 and isinstance(args[1], dict):
                # Если args содержит (url, attempt_opts)
                attempt_opts = args[1].copy()
                attempt_opts['proxy'] = proxy_url
                new_args = (args[0], attempt_opts) + args[2:]
                result = download_func(*new_args, **kwargs)
            else:
                # Если структура другая, пробуем через kwargs
                kwargs_copy = kwargs.copy()
                if 'attempt_opts' in kwargs_copy and isinstance(kwargs_copy['attempt_opts'], dict):
                    kwargs_copy['attempt_opts'] = kwargs_copy['attempt_opts'].copy()
                    kwargs_copy['attempt_opts']['proxy'] = proxy_url
                else:
                    # Создаем новый attempt_opts
                    kwargs_copy['attempt_opts'] = {'proxy': proxy_url}
                result = download_func(*args, **kwargs_copy)
            
            if result is not None:
                logger.info(LoggerMsg.COOKIES_YOUTUBE_RETRY_PROXY_SUCCESS_LOG_MSG.format(user_id=user_id))
                return result
            else:
                logger.warning(LoggerMsg.COOKIES_YOUTUBE_RETRY_PROXY_FAILED_LOG_MSG.format(user_id=user_id))
                return None
        except Exception as e:
            logger.warning(LoggerMsg.COOKIES_YOUTUBE_RETRY_PROXY_FAILED_ERROR_LOG_MSG.format(user_id=user_id, e=e))
            return None
            
    except Exception as e:
        logger.error(LoggerMsg.COOKIES_YOUTUBE_RETRY_PROXY_SETUP_ERROR_LOG_MSG.format(user_id=user_id, e=e))
        return None

def _call_with_cookie_override(cookie_path, download_func, *args, **kwargs):
    """Run download_func with a thread-local cookie override (issue #468).

    The retry below writes fresh cookies to users/<uid>/cookie.txt, but the
    audio download closure kept using the cookie path chosen before the retry
    (users/<uid>/downloads/<task>/cookie.txt). When that task dir was gone,
    every retry failed with the same ENOENT (8x per task). The audio path
    honours threading.current_thread().cookiefile_override (issue #383), so
    each retry now really uses the cookie file it has just validated.
    """
    import threading
    if not ensure_valid_cookie_file(cookie_path):
        raise FileNotFoundError(2, 'Cookie file missing or invalid before retry', cookie_path)
    thread = threading.current_thread()
    had_override = hasattr(thread, 'cookiefile_override')
    previous = getattr(thread, 'cookiefile_override', None)
    thread.cookiefile_override = cookie_path
    try:
        return download_func(*args, **kwargs)
    finally:
        if had_override:
            thread.cookiefile_override = previous
        else:
            del thread.cookiefile_override


def _is_local_cookie_failure(error) -> bool:
    """Deterministic local file problem (ENOENT, disk quota, broken cookie file):
    retrying with another cookie source cannot help (issues #468, #478)."""
    import errno as _errno
    if isinstance(error, OSError) and getattr(error, 'errno', None) in (
            _errno.ENOENT, _errno.ENOSPC, getattr(_errno, 'EDQUOT', 122), _errno.EACCES, _errno.EROFS):
        return True
    text = str(error)
    return is_local_file_error(text) or is_missing_local_file(text)


def _rotate_warp_ip(reason: str) -> None:
    """New WARP egress IPv6 before the next cookie source / retry (no-op without WARP)."""
    try:
        from HELPERS.warp_tunnel import rotate_current_task
        rotate_current_task(reason)
    except Exception as e:  # rotation is best effort, never breaks the cascade
        logger.debug(f"WARP rotation skipped: {e}")


def retry_download_with_different_cookies(user_id: int, url: str, download_func, *args, **kwargs):
    """
    Повторяет скачивание с разными куками при ошибках, связанных с куками.
    
    Args:
        user_id (int): ID пользователя
        url (str): URL для скачивания
        download_func: Функция скачивания для повторного вызова
        *args, **kwargs: Аргументы для функции скачивания
        
    Returns:
        Результат успешного скачивания или None если все попытки неудачны
    """
    from URL_PARSERS.youtube import is_youtube_url
    
    # Проверяем только для YouTube URL
    if not is_youtube_url(url):
        return None
    
    # Проверяем, используется ли прокси - если да, ограничиваем перебор куков
    from COMMANDS.proxy_cmd import is_proxy_enabled
    proxy_enabled = is_proxy_enabled(user_id)
    
    # Защита от рекурсивных вызовов - проверяем, не вызывается ли уже retry
    retry_key = f"{user_id}_{url}_retry"
    if retry_key in globals().get('_active_retries', set()):
        logger.warning(LoggerMsg.COOKIES_YOUTUBE_RETRY_ALREADY_IN_PROGRESS_LOG_MSG.format(user_id=user_id))
        return None
    
    # Добавляем ключ в активные retry
    if '_active_retries' not in globals():
        globals()['_active_retries'] = set()
    globals()['_active_retries'].add(retry_key)
    
    try:
        logger.info(LoggerMsg.COOKIES_YOUTUBE_RETRY_DIFFERENT_COOKIES_LOG_MSG.format(user_id=user_id))

        # Live browser session of the dashboard first: freshest cookies, no cookie-server
        # request and not counted against the hourly source-rotation limit. Skipped when the
        # user routes through an own proxy (the browser's cookies belong to another IP).
        if not proxy_enabled:
            with _live_browser_cookie_file(user_id, 'youtube') as browser_cookie:
                if browser_cookie:
                    try:
                        result = _call_with_cookie_override(browser_cookie, download_func, *args, **kwargs)
                        if result is not None:
                            logger.info(f"Download successful with live browser cookies for user {user_id}")
                            return result
                    except Exception as e:
                        if _is_local_cookie_failure(e):
                            logger.warning(f"Local file error with live browser cookies for user {user_id}, stopping cookie retry: {e}")
                            return None
                        if not is_youtube_cookie_error(str(e)):
                            logger.info(f"Live browser cookies: error is not cookie-related for user {user_id}, stopping cookie retry")
                            return None
                        logger.warning(f"Live browser cookies refused for user {user_id}: {e}")

        # Проверяем лимит попыток перебора YouTube куки
        if not check_youtube_cookie_retry_limit(user_id):
            logger.warning(f"YouTube cookie retry limit exceeded for user {user_id}")
            return None
        
        user_dir = os.path.join("users", str(user_id))
        create_directory(user_dir)
        cookie_filename = os.path.basename(Config.COOKIE_FILE_PATH)
        cookie_file_path = os.path.join(user_dir, cookie_filename)
        
        # Если прокси включен, ограничиваем перебор куков
        if proxy_enabled:
            logger.info(f"Proxy is enabled for user {user_id}, limiting cookie retry to user's cookies only")
            
            # Сначала пробуем куки пользователя, если они есть и валидны
            # (broken files are quarantined instead of reused - issue #478)
            if ensure_valid_cookie_file(cookie_file_path):
                logger.info(f"Trying user's existing cookies for user {user_id}")
                try:
                    result = _call_with_cookie_override(cookie_file_path, download_func, *args, **kwargs)
                    if result is not None:
                        logger.info(f"Download successful with user's cookies for user {user_id}")
                        return result
                except Exception as e:
                    logger.warning(f"User's cookies failed for user {user_id}: {e}")
            
            # Если куки пользователя не работают, пробуем только первый источник из списка
            cookie_urls = get_youtube_cookie_urls()
            if not cookie_urls:
                logger.warning(LoggerMsg.COOKIES_YOUTUBE_RETRY_NO_SOURCES_LOG_MSG.format(user_id=user_id))
                return None
            
            # Пробуем только первый источник
            logger.info(f"Trying first cookie source for user {user_id} (proxy mode)")
            try:
                ok, status, content, err = _download_content(cookie_urls[0], timeout=30, user_id=user_id)
                if (ok and content and len(content) <= 100 * 1024 and cookie_urls[0].lower().endswith('.txt')
                        and validate_cookie_bytes(content)[0]):
                    write_cookie_file(cookie_file_path, content)
                    if test_youtube_cookies(cookie_file_path, user_id=user_id):
                        logger.info(f"First cookie source works for user {user_id}")
                        try:
                            result = _call_with_cookie_override(cookie_file_path, download_func, *args, **kwargs)
                            if result is not None:
                                logger.info(f"Download successful with first cookie source for user {user_id}")
                                return result
                        except Exception as e:
                            logger.warning(f"Download failed with first cookie source for user {user_id}: {e}")
                    if os.path.exists(cookie_file_path):
                        os.remove(cookie_file_path)
            except requests.exceptions.RequestException as e:
                logger.error(f"Error processing first cookie source for user {user_id}: {e}")
            except OSError as e:
                # Local write failure (disk quota / missing dir): not retryable
                logger.warning(f"Cannot write cookie file for user {user_id}, aborting cookie retry: {e}")
                return None
            except Exception as e:
                logger.error(f"Error processing first cookie source for user {user_id}: {e}")
            
            # Если первый источник не помог, возвращаем None (не перебираем все)
            logger.warning(f"All limited cookie attempts failed for user {user_id} (proxy mode)")
            return None
        
        # Если прокси не включен, используем обычный перебор всех куков
        # Получаем список источников куков
        cookie_urls = get_youtube_cookie_urls()
        if not cookie_urls:
            logger.warning(LoggerMsg.COOKIES_YOUTUBE_RETRY_NO_SOURCES_LOG_MSG.format(user_id=user_id))
            return None
        
        # Получаем только непроверенные источники для этого пользователя
        unchecked_indices = get_unchecked_cookie_sources(user_id, cookie_urls)
        if not unchecked_indices:
            logger.warning(f"All cookie sources have been checked for user {user_id}, no more sources to try")
            # Сбрасываем кэш проверенных источников для этого пользователя
            reset_checked_cookie_sources(user_id)
            logger.info(f"Reset checked cookie sources for user {user_id} to allow retry in future")
            return None
        
        # Определяем порядок попыток только для непроверенных источников
        indices = unchecked_indices.copy()
        global _yt_round_robin_index
        order = getattr(Config, 'YOUTUBE_COOKIE_ORDER', 'round_robin')
        if order == 'random':
            import random
            random.shuffle(indices)
        else:
            # round_robin: начинаем со следующего источника
            if len(indices) > 0:
                start = _yt_round_robin_index % len(indices)
                indices = indices[start:] + indices[:start]
                _yt_round_robin_index = (start + 1) % len(indices)
        
        logger.info(LoggerMsg.COOKIES_YOUTUBE_RETRY_SOURCES_ORDER_LOG_MSG.format(indices=[i+1 for i in indices]))
        
        # Записываем попытку перебора куки
        record_youtube_cookie_retry_attempt(user_id)
        
        # Пробуем каждый источник куков
        for attempt, idx in enumerate(indices, 1):
            # every source gets its own egress IP: the failure that brought us here
            # (and the previous source's check) already counted against the old one
            _rotate_warp_ip(f"youtube cookie source {idx + 1} user={user_id}")
            try:
                logger.info(LoggerMsg.COOKIES_YOUTUBE_RETRY_ATTEMPT_LOG_MSG.format(attempt=attempt, total_attempts=len(indices), source_index=idx + 1, user_id=user_id))
                
                # Отмечаем источник как проверенный
                mark_cookie_source_checked(user_id, idx)
                
                # Скачиваем куки
                try:
                    ok, status, content, err = _download_content(cookie_urls[idx], timeout=30, user_id=user_id)
                except Exception as download_e:
                    logger.error(LoggerMsg.COOKIES_ERROR_PROCESSING_SOURCE_LOG_MSG.format(idx=idx + 1, user_id=user_id, error=download_e))
                    continue
                    
                if not ok:
                    logger.warning(LoggerMsg.COOKIES_YOUTUBE_RETRY_DOWNLOAD_FAILED_LOG_MSG.format(source_index=idx + 1, status=status, error=err))
                    continue
                
                # Проверяем формат и размер
                if not cookie_urls[idx].lower().endswith('.txt'):
                    logger.warning(LoggerMsg.COOKIES_YOUTUBE_RETRY_URL_NOT_TXT_LOG_MSG.format(source_index=idx + 1))
                    continue
                    
                content_size = len(content or b"")
                if content_size and content_size > 100 * 1024:
                    logger.warning(LoggerMsg.COOKIES_YOUTUBE_RETRY_FILE_TOO_LARGE_LOG_MSG.format(source_index=idx + 1, file_size=content_size))
                    continue
                
                # Never save a source that yt-dlp would reject (issue #478)
                content_ok, content_reason = validate_cookie_bytes(content)
                if not content_ok:
                    logger.warning(f"Cookie source {idx + 1} is not a valid Netscape cookie file ({content_reason}), skipping")
                    continue

                # Сохраняем куки атомарно. Ошибка записи (disk quota, ENOENT)
                # детерминирована - следующие источники упадут так же (issue #468)
                try:
                    write_cookie_file(cookie_file_path, content)
                except OSError as write_e:
                    logger.warning(f"Cannot write cookie file {cookie_file_path} for user {user_id}, aborting cookie retry (non-retryable): {write_e}")
                    return None
                
                # Проверяем работоспособность
                if test_youtube_cookies(cookie_file_path, user_id=user_id):
                    logger.info(LoggerMsg.COOKIES_YOUTUBE_RETRY_SOURCE_WORKING_LOG_MSG.format(source_index=idx + 1, user_id=user_id))
                    
                    # Обновляем кеш
                    current_time = time.time()
                    _youtube_cookie_cache[user_id] = {
                        'result': True,
                        'timestamp': current_time,
                        'cookie_path': cookie_file_path
                    }
                    
                    # Повторяем скачивание именно с этими куками (issue #468)
                    try:
                        result = _call_with_cookie_override(cookie_file_path, download_func, *args, **kwargs)
                        if result is not None:
                            logger.info(LoggerMsg.COOKIES_YOUTUBE_RETRY_SUCCESS_LOG_MSG.format(source_index=idx + 1, user_id=user_id))
                            return result
                        else:
                            logger.warning(LoggerMsg.COOKIES_YOUTUBE_RETRY_FAILED_LOG_MSG.format(source_index=idx + 1, user_id=user_id))
                    except Exception as e:
                        if _is_local_cookie_failure(e):
                            logger.warning(f"Local file error during cookie retry for user {user_id}, not trying further sources: {e}")
                            return None
                        logger.warning(LoggerMsg.COOKIES_YOUTUBE_RETRY_FAILED_ERROR_LOG_MSG.format(source_index=idx + 1, user_id=user_id, e=e))
                        # Проверяем, связана ли ошибка с куками
                        if is_youtube_cookie_error(str(e)):
                            logger.info(LoggerMsg.COOKIES_YOUTUBE_RETRY_ERROR_COOKIE_RELATED_LOG_MSG.format(user_id=user_id))
                            continue
                        else:
                            logger.info(LoggerMsg.COOKIES_YOUTUBE_RETRY_ERROR_NOT_COOKIE_RELATED_LOG_MSG.format(user_id=user_id))
                            return None
                else:
                    logger.warning(LoggerMsg.COOKIES_YOUTUBE_RETRY_SOURCE_FAILED_VALIDATION_LOG_MSG.format(source_index=idx + 1, user_id=user_id))
                    # Удаляем нерабочие куки
                    if os.path.exists(cookie_file_path):
                        os.remove(cookie_file_path)
                        
            except Exception as e:
                if _is_local_cookie_failure(e):
                    # Keep a previously valid cookie file on failed atomic write.
                    logger.warning(f"Local file error is not retryable, stopping cookie retry for user {user_id}: {e}")
                    return None
                logger.error(LoggerMsg.COOKIES_YOUTUBE_RETRY_PROCESSING_ERROR_LOG_MSG.format(source_index=idx + 1, user_id=user_id, e=e))
                if os.path.exists(cookie_file_path):
                    os.remove(cookie_file_path)
                continue
        
        # Если все источники не сработали
        logger.warning(LoggerMsg.COOKIES_YOUTUBE_RETRY_ALL_SOURCES_FAILED_LOG_MSG.format(user_id=user_id))
        if os.path.exists(cookie_file_path):
            os.remove(cookie_file_path)
        
        # Обновляем кеш
        current_time = time.time()
        _youtube_cookie_cache[user_id] = {
            'result': False,
            'timestamp': current_time,
            'cookie_path': cookie_file_path
        }
        
        return None
    finally:
        # Удаляем ключ из активных retry
        if '_active_retries' in globals():
            globals()['_active_retries'].discard(retry_key)

def clear_youtube_cookie_cache(user_id: int = None):
    """
    Очищает кеш результатов проверки YouTube куки.
    
    Args:
        user_id (int, optional): ID пользователя для очистки. Если None, очищает весь кеш.
    """
    global _youtube_cookie_cache, _active_cookie_tasks
    
    if user_id is None:
        _youtube_cookie_cache.clear()
        # Очищаем только YouTube задачи
        youtube_tasks_to_remove = [task_id for task_id, task_info in _active_cookie_tasks.items() if task_info.get('service') == 'youtube']
        for task_id in youtube_tasks_to_remove:
            del _active_cookie_tasks[task_id]
        logger.info(LoggerMsg.COOKIES_CLEARED_CACHE_LOG_MSG)
    else:
        if user_id in _youtube_cookie_cache:
            del _youtube_cookie_cache[user_id]
            logger.info(LoggerMsg.COOKIES_YOUTUBE_CACHE_CLEARED_LOG_MSG.format(user_id=user_id))
        else:
            logger.info(LoggerMsg.COOKIES_YOUTUBE_CACHE_NO_ENTRY_LOG_MSG.format(user_id=user_id))
        
        # Очищаем активные YouTube задачи для пользователя
        youtube_tasks_to_remove = [task_id for task_id, task_info in _active_cookie_tasks.items() 
                                  if task_info['user_id'] == user_id and task_info.get('service') == 'youtube']
        for task_id in youtube_tasks_to_remove:
            del _active_cookie_tasks[task_id]

# Cache for non-YouTube cookie validation results
# Format: {cache_key: {'result': bool, 'timestamp': float, 'cookie_path': str, 'task_id': str, 'active': bool}}
_non_youtube_cookie_cache = {}

def get_service_cookie_url(service_name: str) -> str | None:
    """
    Получает URL куки для указанного сервиса из конфига.
    
    Args:
        service_name (str): Название сервиса (instagram, twitter, tiktok, vk, facebook)
        
    Returns:
        str | None: URL куки или None если не настроен
    """
    service_upper = service_name.upper()
    cookie_url_attr = f"{service_upper}_COOKIE_URL"
    
    if hasattr(Config, cookie_url_attr):
        return getattr(Config, cookie_url_attr)
    return None

def try_download_with_cookie_fallback(user_id: int, url: str, download_func, *args, **kwargs):
    """
    Пытается скачать с перебором куки для не-YouTube сайтов.
    
    Логика:
    1. Сначала пробуем куки пользователя
    2. Если не работает - пробуем куки сервиса из конфига
    3. Если не работает - пробуем глобальные куки из COOKIE_FILE_PATH
    4. Если не работает - пробуем без куки
    5. Если ничего не сработало - возвращаем ошибку
    
    Args:
        user_id (int): ID пользователя
        url (str): URL для скачивания
        download_func: Функция скачивания для вызова
        *args, **kwargs: Аргументы для функции скачивания
        
    Returns:
        Результат успешного скачивания или None если все попытки неудачны
    """
    from URL_PARSERS.youtube import is_youtube_url
    
    # Для YouTube используем специальную логику
    if is_youtube_url(url):
        return retry_download_with_different_cookies(user_id, url, download_func, *args, **kwargs)
    
    # Определяем сервис по домену
    # Безопасная проверка доменов через urlparse
    service_name = None
    try:
        from urllib.parse import urlparse
        parsed_url = urlparse(url)
        url_hostname = (parsed_url.hostname or '').lower()
        
        if url_hostname in ('instagram.com', 'www.instagram.com', 'instagr.am', 'www.instagr.am') or \
           url_hostname.endswith('.instagram.com') or url_hostname.endswith('.instagr.am'):
            service_name = 'instagram'
        elif url_hostname in ('twitter.com', 'www.twitter.com', 'x.com', 'www.x.com') or \
             url_hostname.endswith('.twitter.com') or url_hostname.endswith('.x.com'):
            service_name = 'twitter'
        elif url_hostname in ('tiktok.com', 'www.tiktok.com', 'vm.tiktok.com', 'vt.tiktok.com') or \
             url_hostname.endswith('.tiktok.com'):
            service_name = 'tiktok'
        elif url_hostname in ('vk.com', 'www.vk.com', 'm.vk.com') or url_hostname.endswith('.vk.com'):
            service_name = 'vk'
        elif url_hostname in ('facebook.com', 'www.facebook.com', 'fb.com', 'www.fb.com') or \
             url_hostname.endswith('.facebook.com') or url_hostname.endswith('.fb.com'):
            service_name = 'facebook'
    except Exception:
        pass
    
    logger.info(f"Trying cookie fallback for non-YouTube URL: {url}, service: {service_name}")
    
    user_dir = os.path.join("users", str(user_id))
    create_directory(user_dir)
    cookie_filename = os.path.basename(Config.COOKIE_FILE_PATH)
    user_cookie_path = os.path.join(user_dir, cookie_filename)
    
    # Список попыток с куки
    cookie_attempts = []
    
    # 1. Куки пользователя
    if os.path.exists(user_cookie_path):
        cookie_attempts.append(('user', user_cookie_path))
    
    # 2. Куки сервиса из конфига
    if service_name:
        service_cookie_url = get_service_cookie_url(service_name)
        if service_cookie_url:
            cookie_attempts.append(('service', service_cookie_url))
    
    # 3. Глобальные куки из COOKIE_FILE_PATH
    global_cookie_path = Config.COOKIE_FILE_PATH
    if os.path.exists(global_cookie_path):
        cookie_attempts.append(('global', global_cookie_path))
    
    # Пробуем каждую попытку с куки
    for attempt_type, cookie_source in cookie_attempts:
        try:
            cookie_file_path = None
            
            if attempt_type == 'user':
                cookie_file_path = cookie_source
                logger.info(f"Trying user cookies for {url}")
            elif attempt_type == 'service':
                # Скачиваем куки сервиса
                try:
                    ok, status, content, err = _download_content(cookie_source, timeout=30, user_id=user_id)
                    if ok and content and len(content) <= 100 * 1024:
                        cookie_file_path = user_cookie_path
                        write_cookie_file(cookie_file_path, content)
                        logger.info(f"Downloaded {service_name} cookies for {url}")
                    else:
                        logger.warning(f"Failed to download {service_name} cookies: status={status}, error={err}")
                        continue
                except Exception as e:
                    logger.error(f"Error downloading {service_name} cookies: {e}")
                    continue
            elif attempt_type == 'global':
                # Копируем глобальные куки
                try:
                    cookie_file_path = user_cookie_path
                    with open(cookie_source, 'rb') as source:
                        write_cookie_file(cookie_file_path, source.read())
                    logger.info(f"Copied global cookies for {url}")
                except Exception as e:
                    logger.error(f"Failed to copy global cookies: {e}")
                    continue
            
            if ensure_valid_cookie_file(cookie_file_path):
                # Пробуем скачать с этими куки
                try:
                    # Добавляем куки в опции
                    if 'ytdl_opts' in kwargs:
                        kwargs['ytdl_opts']['cookiefile'] = cookie_file_path
                    elif len(args) > 0 and isinstance(args[0], dict):
                        args[0]['cookiefile'] = cookie_file_path
                    
                    result = download_func(*args, **kwargs)
                    if result is not None:
                        logger.info(f"Successfully downloaded {url} with {attempt_type} cookies")
                        return result
                    else:
                        logger.warning(f"Download failed with {attempt_type} cookies for {url}")
                except Exception as e:
                    logger.warning(f"Download failed with {attempt_type} cookies for {url}: {e}")
                    # Проверяем, связана ли ошибка с куки
                    error_str = str(e).lower()
                    if any(keyword in error_str for keyword in ['cookie', 'auth', 'login', 'sign in', '403', '401']):
                        logger.info(f"Error appears to be cookie-related for {url}")
                    else:
                        logger.info(f"Error appears to be non-cookie-related for {url}")
                        # Если ошибка не связана с куки, не пробуем дальше
                        return None
        except Exception as e:
            logger.error(f"Error in cookie attempt {attempt_type} for {url}: {e}")
            continue
    
    # 4. Пробуем без куки
    try:
        logger.info(f"Trying download without cookies for {url}")
        # Убираем куки из опций
        if 'ytdl_opts' in kwargs:
            kwargs['ytdl_opts']['cookiefile'] = None
        elif len(args) > 0 and isinstance(args[0], dict):
            args[0]['cookiefile'] = None
        
        result = download_func(*args, **kwargs)
        if result is not None:
            logger.info(f"Successfully downloaded {url} without cookies")
            return result
        else:
            logger.warning(f"Download failed without cookies for {url}")
    except Exception as e:
        logger.warning(f"Download failed without cookies for {url}: {e}")
    
    # Все попытки неудачны
    logger.error(f"All cookie attempts failed for {url}")
    return None

def get_cookie_cache_key(user_id: int, url: str, service: str = None) -> str:
    """
    Создает ключ кеша для куки.
    
    Args:
        user_id (int): ID пользователя
        url (str): URL
        service (str, optional): Название сервиса
        
    Returns:
        str: Ключ кеша
    """
    if service:
        return f"{user_id}_{service}_cookie_cache"
    else:
        # Для YouTube используем домен
        from URL_PARSERS.youtube import is_youtube_url
        if is_youtube_url(url):
            return f"{user_id}_youtube_cookie_cache"
        else:
            return f"{user_id}_other_cookie_cache"

def set_cookie_cache_result(user_id: int, url: str, result: bool, cookie_path: str = None, service: str = None):
    """
    Сохраняет результат проверки куки в кеш.
    
    Args:
        user_id (int): ID пользователя
        url (str): URL
        result (bool): Результат проверки
        cookie_path (str, optional): Путь к файлу куки
        service (str, optional): Название сервиса
    """
    global _non_youtube_cookie_cache
    
    cache_key = get_cookie_cache_key(user_id, url, service)
    _non_youtube_cookie_cache[cache_key] = {
        'result': result,
        'timestamp': time.time(),
        'cookie_path': cookie_path,
        'task_id': None,  # Будет установлен при завершении задачи
        'active': False
    }
    
    logger.info(f"Cached cookie result for {cache_key}: {result}")

def get_cookie_cache_result(user_id: int, url: str, service: str = None) -> dict | None:
    """
    Получает результат проверки куки из кеша.
    
    Args:
        user_id (int): ID пользователя
        url (str): URL
        service (str, optional): Название сервиса
        
    Returns:
        dict | None: Результат из кеша или None
    """
    global _non_youtube_cookie_cache
    
    from CONFIG.limits import LimitsConfig
    
    # Очищаем истекшие задачи перед проверкой
    cleanup_expired_tasks()
    
    cache_key = get_cookie_cache_key(user_id, url, service)
    if cache_key in _non_youtube_cookie_cache:
        cache_entry = _non_youtube_cookie_cache[cache_key]
        
        # Проверяем, не истек ли максимальный срок жизни кэша
        if time.time() - cache_entry['timestamp'] > LimitsConfig.COOKIE_CACHE_MAX_LIFETIME:
            logger.warning(f"Forcefully deactivating expired non-YouTube cookie cache {cache_key}")
            del _non_youtube_cookie_cache[cache_key]
        elif time.time() - cache_entry['timestamp'] < LimitsConfig.COOKIE_CACHE_DURATION:
            # Проверяем, не активна ли уже задача для этого пользователя
            if not cache_entry.get('active', False):
                # Проверяем, существует ли файл куки
                if ensure_valid_cookie_file(cache_entry['cookie_path']):
                    logger.info(f"Using cached cookie result for {cache_key}: {cache_entry['result']}")
                    return cache_entry
                else:
                    # Файл куки удален, удаляем из кеша
                    del _non_youtube_cookie_cache[cache_key]
            else:
                logger.info(f"Cookie validation task is already active for {cache_key}")
                return None
    
    return None

def clear_cookie_cache(user_id: int = None):
    """
    Очищает кеш куки.
    
    Args:
        user_id (int, optional): ID пользователя для очистки. Если None, очищает весь кеш.
    """
    global _non_youtube_cookie_cache, _youtube_cookie_cache, _active_cookie_tasks
    
    if user_id is None:
        _non_youtube_cookie_cache.clear()
        _youtube_cookie_cache.clear()
        _active_cookie_tasks.clear()
        logger.info("Cleared all cookie caches and active tasks")
    else:
        # Очищаем кеш для конкретного пользователя
        keys_to_remove = [key for key in _non_youtube_cookie_cache.keys() if key.startswith(f"{user_id}_")]
        for key in keys_to_remove:
            del _non_youtube_cookie_cache[key]
        
        if user_id in _youtube_cookie_cache:
            del _youtube_cookie_cache[user_id]
        
        # Очищаем активные задачи для пользователя
        tasks_to_remove = [task_id for task_id, task_info in _active_cookie_tasks.items() if task_info['user_id'] == user_id]
        for task_id in tasks_to_remove:
            del _active_cookie_tasks[task_id]
        
        logger.info(f"Cleared cookie cache and active tasks for user {user_id}")

def try_non_youtube_cookie_fallback(user_id: int, url: str, download_func, *args):
    """
    Пробует скачать с перебором куки для не-YouTube сайтов.
    
    Args:
        user_id (int): ID пользователя
        url (str): URL для скачивания
        download_func: Функция скачивания
        *args: Дополнительные аргументы для функции скачивания
        
    Returns:
        Результат скачивания или None при неудаче
    """
    from CONFIG.limits import LimitsConfig
    global _non_youtube_fallback_active
    import threading

    # Prevent recursive fallback loops for the same user+URL
    fallback_key = f"{user_id}:{url}"
    if fallback_key in _non_youtube_fallback_active:
        logger.warning(f"[COOKIE FALLBACK] Recursion detected for {url} (user {user_id}), skipping repeated fallback")
        return None
    _non_youtube_fallback_active.add(fallback_key)

    # Очищаем истекшие задачи перед проверкой
    cleanup_expired_tasks()

    # Начинаем новую задачу проверки куки
    task_id = start_cookie_task(user_id, url, 'non_youtube')

    # Locate the opts dict in args (video path passes attempt_opts; audio path
    # passes current_index). We mutate 'cookiefile' on the dict so each
    # strategy actually tries different cookies. For the audio path (no dict in
    # args) we set a thread-local that try_download_audio checks (issue #383).
    _opts = None
    for _arg in args:
        if isinstance(_arg, dict):
            _opts = _arg
            break
    _thread = threading.current_thread()
    _had_override = hasattr(_thread, 'cookiefile_override')
    _previous_override = getattr(_thread, 'cookiefile_override', None)
    _original_cookiefile = _opts.get('cookiefile') if _opts is not None else _previous_override

    def _apply_cookie(path):
        """Set the active cookiefile for the upcoming download_func call."""
        if _opts is not None:
            _opts['cookiefile'] = path
        # Thread-local for the audio path (and as a backup for video path)
        threading.current_thread().cookiefile_override = path

    try:
        # 1. Пробуем куки пользователя
        user_dir = os.path.join("users", str(user_id))
        user_cookie_path = os.path.join(user_dir, "cookie.txt")

        if ensure_valid_cookie_file(user_cookie_path):
            logger.info(f"Trying user cookies for non-YouTube URL: {url}")
            try:
                _apply_cookie(user_cookie_path)
                result = download_func(*args)
                if result is not None:
                    finish_cookie_task(task_id, True, user_cookie_path)
                    return result
            except Exception as e:
                logger.warning(f"User cookies failed for {url}: {e}")

        # 1b. Live browser session of the dashboard (X / Instagram / TikTok / VK): only that service
        browser_service = get_service_name_from_url(url)
        if browser_service in _BROWSER_STEP_SERVICES:
            with _live_browser_cookie_file(user_id, browser_service) as browser_cookie:
                if browser_cookie:
                    logger.info(f"Trying live browser cookies for {browser_service}: {url}")
                    try:
                        _apply_cookie(browser_cookie)
                        result = download_func(*args)
                        if result is not None:
                            finish_cookie_task(task_id, True, browser_cookie)
                            return result
                    except Exception as e:
                        logger.warning(f"Live browser cookies failed for {url}: {e}")

        # 2. Пробуем куки по ссылкам сервисов из конфига
        service_name = get_service_name_from_url(url)
        if service_name:
            service_cookie_url = get_service_cookie_url(service_name)
            if service_cookie_url:
                logger.info(f"Trying service cookies for {service_name}: {url}")
                try:
                    ok, status, content, err = _download_content(service_cookie_url, timeout=30, user_id=user_id)
                    if ok and content and validate_cookie_bytes(content)[0]:
                        # Сохраняем куки во временный файл
                        temp_cookie_path = os.path.join(user_dir, f"temp_{service_name}_cookie.txt")
                        write_cookie_file(temp_cookie_path, content)

                        try:
                            _apply_cookie(temp_cookie_path)
                            result = download_func(*args)
                            if result is not None:
                                finish_cookie_task(task_id, True, temp_cookie_path)
                                return result
                        except Exception as e:
                            logger.warning(f"Service cookies failed for {url}: {e}")
                        finally:
                            # Удаляем временный файл
                            if os.path.exists(temp_cookie_path):
                                os.remove(temp_cookie_path)
                except Exception as e:
                    logger.warning(f"Failed to download service cookies for {service_name}: {e}")

        # 3. Пробуем глобальные куки
        global_cookie_path = Config.COOKIE_FILE_PATH
        if ensure_valid_cookie_file(global_cookie_path):
            logger.info(f"Trying global cookies for non-YouTube URL: {url}")
            try:
                _apply_cookie(global_cookie_path)
                result = download_func(*args)
                if result is not None:
                    finish_cookie_task(task_id, True, global_cookie_path)
                    return result
            except Exception as e:
                logger.warning(f"Global cookies failed for {url}: {e}")

        # #386: if the original attempt already used no cookies, this would
        # be an identical duplicate request, not a new fallback strategy.
        if _original_cookiefile is not None:
            logger.info(f"Trying without cookies for non-YouTube URL: {url}")
            try:
                _apply_cookie(None)
                result = download_func(*args)
                if result is not None:
                    finish_cookie_task(task_id, True, None)
                    return result
            except Exception as e:
                logger.warning(f"Download without cookies failed for {url}: {e}")

        # Все попытки неудачны
        finish_cookie_task(task_id, False)
        return None

    except Exception as e:
        logger.error(f"Cookie fallback error for {url}: {e}")
        finish_cookie_task(task_id, False)
        return None
    finally:
        # Restore original cookiefile to avoid side effects on the caller's opts
        if _opts is not None:
            _opts['cookiefile'] = _original_cookiefile
        # Preserve an outer fallback's override, including explicit None.
        if _had_override:
            _thread.cookiefile_override = _previous_override
        elif hasattr(_thread, 'cookiefile_override'):
            del _thread.cookiefile_override
        _non_youtube_fallback_active.discard(fallback_key)

def get_service_name_from_url(url: str) -> str | None:
    """
    Определяет название сервиса по URL.
    
    Args:
        url (str): URL для анализа
        
    Returns:
        str | None: Название сервиса или None
    """
    # Безопасная проверка доменов через urlparse
    try:
        from urllib.parse import urlparse
        parsed_url = urlparse(url)
        url_hostname = (parsed_url.hostname or '').lower()
        
        if url_hostname in ('instagram.com', 'www.instagram.com', 'instagr.am', 'www.instagr.am') or \
           url_hostname.endswith('.instagram.com') or url_hostname.endswith('.instagr.am'):
            return 'instagram'
        elif url_hostname in ('tiktok.com', 'www.tiktok.com', 'vm.tiktok.com', 'vt.tiktok.com') or \
             url_hostname.endswith('.tiktok.com'):
            return 'tiktok'
        elif url_hostname in ('twitter.com', 'www.twitter.com', 'x.com', 'www.x.com') or \
             url_hostname.endswith('.twitter.com') or url_hostname.endswith('.x.com'):
            return 'twitter'
        elif url_hostname in ('vk.com', 'www.vk.com', 'm.vk.com', 'vk.ru', 'vkvideo.ru', 'vkontakte.ru') or \
             url_hostname.endswith(('.vk.com', '.vk.ru', '.vkvideo.ru', '.vkontakte.ru')):
            return 'vk'
        elif url_hostname in ('facebook.com', 'www.facebook.com', 'fb.com', 'www.fb.com') or \
             url_hostname.endswith('.facebook.com') or url_hostname.endswith('.fb.com'):
            return 'facebook'
    except Exception:
        pass
    
    return None

def force_reset_youtube_cookie_sources(user_id: int = None):
    """
    Принудительно сбрасывает кэш проверенных источников YouTube куки.
    
    Args:
        user_id (int, optional): ID пользователя для сброса. Если None, сбрасывает для всех пользователей.
    """
    global _checked_cookie_sources
    
    if user_id is None:
        _checked_cookie_sources.clear()
        logger.info("Force reset checked cookie sources for all users")
    else:
        if user_id in _checked_cookie_sources:
            _checked_cookie_sources[user_id] = {'checked_sources': set(), 'last_reset': time.time()}
            logger.info(f"Force reset checked cookie sources for user {user_id}")
        else:
            logger.info(f"No checked cookie sources found for user {user_id}")

def get_checked_sources_status(user_id: int = None) -> dict:
    """
    Возвращает статус проверенных источников куки.
    
    Args:
        user_id (int, optional): ID пользователя. Если None, возвращает статус для всех пользователей.
        
    Returns:
        dict: Статус проверенных источников
    """
    global _checked_cookie_sources
    
    if user_id is None:
        return {
            'total_users': len(_checked_cookie_sources),
            'users': {
                uid: {
                    'checked_count': len(data['checked_sources']),
                    'checked_sources': list(data['checked_sources']),
                    'last_reset': data.get('last_reset', 0)
                }
                for uid, data in _checked_cookie_sources.items()
            }
        }
    else:
        if user_id in _checked_cookie_sources:
            data = _checked_cookie_sources[user_id]
            return {
                'user_id': user_id,
                'checked_count': len(data['checked_sources']),
                'checked_sources': list(data['checked_sources']),
                'last_reset': data.get('last_reset', 0)
            }
        else:
            return {
                'user_id': user_id,
                'checked_count': 0,
                'checked_sources': [],
                'last_reset': 0
            }
