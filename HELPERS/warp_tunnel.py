"""Per-task Cloudflare WARP tunnels (WARP_PER_TASK = True).

The bot itself (Telegram, Firebase, localhost services) uses the server's
direct internet connection. Every user task (one handler run: a link, a
quality click, /img, /link, /list, /cookie ...) that reaches an external site
gets its own WARP tunnel: a private wireproxy process (userspace WireGuard, no
routes, no interfaces) exposing an HTTP proxy on a local port. Each new
WireGuard session gets a new Cloudflare egress IPv6, the tunnel is shared by
nothing else, and it is shut down when the task ends — so a banned egress or a
dropped tunnel never affects Telegram or other users' downloads.

Hooks (install_hooks) route traffic into the current task's tunnel without
touching every call site:
  * every yt_dlp.YoutubeDL created without an explicit proxy;
  * gallery-dl library mode (config key "proxy");
  * requests made inside a task to external hosts (localhost, private
    networks, Telegram, Firebase/Google APIs stay direct).
An explicitly chosen proxy (/proxy, PROXY_* domain lists) always wins.

Tunnels start lazily on the first external request of a task, so tasks served
from the cache never start one. Calls outside any task (rare background paths)
use one shared fallback tunnel, never the server IP.
"""
from __future__ import annotations

import atexit
import collections
import concurrent.futures
import contextlib
import ipaddress
import os
import signal
import socket
import subprocess
import threading
import time
import urllib.request
from typing import Dict, Optional
from urllib.parse import urlsplit

from HELPERS.logger import logger

_DEFAULTS = {
    "WARP_PER_TASK": False,
    "WARP_WIREPROXY_BIN": "/usr/local/bin/wireproxy",
    "WARP_PROFILES_DIR": "CONFIG/warp",
    "WARP_ENDPOINT": "162.159.192.1:2408",
    "WARP_DNS": "1.1.1.1, 2606:4700:4700::1111",
    "WARP_PROXY_HOST": "127.0.0.1",
    "WARP_MAX_TUNNELS": 40,
    "WARP_SLOT_WAIT_SECONDS": 30,
    "WARP_STARTUP_TIMEOUT": 10,
    "WARP_PROBE_URL": "https://www.cloudflare.com/cdn-cgi/trace",
    "WARP_RUNTIME_DIR": ".warp-run",
    "WARP_DIRECT_HOSTS": (),
    "WARP_REROLL_ATTEMPTS": 3,       # tries to get an egress not used a moment ago
    "WARP_RECENT_EGRESS": 256,       # how many latest egress IPs / prefixes are remembered
    "WARP_SHARED_MAX_AGE": 120,      # shared (no-task) tunnel gets a new IP after this many seconds
}
_DIRECT_SUFFIXES = (
    "localhost", "telegram.org", "t.me", "telegram.me", "firebaseio.com",
    "firebasedatabase.app", "googleapis.com", "cloudflareclient.com",
)


def _cfg(name):
    try:
        from CONFIG.config import Config
        return getattr(Config, name, _DEFAULTS[name])
    except Exception:
        return _DEFAULTS[name]


def enabled() -> bool:
    return bool(_cfg("WARP_PER_TASK"))


# --------------------------------------------------------------------- process spawning
# PR_SET_PDEATHSIG is tied to the thread that forks; spawning from one
# long-lived thread makes every tunnel die with the bot (even on SIGKILL) and
# never with a short-lived worker thread.
_spawner = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="warp-spawn")


def _pdeathsig():  # runs in the child before exec
    try:
        import ctypes
        ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG
    except Exception:
        pass


def _spawn(argv, log_path):
    def run():
        log = open(log_path, "ab")
        try:
            return subprocess.Popen(
                argv, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                preexec_fn=_pdeathsig if os.name == "posix" else None, close_fds=True,
            )
        finally:
            log.close()
    return _spawner.submit(run).result(timeout=15)


def _runtime_dir() -> str:
    path = os.path.abspath(str(_cfg("WARP_RUNTIME_DIR")))
    os.makedirs(path, mode=0o700, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def _free_port(host: str) -> int:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return s.getsockname()[1]


# --------------------------------------------------------------------- profiles
def _read_profile(path: str) -> Dict[str, Dict[str, str]]:
    """Parse a wgcf-profile.conf (INI-like, keys may repeat-free)."""
    sections: Dict[str, Dict[str, str]] = {}
    current = None
    with open(path, encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("[") and line.endswith("]"):
                current = sections.setdefault(line[1:-1].strip().lower(), {})
            elif "=" in line and current is not None:
                k, v = line.split("=", 1)
                current[k.strip().lower()] = v.strip()
    for need in (("interface", "privatekey"), ("interface", "address"), ("peer", "publickey")):
        if need[1] not in sections.get(need[0], {}):
            raise ValueError(f"{path}: missing {need[0]}.{need[1]}")
    return sections


# --------------------------------------------------------------------- egress history
# Cloudflare hands out the egress address per WireGuard session; two sessions
# in a row can land on the same address or inside the same /64. A repeat would
# put two "different" tasks on one IP for YouTube, so it is re-rolled.
_recent_lock = threading.Lock()
_recent_ips: "collections.deque[str]" = collections.deque()
_recent_nets: "collections.deque[str]" = collections.deque()


def _net64(ip: str) -> str:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if addr.version == 6:
        return str(ipaddress.ip_network((int(addr) >> 64 << 64, 64)))
    return str(addr)


def _egress_is_fresh(ip: Optional[str]) -> bool:
    if not ip:
        return True
    with _recent_lock:
        return ip not in _recent_ips and _net64(ip) not in _recent_nets


def _remember_egress(ip: Optional[str]) -> None:
    if not ip:
        return
    limit = max(8, int(_cfg("WARP_RECENT_EGRESS")))
    with _recent_lock:
        for dq, value in ((_recent_ips, ip), (_recent_nets, _net64(ip))):
            dq.append(value)
            while len(dq) > limit:
                dq.popleft()


_profiles_cache = {"mtime": None, "list": []}
_profile_rr = [0]
_profile_lock = threading.Lock()


def _next_profile() -> Dict[str, Dict[str, str]]:
    folder = os.path.abspath(str(_cfg("WARP_PROFILES_DIR")))
    with _profile_lock:
        try:
            files = sorted(os.path.join(folder, n) for n in os.listdir(folder) if n.endswith(".conf"))
        except FileNotFoundError:
            files = []
        stamp = tuple((p, os.path.getmtime(p)) for p in files)
        if stamp != _profiles_cache["mtime"]:
            parsed = []
            for p in files:
                try:
                    parsed.append(_read_profile(p))
                except Exception as e:
                    logger.error(f"[WARP] bad profile {p}: {e}")
            _profiles_cache.update(mtime=stamp, list=parsed)
        profiles = _profiles_cache["list"]
        if not profiles:
            raise RuntimeError(f"no WARP profiles (*.conf) in {folder}; see docs/WARP_PER_TASK.md")
        profile = profiles[_profile_rr[0] % len(profiles)]
        _profile_rr[0] += 1
        return profile


# --------------------------------------------------------------------- tunnel
# A WireGuard session either answers within about half a second or, as a rule,
# never does (DE: 4 of 2394 good sessions needed more than 3 s, while about a
# third of all sessions never came up). A silent session is therefore replaced
# early instead of burning the whole WARP_STARTUP_TIMEOUT on it.
_SESSION_SECONDS = 3.0
_SESSION_REPLACEMENTS = 2


class TunnelNotReady(RuntimeError):
    """wireproxy runs, but its WireGuard session passes no traffic."""


class Tunnel:
    """One wireproxy process = one WireGuard session = one egress IP."""

    def __init__(self, label: str):
        self.label = label
        self.host = str(_cfg("WARP_PROXY_HOST"))
        self.port = _free_port(self.host)
        self.proc: Optional[subprocess.Popen] = None
        self.egress: Optional[str] = None
        self.started_at = 0.0
        self.startup_ms = 0.0
        name = f"t{self.port}"
        self._conf = os.path.join(_runtime_dir(), f"{name}.conf")
        self._log = os.path.join(_runtime_dir(), f"{name}.log")

    @property
    def url(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"http://{host}:{self.port}"

    def _write_conf(self) -> None:
        p = _next_profile()
        i, peer = p["interface"], p["peer"]
        lines = [
            "[Interface]",
            f"PrivateKey = {i['privatekey']}",
            f"Address = {i['address']}",
            f"DNS = {_cfg('WARP_DNS')}",
            f"MTU = {i.get('mtu', '1280')}",
            "",
            "[Peer]",
            f"PublicKey = {peer['publickey']}",
            f"Endpoint = {_cfg('WARP_ENDPOINT') or peer.get('endpoint')}",
            "",
            "[http]",
            f"BindAddress = {self.host}:{self.port}" if ":" not in self.host else f"BindAddress = [{self.host}]:{self.port}",
            "",
        ]
        fd = os.open(self._conf, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write("\n".join(lines))

    def start(self) -> "Tunnel":
        """Start a tunnel whose egress was not seen among the latest ones.

        WARP_STARTUP_TIMEOUT is the budget of the whole call. A fresh egress is
        only a preference: once a session was lost, the next working one is kept.
        """
        rerolls = max(0, int(_cfg("WARP_REROLL_ATTEMPTS")))
        budget = float(_cfg("WARP_STARTUP_TIMEOUT"))
        deadline = time.monotonic() + budget
        # Giving up a working session needs time for a lost one plus a recovery.
        reserve = min(2 * _SESSION_SECONDS, 0.6 * budget)
        rolled = lost = 0
        try:
            while True:
                left = max(0.0, deadline - time.monotonic())
                try:
                    # The last replacement gets all the time that is left.
                    self._start_once(left if lost >= _SESSION_REPLACEMENTS else min(_SESSION_SECONDS, left))
                except TunnelNotReady as e:
                    lost += 1
                    if lost > _SESSION_REPLACEMENTS or time.monotonic() >= deadline:
                        raise
                    logger.info(f"[WARP] {self.label}: {e}; replacing the session")
                    continue
                fresh = _egress_is_fresh(self.egress)
                if fresh or lost or rolled >= rerolls or deadline - time.monotonic() < reserve:
                    if not fresh:
                        logger.warning(f"[WARP] {self.label}: egress {self.egress} repeats a recent one "
                                       f"after {rolled} re-rolls")
                    _remember_egress(self.egress)
                    return self
                rolled += 1
                logger.info(f"[WARP] {self.label}: egress {self.egress} was used recently, re-rolling")
                self._kill()
        except Exception:
            # A failed startup never enters _active, so nobody else will
            # dispose of its process and key file. Clean up here.
            try:
                self.stop()
            except Exception:
                logger.warning("[WARP] failed-start cleanup did not complete")
            raise

    def _start_once(self, timeout: Optional[float] = None) -> "Tunnel":
        timeout = float(_cfg("WARP_STARTUP_TIMEOUT")) if timeout is None else timeout
        self.egress = None
        self._write_conf()
        t0 = time.monotonic()
        self.proc = _spawn([str(_cfg("WARP_WIREPROXY_BIN")), "-c", self._conf, "-s"], self._log)
        deadline = t0 + timeout
        last_err = None
        while (remaining := deadline - time.monotonic()) > 0:
            if self.proc.poll() is not None:
                raise RuntimeError(f"wireproxy exited with {self.proc.returncode}: {self._tail_log()}")
            try:
                # A final 3s HTTP probe used to begin at ~9.5s, overshooting
                # WARP_STARTUP_TIMEOUT. Limit each probe to the remaining budget.
                self.egress = self._probe(timeout=min(3.0, remaining))
                self.started_at = time.monotonic()
                self.startup_ms = (self.started_at - t0) * 1000
                return self
            except Exception as e:
                last_err = e
                time.sleep(max(0.0, min(0.1, deadline - time.monotonic())))
        self._kill()
        raise TunnelNotReady(f"WARP tunnel not ready in {timeout:.0f}s: {last_err}")

    def _probe(self, timeout: float = 3.0) -> Optional[str]:
        probe = _cfg("WARP_PROBE_URL")
        if not probe:
            with socket.create_connection((self.host, self.port), timeout=min(1.0, timeout)):
                return None
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": self.url, "https": self.url}))
        with opener.open(probe, timeout=timeout) as r:
            body = r.read(4096).decode("utf-8", "replace")
        for line in body.splitlines():
            if line.startswith("ip="):
                return line[3:].strip()
        return None

    def _tail_log(self) -> str:
        try:
            with open(self._log, "rb") as f:
                return f.read()[-400:].decode("utf-8", "replace").strip()
        except OSError:
            return ""

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def accepting(self) -> bool:
        """The proxy port really takes connections, not just a live process.

        A wireproxy process can outlive its listener (seen on DE: hours of
        "Connection refused" to a tunnel whose process never exited), and every
        caller would keep handing that dead URL to yt-dlp.
        """
        if not self.alive():
            return False
        family = socket.AF_INET6 if ":" in self.host else socket.AF_INET
        try:
            with socket.socket(family, socket.SOCK_STREAM) as s:
                s.settimeout(1)
                s.connect((self.host, self.port))
            return True
        except OSError:
            return False

    def _kill(self) -> None:
        proc, self.proc = self.proc, None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)

    def stop(self) -> None:
        self._kill()
        for path in (self._conf, self._log):
            try:
                os.unlink(path)
            except OSError:
                pass

    def restart(self) -> "Tunnel":
        """New WireGuard session (= new egress IP) on the same proxy port."""
        self._kill()
        return self.start()


# --------------------------------------------------------------------- task scopes
_active: Dict[int, Tunnel] = {}
_active_lock = threading.Lock()
_slots: Optional[threading.BoundedSemaphore] = None
_local = threading.local()
_shared: Dict[str, Tunnel] = {}
_shared_lock = threading.Lock()


def _slot_sem() -> threading.BoundedSemaphore:
    global _slots
    if _slots is None:
        with _active_lock:
            if _slots is None:
                _slots = threading.BoundedSemaphore(int(_cfg("WARP_MAX_TUNNELS")))
    return _slots


def _usable(tunnel: "Tunnel") -> bool:
    # Test doubles expose alive() only; the real Tunnel also checks its port.
    check = getattr(tunnel, "accepting", None)
    return check() if check is not None else tunnel.alive()


class TaskScope:
    def __init__(self, label: str):
        self.label = label
        self.tunnel: Optional[Tunnel] = None
        self._has_slot = False
        self._lock = threading.Lock()
        self.opened = time.monotonic()
        self.rotations = 0
        self._recovery_after_rotation = False
        self._fallback_only = False
        self._fallback_direct = False

    def _fallback(self) -> Optional[str]:
        # Keep the existing shared/direct fallback order, but don't restart a
        # failed private tunnel for every HTTP request in this same task.
        self._fallback_only = True
        if self._fallback_direct:
            return None
        url = _shared_proxy_url()
        if url is None:
            # Avoid changing a chosen direct fallback route halfway through a
            # download. A new handler/task will independently try WARP again.
            self._fallback_direct = True
        return url

    def proxy_url(self) -> Optional[str]:
        with self._lock:
            if self.tunnel is not None and _usable(self.tunnel):
                return self.tunnel.url
            if self._fallback_only:
                return self._fallback()
            attempts_left = 2
            if self.tunnel is not None:  # died (or lost its port): same port, new session
                # A rotation already attempted a start. Allow one recovery,
                # rather than restart + two more fresh tunnels on top of it.
                attempts_left = 0 if self._recovery_after_rotation else 1
                try:
                    url = self.tunnel.restart().url
                    self._recovery_after_rotation = False
                    return url
                except Exception as e:
                    logger.warning(f"[WARP] restart for {self.label} failed: {e}")
                    self._release()
                    if not attempts_left:
                        return self._fallback()
            if not self._has_slot:
                self._has_slot = _slot_sem().acquire(timeout=float(_cfg("WARP_SLOT_WAIT_SECONDS")))
                if not self._has_slot:
                    logger.warning(f"[WARP] all {_cfg('WARP_MAX_TUNNELS')} tunnels busy; {self.label} uses the shared tunnel")
                    # Slot pressure is not an actual startup failure.
                    return _shared_proxy_url()
            for attempt in range(1, attempts_left + 1):
                try:
                    tunnel = Tunnel(self.label).start()
                    with _active_lock:
                        _active[id(tunnel)] = tunnel
                        active = len(_active)
                    self.tunnel = tunnel
                    logger.info(f"[WARP] tunnel up for {self.label} in {tunnel.startup_ms:.0f} ms, "
                                f"egress={tunnel.egress or '?'} (active={active})")
                    return tunnel.url
                except Exception as e:
                    logger.warning(f"[WARP] tunnel for {self.label} failed (attempt {attempt}/{attempts_left}): {e}")
            self._release()
            return self._fallback()

    def rotate(self, reason: str = "") -> Optional[str]:
        """Give this task a new egress IP (same proxy URL); other tasks are untouched.

        Returns the new egress ("?" when the probe is off), None if the task has
        no tunnel yet (the first request will start a fresh one anyway) or the
        restart failed. Never call it between extracting a YouTube URL and
        downloading it: the media URLs are bound to the egress that got them.
        """
        with self._lock:
            if self.tunnel is None or not self.tunnel.alive():
                # proxy_url owns recovery of a dead tunnel. Repeated rotate
                # calls must not independently repeat the same startup wait.
                return None
            old = self.tunnel.egress
            try:
                self.tunnel.restart()
            except Exception as e:
                # restart() killed the old process before attempting a new one.
                # It is NOT a usable old egress; proxy_url may recover once.
                self._recovery_after_rotation = True
                logger.warning(f"[WARP] rotate for {self.label} failed: {e}")
                return None
            self._recovery_after_rotation = False
            self.rotations += 1
            logger.info(f"[WARP] rotated {self.label} ({reason or 'retry'}): {old} -> {self.tunnel.egress}")
            return self.tunnel.egress or "?"

    def _release(self) -> None:
        if self.tunnel is not None:
            with _active_lock:
                _active.pop(id(self.tunnel), None)
            self.tunnel.stop()
            self.tunnel = None
        if self._has_slot:
            self._has_slot = False
            _slot_sem().release()

    def close(self) -> None:
        with self._lock:
            had = self.tunnel
            egress = had.egress if had else None
            self._release()
        if had is not None:
            logger.info(f"[WARP] tunnel down for {self.label} after {time.monotonic() - self.opened:.0f}s "
                        f"(egress={egress or '?'}, rotations={self.rotations}, active={len(_active)})")


@contextlib.contextmanager
def task_scope(label: str):
    """Everything the current thread does inside gets one private WARP tunnel
    (started on first use, stopped on exit). Nested scopes reuse the outer one."""
    if not enabled() or getattr(_local, "scope", None) is not None:
        yield getattr(_local, "scope", None)
        return
    scope = TaskScope(label)
    _local.scope = scope
    _local.force_direct = False  # reset per-task WARP bypass flag
    try:
        yield scope
    finally:
        _local.scope = None
        _local.force_direct = False
        scope.close()


def set_force_direct(flag: bool = True):
    """Bypass WARP for the rest of the current task (e.g. gallery-dl was
    configured with proxy="" for a direct host such as vk.com)."""
    _local.force_direct = bool(flag)


def is_force_direct() -> bool:
    return bool(getattr(_local, "force_direct", False))


def current_scope() -> Optional[TaskScope]:
    return getattr(_local, "scope", None)


def bind_scope(fn):
    """Run fn in another thread under the caller's task tunnel (without owning it)."""
    scope = current_scope()

    def run(*a, **k):
        if scope is None or current_scope() is not None:
            return fn(*a, **k)
        _local.scope = scope
        try:
            return fn(*a, **k)
        finally:
            _local.scope = None

    return run


def _shared_proxy_url() -> Optional[str]:
    with _shared_lock:
        tunnel = _shared.get("t")
        if tunnel is not None and _usable(tunnel):
            max_age = float(_cfg("WARP_SHARED_MAX_AGE") or 0)
            if not max_age or time.monotonic() - tunnel.started_at < max_age:
                return tunnel.url
            logger.info(f"[WARP] shared tunnel is {time.monotonic() - tunnel.started_at:.0f}s old, new egress")
        try:
            if tunnel is not None:
                tunnel.restart()
            else:
                tunnel = Tunnel("shared").start()
                _shared["t"] = tunnel
            logger.info(f"[WARP] shared tunnel up, egress={tunnel.egress or '?'}")
            return tunnel.url
        except Exception as e:
            # Recoverable: the existing direct fallback remains in place.
            if tunnel is not None:
                try:
                    tunnel.stop()
                except Exception:
                    logger.warning("[WARP] failed shared-tunnel cleanup did not complete")
            _shared.pop("t", None)
            logger.warning(f"[WARP] shared tunnel failed: {e}; request goes direct")
            return None


def proxy_url() -> Optional[str]:
    """WARP proxy for an external request made now (task tunnel, else shared)."""
    if not enabled():
        return None
    if is_force_direct():
        return None
    scope = current_scope()
    return scope.proxy_url() if scope is not None else _shared_proxy_url()


def rotate_current_task(reason: str = "") -> Optional[str]:
    """New egress IP for the next attempt of the current task (e.g. the next
    YouTube cookie source). Returns the new IP, or None if there is nothing to
    rotate (no task scope / tunnel not started yet / WARP off)."""
    if not enabled():
        return None
    scope = current_scope()
    return scope.rotate(reason) if scope is not None else None


def active_count() -> int:
    return len(_active)


def is_direct_host(host: str) -> bool:
    """Hosts that never go through WARP: loopback/private, Telegram, Firebase."""
    host = (host or "").strip("[]").lower().rstrip(".")
    if not host:
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_loopback or ip.is_private or ip.is_link_local
    except ValueError:
        pass
    extra = tuple(h.lower() for h in (_cfg("WARP_DIRECT_HOSTS") or ()))
    return any(host == s or host.endswith("." + s) for s in _DIRECT_SUFFIXES + extra)


# --------------------------------------------------------------------- hooks
def _patch_ytdlp() -> None:
    import yt_dlp
    cls = yt_dlp.YoutubeDL
    if getattr(cls.__init__, "_warp_hook", False):
        return
    original = cls.__init__

    def __init__(self, params=None, *args, **kwargs):
        if enabled():
            params = dict(params or {})
            if not params.get("proxy"):
                url = proxy_url()
                if url:
                    params["proxy"] = url
                    # "::" (force IPv6) can't reach an IPv4 local proxy; the
                    # tunnel already prefers IPv6 egress on its own
                    if params.get("source_address") == "::":
                        params.pop("source_address")
                elif not params.get("source_address"):
                    # Direct fallback. yt-dlp tries every AAAA address first,
                    # socket_timeout seconds each; on hosts whose direct IPv6
                    # is a black hole that is 8 min per YouTube request. Same
                    # as --force-ipv4; an explicit user choice is kept.
                    params["source_address"] = "0.0.0.0"
        return original(self, params, *args, **kwargs)

    __init__._warp_hook = True
    __init__.__wrapped__ = original
    cls.__init__ = __init__


def _patch_gallery_dl() -> None:
    try:
        from gallery_dl import config as gconfig
    except ImportError:
        return
    if getattr(gconfig.interpolate, "_warp_hook", False):
        return
    original = gconfig.interpolate

    def interpolate(path, key, *args, **kwargs):
        value = original(path, key, *args, **kwargs)
        if key == "proxy" and not value and enabled():
            return proxy_url() or value
        return value

    interpolate._warp_hook = True
    gconfig.interpolate = interpolate


def _patch_requests() -> None:
    import requests
    from urllib3.util import connection as u3_connection
    cls = requests.Session
    if getattr(cls.request, "_warp_hook", False):
        return
    original = cls.request
    original_family = u3_connection.allowed_gai_family

    def allowed_gai_family():
        # set only while a task request goes direct (see request() below)
        return socket.AF_INET if getattr(_local, "ipv4_only", False) else original_family()

    u3_connection.allowed_gai_family = allowed_gai_family

    def request(self, method, url, *args, **kwargs):
        # only inside a user task, only for external hosts, never over an
        # explicitly chosen proxy
        if enabled() and current_scope() is not None and not kwargs.get("proxies") and not self.proxies:
            try:
                host = urlsplit(str(url)).hostname or ""
            except ValueError:
                host = ""
            if not is_direct_host(host):
                proxy = proxy_url()
                if proxy:
                    kwargs["proxies"] = {"http": proxy, "https": proxy}
                else:  # direct fallback: do not wait for dead IPv6 addresses
                    _local.ipv4_only = True
                    try:
                        return original(self, method, url, *args, **kwargs)
                    finally:
                        _local.ipv4_only = False
        return original(self, method, url, *args, **kwargs)

    request._warp_hook = True
    cls.request = request


def subprocess_env(base=None) -> dict:
    """Environment for a child process (gallery-dl CLI) that should use WARP."""
    env = dict(os.environ if base is None else base)
    url = proxy_url()
    if url:
        # Direct hosts (WARP_DIRECT_HOSTS, e.g. vk.com which challenges WARP
        # egress IPs) must not be routed into the tunnel by *_PROXY env vars.
        extra = tuple(h.lower() for h in (_cfg("WARP_DIRECT_HOSTS") or ()))
        no_proxy = "localhost,127.0.0.1,::1" + ("," + ",".join(extra) if extra else "")
        env.update(HTTP_PROXY=url, HTTPS_PROXY=url, http_proxy=url, https_proxy=url,
                   NO_PROXY=no_proxy, no_proxy=no_proxy)
    return env


def _kill_orphans() -> None:
    """wireproxy left from a previous bot process (crash) still holds keys/ports."""
    marker = _runtime_dir()
    for pid in os.listdir("/proc") if os.path.isdir("/proc") else ():
        if not pid.isdigit() or int(pid) == os.getpid():
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                cmd = f.read().decode("utf-8", "replace")
        except OSError:
            continue
        if "wireproxy" in cmd and marker in cmd:
            try:
                os.kill(int(pid), signal.SIGTERM)
                logger.info(f"[WARP] killed orphan tunnel pid {pid}")
            except OSError:
                pass
    for name in os.listdir(marker):
        if name.endswith((".conf", ".log")):
            try:
                os.unlink(os.path.join(marker, name))
            except OSError:
                pass


def shutdown() -> None:
    with _active_lock:
        tunnels = list(_active.values())
        _active.clear()
    tunnels += list(_shared.values())
    _shared.clear()
    for t in tunnels:
        try:
            t.stop()
        except Exception:
            pass


_installed = [False]


def install_hooks() -> bool:
    """Called once at startup. No-op unless WARP_PER_TASK is on."""
    if _installed[0] or not enabled():
        return False
    binary = str(_cfg("WARP_WIREPROXY_BIN"))
    if not os.path.isfile(binary) or not os.access(binary, os.X_OK):
        logger.error(f"[WARP] WARP_PER_TASK is on but {binary} is missing; tasks will go direct")
    _kill_orphans()
    _patch_ytdlp()
    _patch_gallery_dl()
    _patch_requests()
    atexit.register(shutdown)
    _installed[0] = True
    logger.info(f"[WARP] per-task tunnels enabled (max {_cfg('WARP_MAX_TUNNELS')}, "
                f"proxy host {_cfg('WARP_PROXY_HOST')}, endpoint {_cfg('WARP_ENDPOINT')})")
    return True
