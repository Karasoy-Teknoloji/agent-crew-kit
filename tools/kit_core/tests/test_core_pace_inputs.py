"""Tests for kit_core/pace_inputs.py (made-up files). Run: python -I -m unittest discover -s tools/kit_core/tests"""
import errno
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from kit_core import pace_inputs as PI  # noqa: E402

NOW = 1_800_000_000
STEP = 600


def line(at, usage=True, **more):
    return json.dumps({"type": "assistant", "timestamp": at, "message": {"usage": {}} if usage else {}, **more}) + "\n"


class Folder(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = d.name

    def path(self, name):
        return os.path.join(self.root, *name.split("/"))

    def write(self, name, text):
        os.makedirs(os.path.dirname(self.path(name)), exist_ok=True)
        with open(self.path(name), "w", encoding="utf-8", newline="") as f:
            f.write(text)
        return self.path(name)


class Small(Folder):
    def test_numbers_and_times(self):
        self.assertEqual([PI.as_float(v, 7) for v in (None, "x", "1.5", 2, [])], [7, 7, 1.5, 2.0, 7])
        self.assertEqual([PI.parse_iso_utc(t) for t in ("1970-01-01T00:01:00.5Z", "1970-01-01T00:01:00", "1970-01-01T01:01:00+01:00", "soon", 3, None)],
                         [60.5, 60.0, 60.0, None, None, None])

    def test_a_damaged_or_missing_json_file_reads_as_none(self):
        self.assertIsNone(PI.read_json_safe(self.path("none")))
        self.assertIsNone(PI.read_json_safe(self.write("bad", "{")))
        self.assertEqual(PI.read_json_safe(self.write("bom", "\ufeff[1]")), [1])

    def test_a_written_file_replaces_the_old_one_and_leaves_nothing_behind(self):
        PI.atomic_write_json(self.path("new/a.json"), {"a": 1})
        PI.atomic_write_json(self.path("new/a.json"), {"a": [2, None]})
        self.assertEqual(Path(self.path("new/a.json")).read_text(encoding="utf-8"), '{"a": [2, null]}')
        with self.assertRaises(TypeError):
            PI.atomic_write_json(self.path("new/a.json"), {"a": {1}})
        self.assertEqual(os.listdir(self.path("new")), ["a.json"])
        self.assertEqual(PI.read_json_safe(self.path("new/a.json")), {"a": [2, None]})


class Lock(Folder):
    def test_one_run_at_a_time_and_an_old_lock_is_taken_over(self):
        path = self.path("new/lock")
        self.assertEqual(PI.acquire_lock(path), path)
        self.assertEqual(Path(path).read_text(), str(os.getpid()))
        at = os.path.getmtime(path)
        with mock.patch.object(PI.time, "time", return_value=at + PI.LOCK_MAX_AGE_S):
            self.assertIsNone(PI.acquire_lock(path))
        with mock.patch.object(PI.time, "time", return_value=at + PI.LOCK_MAX_AGE_S + 1):
            self.assertEqual(PI.acquire_lock(path), path)
        PI.release_lock(path)
        self.assertFalse(os.path.exists(path))
        PI.release_lock(path)
        PI.release_lock(None)

    def test_the_age_and_the_time_can_be_given(self):
        path = self.path("lock")
        PI.acquire_lock(path)
        at = os.path.getmtime(path)
        self.assertIsNone(PI.acquire_lock(path, 1800, at + 1800))
        self.assertEqual(PI.acquire_lock(path, 1800, at + 1801), path)

    def left_behind(self):
        path = self.path("lock")
        Path(path).write_text("1234567890")
        os.utime(path, (1, 1))
        return path

    def test_of_two_runs_that_see_the_same_old_lock_one_gets_it(self):
        path, look, first = self.left_behind(), os.path.getmtime, []

        def seen(p):
            at = look(p)
            if not first:   # the other run takes it over between this one's look and its next step
                first.append(None)
                first[0] = PI.acquire_lock(path)
                os.utime(path, (time.time() - 1,) * 2)
                first.append(os.stat(path).st_mtime)
            return at
        with mock.patch.object(PI.os.path, "getmtime", seen):
            self.assertIsNone(PI.acquire_lock(path))
        self.assertEqual((first[0], os.stat(path).st_mtime), (path, first[1]), "the lock of the first run is still there")
        self.assertEqual(Path(path).read_text(), str(os.getpid()))

    def test_a_take_over_that_another_run_is_doing_is_left_to_it(self):
        path, write, second = self.left_behind(), os.write, []
        with mock.patch.object(PI.os, "write", lambda fd, data: second.append(PI.acquire_lock(path)) or write(fd, data)):
            self.assertEqual(PI.acquire_lock(path), path)
        self.assertEqual(second, [None])

    @unittest.skipIf(os.name == "nt", "an open file is not replaced there")
    def test_a_lock_given_back_while_it_is_taken_over_is_not_held_by_a_file_that_is_gone(self):
        path, held = self.left_behind(), PI._hold
        Path(self.path("other")).write_text("7")

        def given_back(fd):
            held(fd)
            os.replace(self.path("other"), path)
        with mock.patch.object(PI, "_hold", given_back):
            self.assertIsNone(PI.acquire_lock(path))
        self.assertEqual(Path(path).read_text(), "7")

    def test_an_old_lock_in_a_folder_without_file_locks_is_taken_over(self):
        path = self.left_behind()

        def none_here(fd):
            os.lseek(fd, 1 << 20, os.SEEK_SET)
            raise OSError(errno.ENOLCK, "No locks available")
        with mock.patch.object(PI, "_hold", none_here):
            self.assertEqual(PI.acquire_lock(path), path)
            self.assertIsNone(PI.acquire_lock(path), "a young one is not")
        self.assertEqual(Path(path).read_text(), str(os.getpid()))

    def test_a_full_disk_leaves_no_lock_behind(self):
        path, full = self.path("lock"), mock.Mock(side_effect=OSError(28, "No space left on device"))
        with mock.patch.object(PI.os, "write", full):
            self.assertIsNone(PI.acquire_lock(path, 1800))
        self.assertFalse(os.path.exists(path))
        self.assertEqual(PI.acquire_lock(path, 1800), path)
        os.utime(path, (1, 1))
        with mock.patch.object(PI.os, "write", full):
            self.assertIsNone(PI.acquire_lock(path, 1800))
        self.assertEqual(PI.acquire_lock(path, 1800), path, "the old lock is still an old one")

    def test_a_lock_that_another_run_made_in_this_moment_stays(self):
        path = self.path("lock")
        PI.acquire_lock(path)
        with mock.patch.object(PI.os.path, "getmtime", side_effect=FileNotFoundError):     # given back before the look at its age, taken again after it
            self.assertIsNone(PI.acquire_lock(path))
        self.assertTrue(os.path.exists(path))


class Settings(Folder):
    def test_history_rows_are_sorted_and_a_bad_row_is_left_out(self):
        path = self.write("h.csv", "ts,week_used,five_hour_used,week_resets_at,five_hour_resets_at,host\n20,2,,100,,b\nx,1,1,1,1,c\n10.9,1.5,3,100,50,a\n5,1\n")
        self.assertEqual(PI.read_history(path), [
            {"ts": 10, "week_used": 1.5, "five_hour_used": 3.0, "week_resets_at": 100, "five_hour_resets_at": 50, "host": "a"},
            {"ts": 20, "week_used": 2.0, "five_hour_used": None, "week_resets_at": 100, "five_hour_resets_at": None, "host": "b"}])
        self.assertEqual(PI.read_history(self.path("none")), [])

    def test_a_plan_is_an_object_or_empty(self):
        self.assertEqual(PI.read_plan(self.write("p", '{"a": 1}')), {"a": 1})
        self.assertEqual(PI.read_plan(self.write("p", "[1]")), {})

    def test_the_override_comes_before_the_plan_and_the_plan_before_the_default(self):
        for override, plan, want in ((None, {}, 5.0), (None, {"target_hours": "7"}, 7.0), ("9", {"target_hours": 7}, 9.0), ("x", {}, 5.0), ("-1", {}, 0.0), ("99", {}, 72.0)):
            self.assertEqual(PI.target_hours(plan, override, 5.0, 72.0), want)
        for plan, want in (({}, 72.0), ({"max_target_hours": 90}, 90.0), ({"max_target_hours": 500}, 96.0), ({"max_target_hours": -1}, 0.0)):
            self.assertEqual(PI.max_target_hours(plan, 72.0, 96.0), want)
        for override, plan, want in ((None, {}, (100.0, False)), (None, {"target_percent": 90}, (90.0, True)), ("70", {"target_percent": 90}, (70.0, True)),
                                     ("10", {}, (50.0, True)), ("200", {}, (105.0, True))):
            self.assertEqual(PI.target_percent(plan, override, 100.0, 50.0, 105.0), want)


class Index(Folder):
    def update(self, history=(), now=NOW):
        return PI.update_activity_index(self.path("index.json"), self.path("projects"), now, list(history), STEP)

    def test_only_whole_lines_of_responses_count_and_reading_goes_on_at_the_offset(self):
        text = line("1970-01-01T00:10:00Z") + line("1970-01-01T00:20:00Z", usage=False) + line("1970-01-01T00:30:00Z", type="user") + line("soon") + '{"usage" "assistant"\n'
        path = self.write("t.jsonl", text + line("1970-01-01T00:40:00Z")[:-5])
        self.assertEqual(PI.scan_jsonl_tail(path, 0, STEP), (len(text), {1}))
        self.assertEqual(PI.scan_jsonl_tail(path, len(text), STEP), (len(text), set()))
        self.write("t.jsonl", text + line("1970-01-01T00:40:00Z"))
        self.assertEqual(PI.scan_jsonl_tail(path, len(text), STEP), (os.path.getsize(path), {4}))
        self.assertEqual(PI.scan_jsonl_tail(path, os.path.getsize(path), STEP), (os.path.getsize(path), set()))

    def test_a_file_is_read_again_only_when_its_size_changed_and_from_the_start_when_it_shrank(self):
        path = self.write("projects/p/a.jsonl", line("2027-01-15T08:00:00Z") * 2)
        first = PI.parse_iso_utc("2027-01-15T08:00:00Z") // STEP
        with mock.patch.object(PI, "scan_jsonl_tail", wraps=PI.scan_jsonl_tail) as scan:
            self.assertEqual(self.update(), ({first}, {}))
            self.assertEqual(self.update(), ({first}, {}))
            self.assertEqual([c.args[1] for c in scan.call_args_list], [0])
            size = os.path.getsize(path)
            self.write("projects/p/a.jsonl", line("2027-01-15T08:00:00Z") * 3)
            self.update()
            self.write("projects/p/a.jsonl", line("2027-01-15T07:00:00Z"))
            self.assertEqual(self.update()[0], {first, first - 6})
            self.assertEqual([c.args[1] for c in scan.call_args_list], [0, size, 0])
        d = PI.read_json_safe(self.path("index.json"))
        self.assertEqual((list(d), d["files"]), (["files", "bins", "weeks"], {path: {"offset": os.path.getsize(path), "size": os.path.getsize(path), "mtime": os.stat(path).st_mtime}}))
        os.remove(path)
        self.update()
        self.assertEqual(PI.read_json_safe(self.path("index.json"))["files"], {})

    def test_old_steps_and_old_weeks_leave_and_a_rising_meter_is_activity(self):
        oldest = PI.oldest_step(NOW, STEP)
        self.assertEqual(oldest, (NOW - 56 * 86400) // 600)
        week, kept = NOW + 86400, NOW - 8 * 7 * 86400
        PI.atomic_write_json(self.path("index.json"), {"bins": [oldest - 1, oldest], "weeks": {str(kept - 1): 50.0, str(kept): 60.0, str(week): "9", "x": None}})
        row = {"week_resets_at": week, "five_hour_resets_at": 5, "five_hour_used": 1.0}
        history = [dict(row, ts=NOW - 3000, week_used=10.0), dict(row, ts=NOW - 2000, week_used=11.0), dict(row, ts=NOW - 1000, week_used=11.0, five_hour_used=2.0),
                   dict(row, ts=NOW, week_used=11.0, five_hour_used=None)]
        bins, weeks = self.update(history)
        self.assertEqual(bins, {oldest, (NOW - 2000) // STEP, (NOW - 1000) // STEP})
        self.assertEqual(weeks, {str(kept): 60.0, str(week): 11.0})

    def test_the_other_machine(self):
        path = self.write("peer.json", json.dumps({"bins": [1, 5, 6, "7"], "weeks": {"10": 50, "20": "x", "30": 7}}))
        self.assertEqual(PI.read_peer_bins(path, 5), {5, 6})
        self.assertEqual(PI.merged_weeks(path, {"10": 60.0, "40": 1}), {"10": 60.0, "30": 7.0, "40": 1.0})
        self.assertEqual((PI.read_peer_bins(self.path("none"), 5), PI.merged_weeks(self.path("none"), {"1": 2})), (set(), {"1": 2.0}))

    def test_the_week_before_is_found_within_an_hour(self):
        week = 7 * 86400
        self.assertEqual(PI.last_week_total({str(NOW - 3600): 80.0, str(NOW + 60): 90.0, str(NOW + week): 5.0}, NOW + week), 90.0)
        self.assertIsNone(PI.last_week_total({str(NOW - 3601): 80.0}, NOW + week))


if __name__ == "__main__":
    unittest.main()
