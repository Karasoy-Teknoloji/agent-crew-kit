"""Tests for kit_core/cost_ratio.py (made-up numbers). Run: python -I -m unittest discover -s tools/kit_core/tests"""
import json
import os
import re
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from kit_core import cost_ratio as CR  # noqa: E402

NOW, WEEK = 1_800_000_000, 1_800_200_000
with open(CR.__file__, encoding="utf-8") as f:
    N = types.SimpleNamespace(**{k: k.upper() for k in re.findall(r"\bn\.(\w+)", f.read())})   # every name the module reads, as itself in capitals


def steady(spend, step=4, end=NOW):
    """The percent rises by `step` every hour, `spend` has the dollars of each hour: (rows, minutes)."""
    start = end - 3600 * (len(spend) + 1)
    rows = [(start + 3600 * i, step * i, WEEK) for i in range(len(spend) + 2)]
    return rows, {(start + 3600 * (i + 2)) // 60: usd for i, usd in enumerate(spend)}


class Windows(unittest.TestCase):
    def test_only_a_rise_that_was_seen_is_a_point(self):
        rows = [(4, 15, WEEK), (1, 10, WEEK), (2, 14, WEEK), (3, 12, WEEK), (5, 50, CR.FAKE_RESET), (6, 50, 0), (7, 3, WEEK + 1)]
        self.assertEqual(CR.points(rows), {WEEK: [(2, 14), (4, 15)]})

    def test_windows_do_not_overlap(self):
        self.assertEqual(CR.windows({1: [(1, 1), (2, 3), (3, 5), (4, 8), (5, 12)], 2: [(6, 1), (7, 4)]}), [(1, 3, 4), (3, 5, 7)])
        self.assertEqual(CR.windows({1: [(1, 1), (2, 3)]}, step=2), [(1, 2, 2)])

    def test_median(self):
        self.assertEqual([CR.median(x) for x in ([3, 1, 2], [4, 1, 2, 3])], [2, 2.5])


class Ratio(unittest.TestCase):
    def test_outliers_are_dropped(self):
        rows, minutes = steady([8, 8, 12, 8, 100, 1])
        self.assertEqual(CR.compute(rows, minutes, N, NOW), {"usd_per_pct": 36 / 16, "n": 4, "DROPPED": 2, "STEP": 4, "MEDIAN": 2.0, "WINDOW_DAYS": 7})

    def test_the_start_minute_is_out_and_the_end_minute_is_in(self):
        rows, minutes = steady([8, 8, 8, 8])
        minutes.update({(NOW - 4 * 3600) // 60: 50, NOW // 60 + 1: 50})
        self.assertEqual(CR.compute(rows, minutes, N, NOW)["usd_per_pct"], 2.0)

    def test_no_result(self):
        rows, minutes = steady([8, 8, 8, 8])
        for name, args in (("too few", (*steady([8, 8, 8]), N, NOW)), ("nothing spent", (rows, {}, N, NOW)), ("too old", (rows, minutes, N, NOW + 7 * 86400 + 1)),
                           ("too few kept", (*steady([8, 8, 8, 100]), N, NOW)), ("empty", ([], {}, N, NOW))):
            with self.subTest(name):
                self.assertIsNone(CR.compute(*args))
        self.assertEqual([CR.compute(rows, minutes, N, NOW + 7 * 86400 - h * 3600, min_windows=1)["n"] for h in (0, 1, 3)], [1, 2, 4])   # a window counts up to its 7th day

    def test_minutes_of_a_scan(self):
        self.assertEqual(CR.minute_sums({"a": {"m": {"5": 1.0, "6": 2.0}}, "b": {"m": {"5": 0.5}}, "c": {"m": None}, "d": {}}, "m"), {5: 1.5, 6: 2.0})


class Plan(unittest.TestCase):
    def test_account_tiers(self):
        self.assertEqual([CR.tier_price(*x) for x in (("default_max_20x", "max"), ("default_max_5x", "pro"), ("other", "pro"), ("other", "team"), ("", ""))],
                         [(200, "default_max_20x"), (100, "default_max_5x"), (20, "pro"), (None, ""), (None, "")])

    def test_a_setting(self):
        self.assertEqual([CR.plan_of_text(x) for x in ("max 200\n", "100", "20", "50", "x", "", None)], [200.0, 100.0, 20.0, None, None, None, None])
        self.assertAlmostEqual(CR.week_usd(200), 46.153846, places=6)


class Files(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="core-ratio-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.path = os.path.join(self.root, "sub", "r.json")

    def write(self, text, name="f"):
        path = os.path.join(self.root, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def refresh(self, rows, minutes, plan, now=NOW):
        o = CR.refresh(self.path, rows, minutes, plan, ("no plan", "no data"), N, now)
        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(json.load(f), o)
        return o

    def test_history(self):
        path = self.write("ts,week,five,reset\n5,10,,100.0,x\n\n6,x,,1\n7,11\n8,12,3,200\n")
        self.assertEqual((CR.read_history(path), CR.read_history(path + "x")), ([(5.0, 10.0, 100), (8.0, 12.0, 200)], []))

    def test_plan_file(self):
        for text, want in (('{"plan_usd_monthly": 55}', 55.0), ('\ufeff{"plan_usd_monthly": 5.5}', 5.5), ('{"plan_usd_monthly": true}', None), ('{"plan_usd_monthly": 0}', None),
                           ('{"plan_usd_monthly": "5"}', None), ("[]", None), ("{", None)):
            with self.subTest(text):
                self.assertEqual(CR.plan_of_file(self.write(text)), want)
        self.assertIsNone(CR.plan_of_file(self.path))

    def test_the_result_file(self):
        good = steady([8, 8, 8, 8])
        without = {"usd_per_pct": 2.0, "n": 4, "DROPPED": 0, "STEP": 4, "MEDIAN": 2.0, "WINDOW_DAYS": 7}
        self.assertEqual(self.refresh([], {}, 200), {"t": NOW, "MISSING": "no data"})
        self.assertEqual(self.refresh(*good, None), dict(without, t=NOW, MISSING="no plan"))
        self.assertIsNone(CR.read_coefficient(self.path, N, NOW))
        want = self.refresh(*good, 260)
        self.assertEqual(want, dict(without, t=NOW, plan=260, WEEK_USD=60.0, COEFFICIENT=0.3))
        self.assertEqual(self.refresh([], {}, 200, NOW + 9), want)                                             # the last good one stays
        self.assertEqual(os.listdir(os.path.dirname(self.path)), ["r.json"])
        if os.name == "posix":
            self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        self.assertEqual([CR.read_coefficient(self.path, N, NOW + x) for x in (0, 3 * 86400, 3 * 86400 + 1)], [0.3, 0.3, None])
        self.assertEqual(CR.read_coefficient(self.path, N, NOW + 9 * 86400, max_age=10 * 86400), 0.3)

    def test_a_broken_result_file(self):
        for text in ("", "[]", '{"COEFFICIENT": "x"}', '{"COEFFICIENT": -1, "t": %d}' % NOW, '{"COEFFICIENT": 1, "t": "x"}', '{"COEFFICIENT": 1}'):
            with self.subTest(text):
                self.assertIsNone(CR.read_coefficient(self.write(text), N, NOW))


if __name__ == "__main__":
    unittest.main()
