"""Tunnel.start(): a slow or lost WireGuard session must not cost the task its tunnel."""
import logging
import sys
import types
import unittest
from unittest.mock import Mock, patch

logger_stub = types.ModuleType("HELPERS.logger")
logger_stub.logger = logging.getLogger("warp-session-test")
with patch.dict(sys.modules, {"HELPERS.logger": logger_stub}):
    from HELPERS import warp_tunnel as w

RECENT, FRESH = "2a09:1::1", "2a09:2::1"
LOST = "lost"


class SessionRetryTests(unittest.TestCase):
    """Drives the real start()/_start_once(); only the clock, process and probe are fake."""

    def setUp(self):
        self.clock = 0.0
        self.sessions = []
        self.exit_code = None
        w._recent_ips.clear()
        w._recent_nets.clear()
        self.addCleanup(w._recent_ips.clear)
        self.addCleanup(w._recent_nets.clear)
        w._remember_egress(RECENT)
        self.cfg = dict(w._DEFAULTS)
        for p in (patch.object(w, "_runtime_dir", return_value="."),
                  patch.object(w, "_free_port", return_value=1234),
                  patch.object(w, "_spawn", side_effect=self.spawn),
                  patch.object(w, "_cfg", side_effect=lambda k: self.cfg[k]),
                  patch.object(w.time, "monotonic", side_effect=lambda: self.clock),
                  patch.object(w.time, "sleep", side_effect=self.tick)):
            p.start()
            self.addCleanup(p.stop)
        self.tunnel = w.Tunnel("t")
        for p in (patch.object(self.tunnel, "_write_conf"),
                  patch.object(self.tunnel, "_probe", side_effect=self.probe)):
            p.start()
            self.addCleanup(p.stop)

    def tick(self, seconds):
        self.clock += seconds

    def spawn(self, argv, log_path):
        for old in self.sessions:  # the port is reused: the old process must be gone
            self.assertTrue(old.terminate.called)
        proc = Mock()
        proc.poll.side_effect = lambda: self.exit_code
        self.sessions.append(proc)
        self.outcome = self.script.pop(0)
        return proc

    def probe(self, timeout):
        if self.outcome == LOST:
            self.clock += timeout
            raise TimeoutError("timed out")
        self.clock += 0.2
        return self.outcome

    def run_start(self, *script):
        self.script = list(script)
        return self.tunnel.start()

    def test_failed_reroll_does_not_lose_the_tunnel(self):
        self.run_start(RECENT, LOST, RECENT, FRESH)
        self.assertEqual(self.tunnel.egress, RECENT)
        self.assertTrue(self.tunnel.alive())
        self.assertEqual(self.script, [FRESH])  # recovered: no further re-roll

    def test_lost_first_session_is_replaced_quickly(self):
        self.run_start(LOST, FRESH)
        self.assertEqual(self.tunnel.egress, FRESH)
        self.assertLess(self.clock, 4)

    def test_recovered_session_is_not_rerolled(self):
        self.run_start(LOST, RECENT, FRESH)
        self.assertEqual(self.tunnel.egress, RECENT)
        self.assertEqual(self.script, [FRESH])

    def test_healthy_reroll_unchanged(self):
        self.run_start(RECENT, RECENT, FRESH)
        self.assertEqual(self.tunnel.egress, FRESH)
        self.assertEqual(len(self.sessions), 3)

    def test_outage_stays_within_the_startup_budget(self):
        with self.assertRaisesRegex(RuntimeError, "not ready"):
            self.run_start(*[LOST] * 10)
        self.assertEqual(len(self.sessions), 3)
        self.assertLessEqual(self.clock, self.cfg["WARP_STARTUP_TIMEOUT"] + 0.001)
        self.assertFalse(self.tunnel.alive())

    def test_no_elective_reroll_without_time_to_recover(self):
        self.cfg["WARP_STARTUP_TIMEOUT"] = 0.3
        self.run_start(RECENT, FRESH)
        self.assertEqual(self.tunnel.egress, RECENT)

    def test_exited_process_is_not_retried(self):
        self.exit_code = 1
        with self.assertRaisesRegex(RuntimeError, "wireproxy exited"):
            self.run_start(FRESH, FRESH)
        self.assertEqual(len(self.sessions), 1)


if __name__ == "__main__":
    unittest.main()
