"""One user's parallel downloads must not fill the server disk (offline).

Run: python tests/test_user_disk_limit.py
"""
import importlib
import os
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
KIB = 1024


class UserDiskLimit(unittest.TestCase):
    def setUp(self):
        limitter = types.ModuleType("HELPERS.limitter")
        # file limit: 8 "GB" in private chats, 16 in groups; user 1 is an admin
        limitter.get_file_size_limit_bytes = lambda message=None: 16 * KIB if message == "group" else 8 * KIB
        limitter.should_apply_limits_to_admin = lambda user_id=None, message=None: user_id != 1
        log = types.ModuleType("HELPERS.logger")
        log.logger = mock.Mock()
        fs = types.ModuleType("HELPERS.filesystem_hlp")
        self.running = None  # None: every directory belongs to a running task
        fs.is_directory_protected = lambda p: self.running is None or os.path.basename(p) in self.running
        patcher = mock.patch.dict(sys.modules, {"HELPERS.limitter": limitter, "HELPERS.logger": log,
                                                "HELPERS.filesystem_hlp": fs})
        patcher.start()
        self.addCleanup(patcher.stop)
        sys.modules.pop("HELPERS.user_disk_limit", None)
        self.m = importlib.import_module("HELPERS.user_disk_limit")
        self.addCleanup(sys.modules.pop, "HELPERS.user_disk_limit", None)
        self.now, self.later = 1000.0, 0
        for p in (mock.patch.object(self.m, "_GIB", KIB),
                  mock.patch.object(self.m.LimitsConfig, "MAX_USER_DISK_GB", 16, create=True),
                  mock.patch.object(self.m, "time", types.SimpleNamespace(monotonic=lambda: self.now,
                                                                                time=lambda: time.time() + self.later))):
            p.start()
            self.addCleanup(p.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp.name)

    def put(self, user_id, name, kib):
        path = os.path.join("users", str(user_id), "downloads", name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(b"x" * int(kib * KIB))
        return path

    def aborted(self, task, user_id=7, message=None):
        try:
            self.m.check_progress(user_id, message, task)
        except Exception as e:
            self.assertIn("Download aborted: your downloads take more than", str(e))
            return True
        return False

    def test_parallel_start_is_refused_when_it_does_not_fit(self):
        self.put(7, "a/v.mp4", 10)
        self.assertTrue(self.m.can_start(7, None, 5 * KIB, 2))
        self.assertFalse(self.m.can_start(7, None, 7 * KIB, 2))
        # an estimate for the best quality counts as the file limit at most
        self.assertFalse(self.m.can_start(7, None, 90 * KIB, 2))
        self.assertTrue(self.m.can_start(8, None, 90 * KIB, 2))

    def test_lone_download_and_admin_may_start(self):
        for user in (1, 7):
            self.put(user, "a/v.mp4", 30)
        self.assertTrue(self.m.can_start(7, None, 5 * KIB, 1))
        self.assertTrue(self.m.can_start(1, None, 5 * KIB, 3))
        self.assertFalse(self.aborted("t", user_id=1))

    def test_only_the_newest_download_is_aborted(self):
        self.assertFalse(self.aborted("old"))
        self.now += 1
        self.assertFalse(self.aborted("new"))
        big = self.put(7, "new/v.part", 9)
        self.put(7, "old/v.part", 8)
        self.now += 20
        self.assertFalse(self.aborted("old"))
        self.assertTrue(self.aborted("new"))
        self.m.forget_task(7, "new")
        self.assertFalse(self.aborted("old"))  # time to remove the files
        os.remove(big)
        self.now += 100
        self.assertFalse(self.aborted("old"))

    def test_uploading_task_does_not_shield_the_downloading_one(self):
        self.aborted("downloading")
        self.now += 1
        self.aborted("uploading")
        self.put(7, "a/v.part", 20)
        for _ in range(4):
            self.now += 20
            hit = self.aborted("downloading")
        self.assertTrue(hit)

    def test_other_users_are_not_affected(self):
        self.put(7, "a/v.part", 20)
        self.assertFalse(self.aborted("t", user_id=8))

    def test_group_multiplier_and_switch_off(self):
        self.put(7, "a/v.part", 20)
        self.assertFalse(self.aborted("t", message="group"))
        with mock.patch.object(self.m.LimitsConfig, "MAX_USER_DISK_GB", 0):
            self.assertFalse(self.aborted("t"))

    def test_hard_link_counts_once(self):
        path = self.put(7, "a/v.mp4", 10)
        os.link(path, path + ".link")
        self.assertEqual(self.m.disk_usage(7), 10 * KIB)

    def test_leftovers_of_finished_tasks_are_removed_not_counted(self):
        self.running = {"run"}
        old = self.put(7, "failed/v.mp4", 20)
        menu = self.put(7, "failed/ask_formats.json", 1)
        live = self.put(7, "run/v.part", 5)
        self.assertFalse(self.m.can_start(7, None, 2 * KIB, 2))  # just finished: may still be in use
        self.later = 300
        self.assertTrue(self.m.can_start(7, None, 2 * KIB, 2))
        self.assertFalse(self.aborted("t"))
        self.assertEqual([os.path.exists(p) for p in (old, menu, live)], [False, True, True])

    def test_nothing_is_removed_below_the_limit(self):
        self.running, self.later = set(), 300
        old = self.put(7, "failed/v.mp4", 10)
        self.assertFalse(self.aborted("t"))
        self.assertTrue(os.path.exists(old))

    def test_finished_tasks_leave_no_state(self):
        self.aborted("t")
        self.m.forget_task(7, "t")
        self.assertEqual(self.m._users, {})

    def test_abort_is_terminal_for_the_retry_code(self):
        from HELPERS.ytdlp_errors import should_abort_retries
        self.put(7, "a/v.part", 20)
        with self.assertRaises(Exception) as ctx:
            self.m.check_progress(7, None, "t")
        self.assertTrue(should_abort_retries(str(ctx.exception)))

    def test_both_download_paths_use_the_limit(self):
        for name in ("down_and_up.py", "down_and_audio.py"):
            with open(os.path.join(ROOT, "DOWN_AND_UP", name), encoding="utf-8") as f:
                src = f.read()
            for call in ("can_start(", "check_progress(", "forget_task("):
                self.assertEqual(src.count("user_disk_limit." + call), 1, (name, call))


if __name__ == "__main__":
    unittest.main(verbosity=2)
