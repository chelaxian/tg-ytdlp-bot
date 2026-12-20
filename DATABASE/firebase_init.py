import math
import time
import threading
import os
import json
from typing import Any, Dict, List, Optional

import requests
from requests import Session
from requests.adapters import HTTPAdapter
# firebase_admin is imported lazily: SQLite/PostgreSQL/json installs don't need it

from CONFIG.config import Config
from CONFIG.messages import Messages, safe_get_messages
from HELPERS.logger import logger
from HELPERS.filesystem_hlp import create_directory
from HELPERS.logger import send_to_all
from services.stats_events import emit_download_event, wrap_db_adapter

# Global variable for timing
starting_point = []


def _get_database_url() -> str:
    # ГЛОБАЛЬНАЯ ЗАЩИТА: Инициализируем messages
    messages = safe_get_messages(None)
    
    try:
        database_url_local = Config.FIREBASE_CONF.get("databaseURL")
    except Exception:
        database_url_local = None
    if not database_url_local:
        raise RuntimeError(safe_get_messages().DB_DATABASE_URL_MISSING_MSG)
    return database_url_local


def _init_firebase_admin_if_needed() -> bool:
    """Initialize firebase_admin with databaseURL from Config.

    Prefers credentials from GOOGLE_APPLICATION_CREDENTIALS or
    Config.FIREBASE_SERVICE_ACCOUNT (path to service account JSON).
    """
    import firebase_admin
    from firebase_admin import credentials
    if firebase_admin._apps:
        return True

    database_url = _get_database_url()

    # 1) Explicit path in config
    service_account_path = getattr(Config, "FIREBASE_SERVICE_ACCOUNT", None)
    if service_account_path and os.path.exists(service_account_path):
        cred_obj = credentials.Certificate(service_account_path)
    else:
        # 2) GOOGLE_APPLICATION_CREDENTIALS path present?
        adc_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
        if adc_path and os.path.exists(adc_path):
            try:
                cred_obj = credentials.Certificate(adc_path)
            except Exception:
                cred_obj = None
        else:
            cred_obj = None

    if cred_obj is None:
        logger.info("ℹ️ firebase_admin credentials not found, will use REST fallback")
        return False

    firebase_admin.initialize_app(cred_obj, {"databaseURL": database_url})
    logger.info(safe_get_messages().DB_FIREBASE_ADMIN_INITIALIZED_MSG)
    return True


class _SnapshotChild:
    def __init__(self, key: str, value: Any):
        messages = safe_get_messages(None)
        self._key = key
        self._value = value

    def key(self) -> str:
        return self._key

    def val(self) -> Any:
        return self._value


class _SnapshotCompat:
    """Pyrebase-like snapshot wrapper providing .val() and .each()."""

    def __init__(self, value: Any):
        self._value = value

    def val(self) -> Any:
        return self._value

    def each(self) -> List[_SnapshotChild] | None:
        if isinstance(self._value, dict):
            return [_SnapshotChild(k, v) for k, v in self._value.items()]
        return None


class FirebaseDBAdapter:
    """Adapter to mimic Pyrebase's chained .child().get().set() API on top of firebase_admin."""

    def __init__(self, path: str = "/"):
        self._path = path if path.startswith("/") else f"/{path}"

    def child(self, *path_parts: str) -> "FirebaseDBAdapter":
        path = self._path.rstrip("/")
        for part in path_parts:
            part = str(part).strip("/")
            if not part:
                continue
            path = f"{path}/{part}"
        return FirebaseDBAdapter(path)

    def _ref(self):
        messages = safe_get_messages(None)
        from firebase_admin import db as admin_db
        return admin_db.reference(self._path)

    def set(self, data: Any) -> None:
        if _local_fallback_active:
            return _get_local_fallback_child(self._path).set(data)
        try:
            return self._ref().set(data)
        except Exception as e:
            logger.error(f"❌ FirebaseAdmin set() failed, switching to local JSON: {e}")
            return _get_local_fallback_child(self._path).set(data)

    def get(self) -> _SnapshotCompat:
        if _local_fallback_active:
            return _get_local_fallback_child(self._path).get()
        try:
            value = self._ref().get()
            return _SnapshotCompat(value)
        except Exception as e:
            logger.error(f"❌ FirebaseAdmin get() failed, switching to local JSON: {e}")
            return _get_local_fallback_child(self._path).get()

    def push(self, data: Any):
        messages = safe_get_messages(None)
        # firebase_admin Reference has push in RTDB; return child key-compatible object
        if _local_fallback_active:
            return _get_local_fallback_child(self._path).push(data)
        try:
            ref = self._ref().push(data)
            return ref
        except Exception as e:
            logger.error(f"❌ FirebaseAdmin push() failed, switching to local JSON: {e}")
            return _get_local_fallback_child(self._path).push(data)

    def update(self, data: Dict[str, Any]) -> None:
        if _local_fallback_active:
            return _get_local_fallback_child(self._path).update(data)
        try:
            return self._ref().update(data)
        except Exception as e:
            logger.error(f"❌ FirebaseAdmin update() failed, switching to local JSON: {e}")
            return _get_local_fallback_child(self._path).update(data)

    def remove(self) -> None:
        if _local_fallback_active:
            return _get_local_fallback_child(self._path).remove()
        try:
            return self._ref().delete()
        except Exception as e:
            logger.error(f"❌ FirebaseAdmin remove() failed, switching to local JSON: {e}")
            return _get_local_fallback_child(self._path).remove()


# RTDB REST timeouts as a (connect, read) tuple. A flat 60s (or the 1200s
# used by the dump downloader) kept a request hanging for minutes during WG
# tunnel degradation; a short connect timeout plus a bounded retry recovers
# faster and fails fast on a dead network (issue #464).
_REST_TIMEOUT = (10, 30)
_REST_RETRY_DELAYS = (1.0, 3.0)  # backoff before attempt 2 and 3
_REST_TRANSIENT_ERRORS = (requests.exceptions.Timeout, requests.exceptions.ConnectionError)


def _rest_request(session, method: str, url: str, *, retry: bool = True, **kwargs):
    """Perform an RTDB REST call; retry idempotent calls on transient network errors."""
    kwargs.setdefault("timeout", _REST_TIMEOUT)
    delays = _REST_RETRY_DELAYS if retry else ()
    attempts = len(delays) + 1
    for attempt in range(1, attempts + 1):
        try:
            r = session.request(method, url, **kwargs)
            r.raise_for_status()
            return r
        except _REST_TRANSIENT_ERRORS as e:
            if attempt >= attempts:
                raise
            delay = delays[attempt - 1]
            logger.warning(
                f"Firebase REST {method} transient error (attempt {attempt}/{attempts}), "
                f"retrying in {delay:.0f}s: {type(e).__name__}"
            )
            time.sleep(delay)


class RestDBAdapter:
    """Pyrebase-like adapter using Firebase Realtime Database REST API with idToken.

    Важно: все дочерние адаптеры (child) разделяют одно общее состояние токенов,
    один requests.Session и один фоновой поток обновления токена.
    """

    def __init__(
        self,
        database_url: str,
        id_token: str,
        refresh_token: Optional[str],
        api_key: str,
        path: str = "/",
        *,
        _shared: Optional[dict] = None,
        _session: Optional[Session] = None,
        _start_refresher: bool = True,
        _is_child: bool = False,
    ):
        self._database_url = database_url.rstrip("/")
        self._api_key = api_key
        self._path = path if path.startswith("/") else f"/{path}"
        self._is_child = _is_child

        # Общее (shared) состояние между всеми child-экземплярами
        if _shared is None:
            self._shared = {
                "lock": threading.RLock(),
                "id_token": id_token,
                "refresh_token": refresh_token,
                "refresher_started": False,
            }
        else:
            self._shared = _shared

        # Общая сессия между всеми child-экземплярами
        if _session is None:
            from HELPERS.http_manager import get_managed_session
            # Use managed session for automatic cleanup
            self._session_manager = get_managed_session("firebase")
            self._session = self._session_manager.get_session()
        else:
            self._session = _session
            self._session_manager = None

        # Запускаем рефрешер токена только один раз (и только у корневого адаптера)
        if _start_refresher and self._shared.get("refresh_token"):
            with self._shared["lock"]:
                if not self._shared["refresher_started"]:
                    thread = threading.Thread(target=self._token_refresher, daemon=True)
                    thread.start()
                    self._shared["refresher_started"] = True

    def _token_refresher(self):
        messages = safe_get_messages(None)
        # Обновляем каждые ~50 минут
        while True:
            time.sleep(3000)
            try:
                url = f"https://securetoken.googleapis.com/v1/token?key={self._api_key}"
                with self._shared["lock"]:
                    refresh_token = self._shared.get("refresh_token")
                resp = self._session.post(url, data={
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                }, timeout=30)
                resp.raise_for_status()
                data = resp.json()
                with self._shared["lock"]:
                    self._shared["id_token"] = data.get("id_token", self._shared.get("id_token"))
                    self._shared["refresh_token"] = data.get("refresh_token", self._shared.get("refresh_token"))
                logger.info(safe_get_messages().DB_REST_ID_TOKEN_REFRESHED_MSG)
            except Exception as e:
                logger.error(safe_get_messages().DB_REST_TOKEN_REFRESH_ERROR_MSG.format(error=e))

    def _auth_params(self) -> Dict[str, str]:
        with self._shared["lock"]:
            token = self._shared.get("id_token")
        return {"auth": token}

    def child(self, *path_parts: str) -> "RestDBAdapter":
        path = self._path.rstrip("/")
        for part in path_parts:
            part = str(part).strip("/")
            if not part:
                continue
            path = f"{path}/{part}"
        # ВАЖНО: не запускаем новый рефрешер и переиспользуем shared и session
        return RestDBAdapter(
            self._database_url,
            self._shared.get("id_token"),
            self._shared.get("refresh_token"),
            self._api_key,
            path,
            _shared=self._shared,
            _session=self._session,
            _start_refresher=False,
            _is_child=True,
        )

    def _url(self) -> str:
        return f"{self._database_url}{self._path}.json"

    def set(self, data: Any) -> None:
        if _local_fallback_active:
            return _get_local_fallback_child(self._path).set(data)
        try:
            _rest_request(self._session, "PUT", self._url(), params=self._auth_params(), json=data)
        except Exception as e:
            logger.error(f"❌ Firebase REST set() failed, switching to local JSON: {e}")
            return _get_local_fallback_child(self._path).set(data)

    def update(self, data: Dict[str, Any]) -> None:
        if _local_fallback_active:
            return _get_local_fallback_child(self._path).update(data)
        try:
            _rest_request(self._session, "PATCH", self._url(), params=self._auth_params(), json=data)
        except Exception as e:
            logger.error(f"❌ Firebase REST update() failed, switching to local JSON: {e}")
            return _get_local_fallback_child(self._path).update(data)

    def remove(self) -> None:
        if _local_fallback_active:
            return _get_local_fallback_child(self._path).remove()
        try:
            _rest_request(self._session, "DELETE", self._url(), params=self._auth_params())
        except Exception as e:
            logger.error(f"❌ Firebase REST remove() failed, switching to local JSON: {e}")
            return _get_local_fallback_child(self._path).remove()

    def push(self, data: Any):
        if _local_fallback_active:
            return _get_local_fallback_child(self._path).push(data)
        try:
            parent_url = f"{self._database_url}{self._path}.json"
            # POST is not idempotent (creates a new key): no automatic retry
            r = _rest_request(self._session, "POST", parent_url, retry=False, params=self._auth_params(), json=data)
            return r.json()
        except Exception as e:
            logger.error(f"❌ Firebase REST push() failed, switching to local JSON: {e}")
            return _get_local_fallback_child(self._path).push(data)

    def get(self) -> _SnapshotCompat:
        if _local_fallback_active:
            return _get_local_fallback_child(self._path).get()
        try:
            r = _rest_request(self._session, "GET", self._url(), params=self._auth_params())
            return _SnapshotCompat(r.json())
        except Exception as e:
            logger.error(f"❌ Firebase REST get() failed, switching to local JSON: {e}")
            return _get_local_fallback_child(self._path).get()

    def close(self):
        messages = safe_get_messages(None)
        """Закрывает сетевые ресурсы только у корневого адаптера.
        Дети разделяют сессию и не должны её закрывать.
        """
        if self._is_child:
            return
        try:
            if hasattr(self, '_session') and self._session:
                for adapter in self._session.adapters.values():
                    if hasattr(adapter, 'poolmanager'):
                        pool = adapter.poolmanager
                        if hasattr(pool, 'clear'):
                            pool.clear()
                self._session.close()
                logger.info("✅ Firebase session closed successfully (root)")
        except Exception as e:
            logger.error(safe_get_messages().DB_ERROR_CLOSING_SESSION_MSG.format(error=e))

    def __del__(self):
        # Ничего не делаем у детей, чтобы не ломать общую сессию
        if not self._is_child and hasattr(self, '_session_manager') and self._session_manager:
            try:
                self._session_manager.close()
            except Exception:
                pass


# One lock per cache file shared by ALL LocalDBAdapter instances: every
# .child() creates a new adapter, so a per-instance lock serialized nothing and
# concurrent load-modify-save cycles interleaved (issue #316).
_local_file_locks: Dict[str, threading.RLock] = {}
_local_file_locks_guard = threading.Lock()


def _local_file_lock(cache_file: str) -> threading.RLock:
    key = os.path.abspath(cache_file)
    with _local_file_locks_guard:
        lock = _local_file_locks.get(key)
        if lock is None:
            lock = _local_file_locks[key] = threading.RLock()
        return lock


class LocalDBAdapter:
    """Локальный адаптер для работы с JSON файлом вместо Firebase.
    
    Имитирует API Pyrebase для совместимости с существующим кодом.
    Все операции чтения/записи выполняются с локальным JSON файлом.
    """
    
    def __init__(self, cache_file: str, path: str = "/"):
        self._cache_file = cache_file
        self._path = path if path.startswith("/") else f"/{path}"
        self._lock = _local_file_lock(cache_file)
        with self._lock:
            self._ensure_cache_file()
    
    def _ensure_cache_file(self):
        """Создает файл кэша если его нет."""
        if not os.path.exists(self._cache_file):
            from HELPERS.atomic_io import atomic_write_json
            atomic_write_json(self._cache_file, {}, ensure_ascii=False, indent=2)
    
    def _mirror(self):
        """cache_db keeps dump.json in memory (firebase_cache) and rewrites the whole
        file from it. Writing the file behind its back made the next sync drop
        those writes (e.g. users added by check_user). Once the mirror is loaded,
        operate on that same dict and persist through cache_db."""
        import sys
        if os.path.abspath(self._cache_file) != os.path.abspath(getattr(Config, "FIREBASE_CACHE_FILE", "dump.json")):
            return None
        cdb = sys.modules.get("DATABASE.cache_db")
        if cdb is None or not getattr(cdb, "_mirror_loaded", False):
            return None
        return cdb

    def _load_cache(self) -> Dict[str, Any]:
        """Загружает данные из JSON файла."""
        cdb = self._mirror()
        if cdb is not None:
            return cdb.firebase_cache
        try:
            if os.path.exists(self._cache_file):
                with open(self._cache_file, 'r', encoding='utf-8') as f:
                    return json.load(f)
            return {}
        except Exception as e:
            logger.error(f"Ошибка загрузки локального кэша: {e}")
            return {}
    
    def _save_cache(self, data: Dict[str, Any]) -> None:
        """Сохраняет данные в JSON файл."""
        # Atomic (tmp + os.replace): dump.json is read concurrently by the
        # stats collector / dashboard, and a plain open('w') exposed or left
        # behind a truncated file on Errno 122 (issue #316).
        cdb = self._mirror()
        if cdb is not None and data is cdb.firebase_cache:
            cdb._sync_local_cache_to_file()
            return
        from HELPERS.atomic_io import atomic_write_json
        try:
            atomic_write_json(self._cache_file, data, ensure_ascii=False, indent=2)
        except (OSError, TypeError, ValueError) as e:
            logger.error(f"Ошибка сохранения локального кэша: {e}")
            raise
    
    def _get_path_value(self, data: Dict[str, Any], path: str) -> Any:
        """Получает значение по пути в словаре."""
        if path == "/" or not path:
            return data
        parts = [p for p in path.strip("/").split("/") if p]
        current = data
        for part in parts:
            if isinstance(current, dict) and part in current:
                current = current[part]
            else:
                return None
        return current
    
    def _set_path_value(self, data: Dict[str, Any], path: str, value: Any) -> None:
        """Устанавливает значение по пути в словаре."""
        if path == "/" or not path:
            if isinstance(value, dict):
                data.update(value)
            else:
                raise ValueError("Корневой путь должен быть словарем")
            return
        
        parts = [p for p in path.strip("/").split("/") if p]
        current = data
        for i, part in enumerate(parts[:-1]):
            if part not in current or not isinstance(current[part], dict):
                current[part] = {}
            current = current[part]
        current[parts[-1]] = value
    
    def _remove_path_value(self, data: Dict[str, Any], path: str) -> None:
        """Удаляет значение по пути в словаре."""
        if path == "/" or not path:
            data.clear()
            return
        
        parts = [p for p in path.strip("/").split("/") if p]
        current = data
        for i, part in enumerate(parts[:-1]):
            if isinstance(current, dict) and part in current:
                current = current[part]
            else:
                return  # Путь не существует
        if isinstance(current, dict) and parts[-1] in current:
            del current[parts[-1]]
    
    def child(self, *path_parts: str) -> "LocalDBAdapter":
        """Создает дочерний адаптер с расширенным путем."""
        path = self._path.rstrip("/")
        for part in path_parts:
            part = str(part).strip("/")
            if not part:
                continue
            path = f"{path}/{part}"
        return LocalDBAdapter(self._cache_file, path)
    
    def set(self, data: Any) -> None:
        """Устанавливает значение по текущему пути."""
        with self._lock:
            cache = self._load_cache()
            self._set_path_value(cache, self._path, data)
            self._save_cache(cache)
    
    def update(self, data: Dict[str, Any]) -> None:
        """Обновляет значения по текущему пути."""
        with self._lock:
            cache = self._load_cache()
            current = self._get_path_value(cache, self._path)
            if isinstance(current, dict):
                current.update(data)
                self._set_path_value(cache, self._path, current)
            else:
                self._set_path_value(cache, self._path, data)
            self._save_cache(cache)
    
    def remove(self) -> None:
        """Удаляет значение по текущему пути."""
        with self._lock:
            cache = self._load_cache()
            self._remove_path_value(cache, self._path)
            self._save_cache(cache)
    
    def push(self, data: Any):
        """Добавляет данные в список (генерирует ключ как timestamp)."""
        with self._lock:
            cache = self._load_cache()
            current = self._get_path_value(cache, self._path)
            if not isinstance(current, dict):
                current = {}
            key = str(int(time.time() * 1000))  # timestamp в миллисекундах
            current[key] = data
            self._set_path_value(cache, self._path, current)
            self._save_cache(cache)
            return key
    
    def get(self) -> _SnapshotCompat:
        """Получает значение по текущему пути."""
        with self._lock:
            cache = self._load_cache()
            value = self._get_path_value(cache, self._path)
            return _SnapshotCompat(value)
    
    def close(self):
        """Закрывает адаптер (для локального режима ничего не делает)."""
        pass


class SqlDBAdapter:
    """Pyrebase-like adapter over SqlTreeStore (USE_FIREBASE = False, DB_ENGINE = sqlite/postgres).

    Errors are logged and swallowed like the Firebase adapters do (callers were
    written against an API that never raises); reads then return an empty
    snapshot. There is no fallback to dump.json: a second, silently diverging
    copy of the data is worse than a logged failed write.
    """

    def __init__(self, store, path: str = "/"):
        self._store = store
        self._path = path if path.startswith("/") else f"/{path}"

    def child(self, *path_parts: str) -> "SqlDBAdapter":
        path = self._path.rstrip("/")
        for part in path_parts:
            part = str(part).strip("/")
            if not part:
                continue
            path = f"{path}/{part}"
        return SqlDBAdapter(self._store, path)

    def get(self) -> _SnapshotCompat:
        try:
            return _SnapshotCompat(self._store.get(self._path))
        except Exception as e:
            logger.error(f"❌ DB get({self._path}) failed: {type(e).__name__}: {e}")
            return _SnapshotCompat(None)

    def set(self, data: Any) -> None:
        try:
            self._store.set(self._path, data)
        except Exception as e:
            logger.error(f"❌ DB set({self._path}) failed: {type(e).__name__}: {e}")

    def update(self, data: Dict[str, Any]) -> None:
        try:
            self._store.update(self._path, data)
        except Exception as e:
            logger.error(f"❌ DB update({self._path}) failed: {type(e).__name__}: {e}")

    def remove(self) -> None:
        try:
            self._store.remove(self._path)
        except Exception as e:
            logger.error(f"❌ DB remove({self._path}) failed: {type(e).__name__}: {e}")

    def push(self, data: Any):
        try:
            return {"name": self._store.push(self._path, data)}
        except Exception as e:
            logger.error(f"❌ DB push({self._path}) failed: {type(e).__name__}: {e}")
            return None

    def close(self):
        pass


_sql_store = None


def get_sql_store():
    """The SqlTreeStore in use, or None when the bot runs on Firebase / dump.json."""
    return _sql_store


def _open_sql_store(engine: str):
    """Connect with retries: a remote DB that is briefly unreachable at boot must
    not make the bot fall back to a local file."""
    from DATABASE.sql_store import open_store_from_config
    deadline = time.time() + float(getattr(Config, "DB_CONNECT_WAIT_SECONDS", 60))
    attempt = 0
    while True:
        attempt += 1
        try:
            store = open_store_from_config(Config, engine)
            store.ping()
            return store
        except Exception as e:
            if time.time() >= deadline:
                raise RuntimeError(f"{engine} database is unreachable: {type(e).__name__}: {e}") from e
            logger.warning(f"⏳ {engine} database not ready (attempt {attempt}): {type(e).__name__}: {e}")
            time.sleep(min(10, 2 * attempt))


# ------------------------------------------------------------------------------
# Глобальный фолбэк на локальный JSON (dump.json), если Firebase недоступен
# ------------------------------------------------------------------------------

_fallback_lock = threading.RLock()
_local_fallback_active = False
_local_fallback_root = None  # type: ignore[var-annotated]


def _get_local_fallback_root():
    """
    Возвращает (и лениво создаёт) корневой LocalDBAdapter.
    Одновременно переключает конфиг в режим USE_FIREBASE = False.
    """
    global _local_fallback_root, _local_fallback_active
    with _fallback_lock:
        if _local_fallback_root is None:
            cache_file = getattr(Config, "FIREBASE_CACHE_FILE", "dump.json")
            _local_fallback_root = LocalDBAdapter(cache_file, "/")
            logger.info(f"✅ Активирован локальный режим БД (fallback, файл: {cache_file})")
        _local_fallback_active = True
        from DATABASE.db_mode import set_active_engine, JSON
        set_active_engine(JSON)
        try:
            setattr(Config, "USE_FIREBASE", False)
        except Exception:
            # В ранней инициализации Config может быть защищён
            pass
        return _local_fallback_root


def _get_local_fallback_child(path: str):
    """
    Возвращает LocalDBAdapter, указывающий на тот же путь, что и оригинальный
    Firebase/REST адаптер (self._path).
    """
    root = _get_local_fallback_root()
    adapter = root
    for part in path.strip("/").split("/"):
        part = part.strip("/")
        if not part:
            continue
        adapter = adapter.child(part)
    return adapter


# Initialize db adapter (Firebase admin / REST, dump.json, SQLite or PostgreSQL)
from DATABASE.db_mode import configured_engine, FIREBASE as _ENGINE_FIREBASE, JSON as _ENGINE_JSON
_engine = configured_engine()
use_firebase = _engine == _ENGINE_FIREBASE
if _engine not in (_ENGINE_FIREBASE, _ENGINE_JSON):
    # SQL engines: no silent fallback to dump.json (see SqlDBAdapter)
    _sql_store = _open_sql_store(_engine)
    db = SqlDBAdapter(_sql_store, "/")
    logger.info(f"✅ Database engine: {_engine}")
else:
    try:
        if not use_firebase:
            # Локальный режим - используем JSON файл
            cache_file = getattr(Config, "FIREBASE_CACHE_FILE", "dump.json")
            db = LocalDBAdapter(cache_file, "/")
            logger.info(f"✅ Локальный режим активирован (кэш: {cache_file})")
        else:
            # Firebase режим - используем облачную базу
            use_admin = _init_firebase_admin_if_needed()
            if use_admin:
                db = FirebaseDBAdapter("/")
            else:
                database_url = _get_database_url()
                api_key = getattr(Config, "FIREBASE_CONF", {}).get("apiKey")
                if not api_key:
                    raise RuntimeError("FIREBASE_CONF.apiKey отсутствует — нужен для REST аутентификации")
                # Sign in via REST using managed session
                from HELPERS.http_manager import get_managed_session

                auth_manager = get_managed_session("firebase-auth")
                auth_session = auth_manager.get_session()
                try:
                    auth_url = f"https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword?key={api_key}"
                    resp = auth_session.post(
                        auth_url,
                        json={
                            "email": getattr(Config, "FIREBASE_USER", None),
                            "password": getattr(Config, "FIREBASE_PASSWORD", None),
                            "returnSecureToken": True,
                        },
                        timeout=60,
                    )
                    resp.raise_for_status()
                    payload = resp.json()
                    id_token = payload.get("idToken")
                    refresh_token = payload.get("refreshToken")
                    if not id_token:
                        raise RuntimeError("Не удалось получить idToken через REST аутентификацию")
                    logger.info("✅ REST Firebase auth successful")
                    db = RestDBAdapter(database_url, id_token, refresh_token, api_key, "/")
                finally:
                    auth_manager.close()
    except Exception as e:
        # Любая ошибка инициализации Firebase — мягко падаем в локальный режим
        logger.error(f"❌ Ошибка инициализации Firebase, включаю локальный режим: {e}")
        db = _get_local_fallback_root()

db = wrap_db_adapter(db)


def db_child_by_path(db_adapter, path: str):
    """Создает дочерний адаптер по пути (работает с любым типом адаптера)."""
    for part in path.strip("/").split("/"):
        db_adapter = db_adapter.child(part)
    return db_adapter


def _user_list_has(list_name: str, user_id) -> bool:
    """True if bot/<BOT>/<list_name>/<user_id> exists.

    One key lookup instead of fetching the whole list: with Firebase every
    message used to download users (~2k) and blocked_users (~3.5k) in full,
    up to ~90 s each over a degraded network, on the handler thread.
    """
    key = str(user_id)
    from DATABASE.db_mode import is_json
    if is_json():
        from DATABASE.cache_db import get_from_local_cache
        data = get_from_local_cache(["bot", Config.BOT_NAME_FOR_USERS, list_name])
        return isinstance(data, dict) and key in data
    if _sql_store is not None:
        try:
            return _sql_store.exists(["bot", Config.BOT_NAME_FOR_USERS, list_name, key])
        except Exception as e:
            logger.error(f"❌ DB lookup {list_name}/{key} failed: {type(e).__name__}: {e}")
            return False
    return db.child("bot").child(Config.BOT_NAME_FOR_USERS).child(list_name).child(key).get().val() is not None


# Cheking Users are in Main User Directory in DB
def check_user(message):
    user_id_str = str(message.chat.id)

    # Create The User Folder Inside The "Users" Directory
    user_dir = os.path.join("users", user_id_str)
    create_directory(user_dir)

    # Updated path for cookie.txt
    cookie_src = os.path.join(os.getcwd(), "cookies", "cookie.txt")
    cookie_dest = os.path.join(user_dir, os.path.basename(Config.COOKIE_FILE_PATH))

    # Copy Cookie.txt to the User's Folder if Not Already Present
    if os.path.exists(cookie_src) and not os.path.exists(cookie_dest):
        import shutil
        shutil.copy(cookie_src, cookie_dest)

    # Register the User in the Database if Not Already Registered
    if not _user_list_has("users", user_id_str):
        data = {"ID": message.chat.id, "timestamp": math.floor(time.time())}
        db.child("bot").child(Config.BOT_NAME_FOR_USERS).child("users").child(user_id_str).set(data)


# Checking user is Ignored or not
def is_user_ignored(message):
    """
    Проверяет, игнорируется ли пользователь.
    Игнорируемые пользователи не получают никаких ответов от бота.
    """
    return _user_list_has("ignored_users", int(message.chat.id))

# Checking user is Blocked or not
def is_user_blocked(message, *, notify=True):
    user_id = int(message.chat.id)
    # Список разблокированных пользователей имеет приоритет
    if _user_list_has("unblocked_users", user_id):
        return False
    if _user_list_has("blocked_users", user_id):
        if notify:
            send_to_all(message, safe_get_messages(message.chat.id).DB_USER_BANNED_MSG)
        return True
    return False


def _build_stats_metadata(message) -> dict:
    metadata = {}
    user = getattr(message, "from_user", None) or getattr(message, "chat", None)
    if user:
        metadata["first_name"] = getattr(user, "first_name", None)
        metadata["last_name"] = getattr(user, "last_name", None)
        metadata["username"] = getattr(user, "username", None)
        metadata["language_code"] = getattr(user, "language_code", None)
    return {k: v for k, v in metadata.items() if v}


def write_logs(message, video_url, video_title):
    messages = safe_get_messages(message.chat.id)
    ts = str(math.floor(time.time()))
    data = {"ID": str(message.chat.id), "timestamp": ts,
            "name": message.chat.first_name, "urls": str(video_url), "title": video_title}
    db.child("bot").child(Config.BOT_NAME_FOR_USERS).child("logs").child(str(message.chat.id)).child(str(ts)).set(data)
    logger.info(safe_get_messages().DB_LOG_FOR_USER_ADDED_MSG)
    try:
        emit_download_event(
            user_id=int(message.chat.id),
            url=str(video_url),
            title=str(video_title),
            timestamp=int(ts),
            metadata=_build_stats_metadata(message),
        )
    except Exception as exc:
        logger.debug(f"[stats] failed to emit download event: {exc}")


# ####################################################################################
# Initialize minimal structure
use_firebase = getattr(Config, 'USE_FIREBASE', True)
_format = {"ID": '0', "timestamp": math.floor(time.time())}
try:
    db.child("bot").child(Config.BOT_NAME_FOR_USERS).child("users").child("0").set(_format)
    db.child("bot").child(Config.BOT_NAME_FOR_USERS).child("blocked_users").child("0").set(_format)
    db.child("bot").child(Config.BOT_NAME_FOR_USERS).child("unblocked_users").child("0").set(_format)
    messages = safe_get_messages(None)
    if use_firebase:
        logger.info(safe_get_messages().DB_DATABASE_CREATED_MSG)
    else:
        logger.info("✅ Локальная база данных инициализирована")
except Exception as e:
    messages = safe_get_messages(None)
    if use_firebase:
        logger.error(safe_get_messages().DB_ERROR_INITIALIZING_BASE_MSG.format(error=e))
    else:
        logger.error(f"Ошибка инициализации локальной базы данных: {e}")

starting_point.append(time.time())
messages = safe_get_messages(None)
logger.info(safe_get_messages().DB_BOT_STARTED_MSG)
