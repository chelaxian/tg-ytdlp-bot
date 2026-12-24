"""Regression: a WARP tunnel whose wireproxy process is alive but no longer
accepts connections on its proxy port must be restarted, not reused.

Seen on DE (24.12.2026): three per-task tunnels kept their process for hours
while every connect to their port was refused; the bot kept handing that URL
to yt-dlp (9.4k "Connection refused" retries a day, handlers held for 3-7 h,
live downloads ending in "0 chunks" and a bogus bot-check message).
"""
import logging
import os
import socket
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

logger_stub = types.ModuleType("HELPERS.logger")
logger_stub.logger = logging.getLogger("warp-dead-port-test")
with mock.patch.dict(sys.modules, {"HELPERS.logger": logger_stub}):
    sys.modules.pop("HELPERS.warp_tunnel", None)
    from HELPERS import warp_tunnel as w


def _closed_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _Proc:
    def __init__(self, returncode=None):
        self.returncode = returncode

    def poll(self):
        return self.returncode


class AcceptingTests(unittest.TestCase):
    def _tunnel(self, port):
        with mock.patch.object(w, "_cfg", side_effect=lambda k, d=w._DEFAULTS: d[k]), \
             mock.patch.object(w, "_free_port", return_value=port):
            t = w.Tunnel("t")
        return t

    def test_live_listener_is_accepting(self):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(4)
        self.addCleanup(srv.close)
        t = self._tunnel(srv.getsockname()[1])
        t.proc = _Proc()
        self.assertTrue(t.alive())
        self.assertTrue(t.accepting())

    def test_alive_process_on_dead_port_is_not_accepting(self):
        t = self._tunnel(_closed_port())
        t.proc = _Proc()
        self.assertTrue(t.alive())
        self.assertFalse(t.accepting())

    def test_dead_process_is_not_accepting(self):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(4)
        self.addCleanup(srv.close)
        t = self._tunnel(srv.getsockname()[1])
        t.proc = _Proc(returncode=1)
        self.assertFalse(t.accepting())
        t.proc = None
        self.assertFalse(t.accepting())


class HalfDeadTunnel:
    """Process never exits; the port stops listening until restart()."""
    calls = []

    def __init__(self, label):
        self.label = label
        self.proc = _Proc()
        self.listening = True
        self.egress = "egress-1"
        self.started_at = w.time.monotonic()
        self.startup_ms = 50
        self.url = "http://127.0.0.1:1"

    def alive(self):
        return self.proc.poll() is None

    def start(self):
        return self

    def accepting(self):
        return self.alive() and self.listening

    def restart(self):
        HalfDeadTunnel.calls.append("restart")
        self.listening = True
        self.egress = "egress-2"
        return self

    def stop(self):
        self.proc = _Proc(returncode=0)


class TaskScopeTests(unittest.TestCase):
    def setUp(self):
        HalfDeadTunnel.calls = []
        w._active.clear()
        w._shared.clear()
        w._slots = None
        cfg = {"WARP_PER_TASK": True, "WARP_MAX_TUNNELS": 2}
        p = mock.patch.object(w, "_cfg", side_effect=lambda k: cfg.get(k, w._DEFAULTS[k]))
        p.start()
        self.addCleanup(p.stop)
        for cleanup in (w._active.clear, w._shared.clear, lambda: setattr(w, "_slots", None)):
            self.addCleanup(cleanup)

    def test_dead_port_tunnel_is_restarted_not_reused(self):
        with mock.patch.object(w, "Tunnel", HalfDeadTunnel):
            with w.task_scope("task") as scope:
                first = scope.proxy_url()
                scope.tunnel.listening = False  # listener gone, process still alive
                scope.proxy_url()
                self.assertEqual(HalfDeadTunnel.calls, ["restart"])
                self.assertEqual(scope.tunnel.egress, "egress-2")
                self.assertEqual(len(w._active), 1)
        self.assertEqual(w.active_count(), 0)

    def test_healthy_tunnel_is_kept(self):
        with mock.patch.object(w, "Tunnel", HalfDeadTunnel):
            with w.task_scope("task") as scope:
                scope.proxy_url()
                scope.proxy_url()
                scope.proxy_url()
                self.assertEqual(HalfDeadTunnel.calls, [])
                self.assertEqual(scope.tunnel.egress, "egress-1")


if __name__ == "__main__":
    unittest.main()
