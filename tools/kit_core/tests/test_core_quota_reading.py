"""kit_core/quota_reading.py with made-up files. Run: python -I -m unittest discover -s tools/kit_core/tests"""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.realpath(os.path.join(HERE, "..", "..")))
from kit_core import quota_reading as Q  # noqa: E402

NOW = 1_800_000_000.0                       # 2027-01-15 08:00 UTC
DAY, NONE, NAN, INF, HUGE = 86400, (None, None), float("nan"), float("inf"), 10 ** 400


def text(t):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(t))


class Folder(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="quota-reading-")
        self.addCleanup(shutil.rmtree, self.d, True)
        self.file = os.path.join(self.d, "file.json")

    def write(self, content, encoding="utf-8"):
        with open(self.file, "w", encoding=encoding) as f:
            f.write(content if isinstance(content, str) else json.dumps(content))


class Pace(Folder):
    def test_the_file_and_its_time(self):
        self.assertEqual(Q.read_pace(self.file), (None, 0.0))
        for content, time_ in (({"updated": 5}, 5.0), ({"updated": "5.5"}, 5.5), ({"a": 1}, 0.0), ({"updated": None}, 0.0)):
            self.write(content, "utf-8-sig")
            self.assertEqual(Q.read_pace(self.file), (content, time_))
        for content in ("{", "", "[1]", "3", "null", '{"updated": "x"}', '{"updated": [1]}'):
            self.write(content)
            self.assertEqual(Q.read_pace(self.file), (None, 0.0), content)

    def week(self, updated=NOW, **fields):
        return Q.week_of_pace({"week_used": 40, "week_resets_at": NOW + DAY, **fields}, updated, NOW, 3600)

    def test_a_weekly_reading(self):
        self.assertEqual(self.week(), (40, NOW + DAY))
        self.assertEqual(self.week(week_used=39.6, week_resets_at=str(NOW + DAY)), (40, NOW + DAY))
        for used, good in ((0, True), (100, True), (-0.1, False), (100.1, False), (True, False), ("40", False), (None, False), (NAN, False)):
            self.assertEqual(self.week(week_used=used) != NONE, good, used)
        for ahead, good in ((0, False), (1, True), (8 * DAY, True), (8 * DAY + 1, False), (NAN, False)):
            self.assertEqual(self.week(week_resets_at=NOW + ahead) != NONE, good, ahead)
        for age, good in ((-60, True), (3600, True), (3601, False), (NAN, False)):
            self.assertEqual(self.week(updated=NOW - age) != NONE, good, age)
        for reset in (None, "x", [1]):
            self.assertEqual(self.week(week_resets_at=reset), NONE)
        self.assertEqual(Q.week_of_pace(None, 0.0, NOW, 3600), NONE)

    def test_a_time_that_is_no_finite_number_is_no_reading(self):
        for v in ("Infinity", "-Infinity", "NaN", '"inf"', str(HUGE)):
            self.write('{"updated": %s}' % v)
            self.assertEqual(Q.read_pace(self.file), (None, 0.0), v[:9])
        for v in (INF, -INF, "inf", HUGE):
            self.assertEqual((self.week(week_resets_at=v), self.week(week_used=v)), (NONE, NONE), str(v)[:9])

    def test_the_check_of_a_window(self):
        for used, reset, reading in ((12.5001, NOW + 60, (13, NOW + 60)), (12, NOW + 61, NONE), (12, NOW, NONE), (HUGE, NOW + 60, NONE), (True, NOW + 60, NONE)):
            self.assertEqual(Q.plausible(used, reset, NOW, 60), reading)

    def test_the_median_and_the_mode(self):
        self.assertEqual(Q.forecast({"p50": 106.6, "mode": "TIGHT"}), (107, "TIGHT"))
        self.assertEqual([Q.forecast({"p50": v})[0] for v in (0, 1000, -1, 1001, True, "5", None, NAN, INF, HUGE)], [0, 1000] + [None] * 8)
        self.assertEqual([Q.forecast({"mode": v})[1] for v in ("a|b", "", 5, None)], [None] * 4)
        self.assertEqual((Q.forecast({}), Q.forecast(None)), (NONE, NONE))

    def test_when_the_limit_runs_out(self):
        self.assertEqual(Q.run_out({"runout_at": NOW + 7200}, NOW, "lasts"), (text(NOW + 7200), text(NOW)))
        self.assertEqual(Q.run_out({"runout_at": None, "p50": 80.0}, NOW, "lasts"), ("lasts", text(NOW)))
        for pace, updated in (({"p50": 80.0}, NOW), ({"runout_at": None}, NOW), ({"runout_at": None, "p50": "80"}, NOW), ({"runout_at": 0, "p50": 80}, NOW),
                              ({"runout_at": True, "p50": 80}, NOW), ({"runout_at": "5", "p50": 80}, NOW), ({"runout_at": NOW}, 0.0), (None, 0.0), (None, NOW)):
            self.assertEqual(Q.run_out(pace, updated, "lasts"), NONE, pace)

    def test_a_run_out_that_is_no_date_is_none(self):
        for v in (INF, -INF, NAN, HUGE, 1e30):
            self.assertEqual(Q.run_out({"runout_at": v, "p50": 80}, NOW, "lasts"), NONE, str(v)[:9])
        for v in (INF, NAN, HUGE, True):
            self.assertEqual(Q.run_out({"runout_at": None, "p50": v}, NOW, "lasts"), NONE, str(v)[:9])
        self.assertEqual(Q.run_out({"runout_at": None, "p50": 80}, 1e30, "lasts"), NONE)

    def test_the_reset_of_the_5_hour_window(self):
        for t, good in ((NOW + 7200, True), (NOW - 7200, True), (NOW + 6 * 3600, True), (NOW + 6 * 3600 + 1, False), (0, False), (-5, False), (True, False),
                        ("5", False), (None, False), (NAN, False), (INF, False), (HUGE, False)):
            self.assertEqual(Q.five_hour_reset({"five_hour_resets_at": t}, NOW), text(t) if good else None, t)
        self.assertEqual((Q.five_hour_reset({}, NOW), Q.five_hour_reset(None, NOW)), (None, None))


if __name__ == "__main__":
    unittest.main()
