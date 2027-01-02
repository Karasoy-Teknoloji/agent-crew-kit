"""kit_core/auto_share.py with made-up times in a scratch folder. Run: python -I -m unittest discover -s tools/kit_core/tests"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.realpath(os.path.join(HERE, "..", "..")))
from kit_core import auto_share as A  # noqa: E402


class Folder(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="auto-share-")
        self.addCleanup(shutil.rmtree, self.d, True)

    def path(self, *names):
        return os.path.join(self.d, *names)


class When(Folder):
    def test_the_interval_of_the_plan_or_the_default(self):
        plan = self.path("plan.json")
        self.assertEqual(A.interval_hours(plan, "every", 0.5), 0.5)
        for v, hours in ((6, 6.0), (0.25, 0.25), (720, 720.0), (721, 0.5), (0, 0.5), (-1, 0.5), ("6", 0.5), (True, 0.5), (None, 0.5)):
            Path(plan).write_text(json.dumps({"every": v}), encoding="utf-8-sig")
            self.assertEqual(A.interval_hours(plan, "every", 0.5), hours, v)
        for text in ("[1]", "{"):
            Path(plan).write_text(text, encoding="utf-8")
            self.assertEqual(A.interval_hours(plan, "every", 0.5), 0.5, text)

    def test_due_when_the_last_check_is_old_enough_or_unknown(self):
        self.assertEqual([A.due({"t": 1000}, "t", 1000 + s, 2) for s in (0, 7199, 7200)], [False, False, True])
        self.assertEqual([A.due(s, "t", 0, 2) for s in ({}, {"t": "1"}, {"t": True}, {"t": None})], [True] * 4)

    def test_only_another_value_is_shared(self):
        words = ("skip", "same", "share")
        self.assertEqual([A.decision(*x, words) for x in ((None, None), (None, 4), (4, 4), (4, None), (4, 5), (0, 0), (0, None))],
                         ["skip", "skip", "same", "share", "share", "same", "share"])


class Files(Folder):
    def test_a_check_is_kept_and_the_marker_shows_the_next_one(self):
        state, marker, d = self.path("new", "state"), self.path("new", "next"), {"value": 4}
        for hours, seconds in ((2, 7200), (0.5, 1800)):
            A.save(state, marker, d, "t", 5000.0, hours)
            self.assertEqual(A.read_state(state), {"value": 4, "t": 5000.0})
            self.assertEqual((int(os.stat(marker).st_mtime), os.path.getsize(marker)), (5000 + seconds, 0))
        self.assertEqual((d["t"], sorted(os.listdir(self.path("new")))), (5000.0, ["next", "state"]))

    def test_a_folder_that_cannot_be_made_is_an_error_not_a_running_share(self):
        Path(self.path("file")).write_text("x")
        with self.assertRaises(OSError):
            A.take_lock(self.path("file", "lock"), 0, 60)
        with self.assertRaises(OSError):
            A.save(self.path("file", "state"), self.path("file", "next"), {}, "t", 0, 1)

    def test_one_run_at_a_time_and_a_lock_left_behind_is_taken_over(self):
        lock = self.path("new", "lock")
        self.assertIs(A.take_lock(lock, 0, 60), True)
        at = os.stat(lock).st_mtime
        self.assertEqual([A.take_lock(lock, at + s, 60) for s in (0, 59)], [False, False])
        os.utime(lock, (at, at))
        self.assertIs(A.take_lock(lock, at + 61, 60), True)
        A.release_lock(lock)
        self.assertEqual(os.listdir(self.path("new")), [])
        self.assertIs(A.take_lock(lock, at, 60), True)


if __name__ == "__main__":
    unittest.main()
