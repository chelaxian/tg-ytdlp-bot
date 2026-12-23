"""Offline WARP failure budget, recovery and cleanup regression tests."""
import logging
import sys
import types
import unittest
from unittest.mock import Mock, patch

logger_stub = types.ModuleType("HELPERS.logger")
logger_stub.logger = logging.getLogger("warp-budget-test")
with patch.dict(sys.modules, {"HELPERS.logger": logger_stub}):
    from HELPERS import warp_tunnel as w


class FakeTunnel:
    script = []
    starts = []
    seq = 0

    def __init__(self, label):
        self.label = label
        self.proc = None
        self.egress = None
        self.started_at = 0
        self.startup_ms = 100
        FakeTunnel.seq += 1
        self.url = f"http://127.0.0.1:{2000 + FakeTunnel.seq}"

    def start(self):
        FakeTunnel.starts.append(self.label)
        outcome = FakeTunnel.script.pop(0)
        if not outcome:
            self.stop()
            raise RuntimeError("probe timeout")
        self.proc = object()
        self.egress = "test-egress"
        self.started_at = w.time.monotonic()
        return self

    def restart(self):
        self.stop()
        return self.start()

    def alive(self):
        return self.proc is not None

    def stop(self):
        self.proc = None


class WarpBudgetTests(unittest.TestCase):
    def setUp(self):
        FakeTunnel.starts = []
        FakeTunnel.script = []
        FakeTunnel.seq = 0
        w._active.clear()
        w._shared.clear()
        w._slots = None
        cfg = {"WARP_PER_TASK": True, "WARP_MAX_TUNNELS": 3}
        self.patches = [patch.object(w, "Tunnel", FakeTunnel),
                        patch.object(w, "_cfg", side_effect=lambda k: cfg.get(k, w._DEFAULTS[k]))]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(w._shared.clear)
        self.addCleanup(w._active.clear)
        self.addCleanup(setattr, w, "_slots", None)

    def test_healthy_task_and_rotation_unchanged(self):
        FakeTunnel.script = [True, True]
        with w.task_scope("healthy") as scope:
            url = scope.proxy_url()
            self.assertEqual(scope.proxy_url(), url)
            self.assertEqual(scope.rotate(), "test-egress")
            self.assertEqual(scope.proxy_url(), url)
        self.assertEqual(FakeTunnel.starts, ["healthy", "healthy"])
        self.assertEqual(w.active_count(), 0)

    def test_repeated_http_requests_do_not_recreate_failed_tunnel(self):
        FakeTunnel.script = [False, False, False, True]
        with w.task_scope("outage") as scope:
            for _ in range(12):
                self.assertIsNone(scope.proxy_url())
                self.assertIsNone(scope.rotate())
        self.assertEqual(FakeTunnel.starts, ["outage", "outage", "shared"])
        with w.task_scope("new-task") as scope:
            self.assertIsNotNone(scope.proxy_url())
        self.assertEqual(FakeTunnel.starts[-1], "new-task")

    def test_failed_rotation_only_one_recovery_before_shared(self):
        FakeTunnel.script = [True, False, False, True]
        slots = Mock()
        slots.acquire.return_value = True
        with patch.object(w, "_slot_sem", return_value=slots):
            with w.task_scope("rotate-failure") as scope:
                first = scope.proxy_url()
                self.assertIsNone(scope.rotate())
                self.assertIsNone(scope.rotate())  # dead tunnel is not restarted twice
                fallback = scope.proxy_url()
                self.assertNotEqual(fallback, first)
                for _ in range(5):
                    self.assertEqual(scope.proxy_url(), fallback)
        slots.release.assert_called_once()
        self.assertEqual(FakeTunnel.starts, ["rotate-failure"] * 3 + ["shared"])

    def test_successful_recovery_after_rotation_same_port(self):
        FakeTunnel.script = [True, False, True]
        with w.task_scope("recover") as scope:
            first = scope.proxy_url()
            self.assertIsNone(scope.rotate())
            self.assertEqual(scope.proxy_url(), first)
            self.assertEqual(scope.proxy_url(), first)
        self.assertEqual(FakeTunnel.starts, ["recover"] * 3)

    def test_new_task_retries_even_after_shared_failure(self):
        FakeTunnel.script = [False, False, False, False, False, True]
        with w.task_scope("first") as scope:
            self.assertIsNone(scope.proxy_url())
            self.assertIsNone(scope.proxy_url())
        with w.task_scope("second") as scope:
            self.assertIsNotNone(scope.proxy_url())
        self.assertEqual(FakeTunnel.starts, ["first", "first", "shared",
                                            "second", "second", "shared"])

    def test_slot_overflow_does_not_latch_failed_private_route(self):
        FakeTunnel.script = [True, True]
        slots = Mock()
        slots.acquire.side_effect = [False, True]
        with patch.object(w, "_slot_sem", return_value=slots):
            with w.task_scope("busy") as scope:
                shared = scope.proxy_url()
                private = scope.proxy_url()
                self.assertNotEqual(shared, private)
                self.assertEqual(scope.proxy_url(), private)
        slots.release.assert_called_once()
        self.assertEqual(FakeTunnel.starts, ["shared", "busy"])


class RealTunnelBudgetTests(unittest.TestCase):
    def test_last_probe_uses_remaining_startup_budget(self):
        clock = [0.0]
        elapsed = []
        process = Mock()
        process.poll.return_value = None
        with patch.object(w, "_runtime_dir", return_value="."), \
             patch.object(w, "_free_port", return_value=1234), \
             patch.object(w, "_spawn", return_value=process), \
             patch.object(w, "_cfg", side_effect=lambda k: w._DEFAULTS[k]), \
             patch.object(w.time, "monotonic", side_effect=lambda: clock[0]), \
             patch.object(w.time, "sleep", side_effect=lambda t: clock.__setitem__(0, clock[0]+t)):
            tunnel = w.Tunnel("budget")
            def fail_probe(timeout):
                elapsed.append(timeout)
                clock[0] += timeout
                raise TimeoutError()
            with patch.object(tunnel, "_write_conf"), patch.object(tunnel, "_probe", side_effect=fail_probe), patch.object(tunnel, "_kill"):
                with self.assertRaisesRegex(RuntimeError, "not ready"):
                    tunnel._start_once()
        self.assertLessEqual(clock[0], 10.001)
        self.assertLess(elapsed[-1], 3.0)
        self.assertGreater(len(elapsed), 1)

    def test_start_failure_cleans_real_tunnel(self):
        with patch.object(w, "_runtime_dir", return_value="."), patch.object(w, "_free_port", return_value=1234):
            tunnel = w.Tunnel("cleanup")
        with patch.object(tunnel, "_start_once", side_effect=RuntimeError("offline")), patch.object(tunnel, "stop") as stop:
            with self.assertRaisesRegex(RuntimeError, "offline"):
                tunnel.start()
            stop.assert_called_once()


if __name__ == "__main__":
    unittest.main()
