"""Request-local timings for Always Ask, without URLs, IDs, cookies or errors.

Stages may overlap (extract_attempt is nested in formats/format_recovery).
Total includes menu cleanup and logging; sent means a keyboard was delivered.
"""
import contextvars
import functools
import time
from contextlib import contextmanager

_active = contextvars.ContextVar("ask_latency", default=None)


def trace_menu(logger):
    def decorate(fn):
        @functools.wraps(fn)
        def wrapped(*args, **kwargs):
            state = {"start": time.monotonic(), "stages": {}, "marks": {}, "memo": {},
                     "cache": "unknown", "sent": False}
            token = _active.set(state)
            try:
                return fn(*args, **kwargs)
            finally:
                stopped = time.monotonic()
                for name, started in state["marks"].items():
                    _record(state, name, stopped-started)
                _active.reset(token)
                # All values emitted below are fixed labels, numbers or booleans.
                try:
                    stages = " ".join(
                        f"{name}_ms={round(ms*1000)} {name}_count={count}"
                        for name, (ms, count) in sorted(state["stages"].items())
                    )
                    logger.info(
                        f"[ASK-LATENCY] total_ms={round((time.monotonic()-state['start'])*1000)} "
                        f"cache={state['cache']} sent={int(state['sent'])} {stages}"
                    )
                except Exception:
                    pass  # diagnostics must not change menu behavior
        return wrapped
    return decorate


def _record(state, name, elapsed):
    prev, count = state["stages"].get(name, (0.0, 0))
    state["stages"][name] = (prev+elapsed, count+1)


@contextmanager
def stage(name):
    state = _active.get()
    if state is None:
        yield
        return
    start = time.monotonic()
    try:
        yield
    finally:
        _record(state, name, time.monotonic()-start)


def start_stage(name):
    state = _active.get()
    if state is not None:
        state["marks"][name] = time.monotonic()


def end_stage(name):
    state = _active.get()
    if state is not None and name in state["marks"]:
        _record(state, name, time.monotonic()-state["marks"].pop(name))


def cache_hit(hit):
    state = _active.get()
    if state is not None:
        state["cache"] = "hit" if hit else "miss"


def menu_sent():
    state = _active.get()
    if state is not None:
        state["sent"] = True


def memoized(key, compute):
    """Reuse even empty results during THIS menu only; never across users or requests."""
    state = _active.get()
    if state is None:
        return compute()
    if key not in state["memo"]:
        state["memo"][key] = compute()
    return state["memo"][key]

def interactive_http_policy(timeout, retries):
    """Bound connect/read phases of optional menu HTTP work, not the entire menu.

    Keep existing network behavior outside this request-local trace.
    Disable the adapter's automatic retry only for interactive requests.
    """
    if _active.get() is None:
        return timeout, retries
    return (min(timeout, 3), min(timeout, 5)), 0
