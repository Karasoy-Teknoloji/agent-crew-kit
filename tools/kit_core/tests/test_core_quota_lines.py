"""Tests for kit_core/quota_lines.py. Run: python -I -m unittest discover -s tools/kit_core/tests"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from kit_core import quota_lines as ql  # noqa: E402

MIN, HOUR, DAY = 60, 3600, 86400
RESET = 1_800_000_000
ODD = (None, "x", "50", True, float("nan"), float("inf"), [], {})


def rows(*values, step=600, reset=RESET):
    """Readings `step` seconds apart; ts counts from 0."""
    return [{"ts": i * step, "week_used": float(v), "week_resets_at": reset} for i, v in enumerate(values)]


class Numbers(unittest.TestCase):
    def test_only_a_real_number_is_one(self):
        self.assertEqual([ql.finite(v) for v in ODD], [None] * len(ODD))
        self.assertEqual((ql.finite(3), ql.finite(-0.5)), (3.0, -0.5))

    def test_a_figure_written_as_text_counts_in_a_plan(self):
        self.assertEqual(ql.plan_number({"a": "12.5"}, "a"), 12.5)
        for plan in (None, {}, *({"a": v} for v in ("x", "nan", "inf", True, None, []))):
            self.assertIsNone(ql.plan_number(plan, "a"), plan)


class Line(unittest.TestCase):
    def line(self, left, gap=30 * MIN, **kw):
        return ql.quota_line(RESET - left, RESET, 5 * HOUR, gap, **kw)

    def test_from_0_at_the_start_to_the_top_at_the_gap(self):
        self.assertEqual([self.line(m * MIN) for m in (400, 300, 165, 30, 1)], [0.0, 0.0, 50.0, 100.0, 100.0])
        self.assertEqual(self.line(150 * MIN, gap=0, top=80.0), 40.0)
        self.assertEqual(self.line(299 * MIN, gap=5 * HOUR), 100.0)          # no ramp left

    def test_no_live_window_has_no_line(self):
        self.assertEqual([self.line(0), self.line(-1)], [None, None])
        for odd in ODD:
            self.assertIsNone(ql.quota_line(RESET - 1, odd, 5 * HOUR, 0), odd)
            self.assertIsNone(ql.quota_line(odd, RESET, 5 * HOUR, 0), odd)

    def test_a_later_start_moves_the_ramp(self):
        self.assertEqual(self.line(HOUR, gap=0, start=RESET - 2 * HOUR), 50.0)
        for start in (RESET - 6 * HOUR, RESET, None, "x"):                    # before the window, still to come, unknown
            self.assertEqual(self.line(HOUR, gap=0, start=start), 80.0, start)

    def test_below_is_strict_and_never_a_guess(self):
        self.assertEqual([ql.below_line(u, 50.0) for u in (49.9, 50.0, 51)], [True, False, False])
        self.assertFalse(ql.below_line(0, None))
        self.assertEqual([ql.below_line(u, 50.0) for u in ODD], [False] * len(ODD))

    def test_a_gap_is_a_whole_number_of_minutes_inside_the_window(self):
        for bad in (-1, 301, 30.0, *ODD):
            self.assertEqual((ql.valid_gap(bad), ql.gap_setting(bad, 20)), (False, 20), bad)
        self.assertEqual([ql.gap_setting(v, 20) for v in (0, 45, 300)], [0, 45, 300])
        self.assertEqual(ql.gap_setting(61, 20, most=60), 20)


class MeterReset(unittest.TestCase):
    def start(self, *values):
        """Number of the reading the meter counts from, None = no reset seen."""
        got = ql.week_meter_start(rows(*values), RESET, RESET)
        return None if got is None else got // 600

    def test_a_fall_is_a_reset_and_a_dip_is_not(self):
        self.assertIsNone(self.start(10, 20, 30, 29, 31))
        self.assertEqual(self.start(50, 60, 1, 2, 3), 2)
        self.assertEqual(self.start(50, 60, 0, 30, 0, 5), 2)                  # back at the level before the jump: an old session spoke
        self.assertEqual(self.start(60, 0, 1, 2, 3, 40, 41, 42, 43, 5), 9)    # the jump was followed by real use, so this is a second reset

    def test_another_week_and_later_readings_do_not_count(self):
        self.assertIsNone(ql.week_meter_start(rows(60, 0, reset=RESET - 7 * DAY), RESET, RESET))
        self.assertIsNone(ql.week_meter_start(rows(60, 0), RESET, 599))
        self.assertIsNone(ql.week_meter_start([], RESET, RESET))

    def test_old_values_are_left_out(self):
        history = rows(60, 0, 4, 60, 8, 7, 30, 90, 70)
        self.assertEqual([x["week_used"] for x in ql.rows_since(history, RESET, 600, 70.0)], [0, 4, 8, 7, 30, 70])
        self.assertEqual(ql.rows_since(history, RESET - 1, 600, 70.0), [])


class Share(unittest.TestCase):
    PLAN = {"five_hour_reserve_percent": 30}

    def share(self, used, left, forecast, **plan):
        return ql.five_hour_share({**self.PLAN, **plan}, used, RESET, RESET - left * MIN, forecast, 30)

    def test_settings(self):
        self.assertEqual([ql.five_hour_reserve_setting({"five_hour_reserve_percent": v}) for v in (0, "30", 250, -5, None)], [0.0, 30.0, 100.0, 0.0, None])
        self.assertEqual([ql.five_hour_release_setting({"five_hour_release_minutes": v}, 25) for v in (0, 400, -5, "x")], [0.0, 300.0, 0.0, 25])

    def test_it_holds_until_the_last_minutes(self):
        self.assertEqual(self.share(69, 31, 80), {"percent": 30.0, "from": 70.0, "release_at": RESET - 30 * MIN, "released": False, "holds": False})
        self.assertTrue(self.share(70, 31, 80)["holds"])
        got = self.share(70, 30, 80)
        self.assertEqual((got["released"], got["holds"]), (True, False))
        self.assertEqual([self.share(70, 30, f)["holds"] for f in (100, None)], [True, True])      # it fills up, or nobody knows

    def test_never_released_unknown_or_over(self):
        got = self.share(70, 1, 80, five_hour_release_minutes=0)
        self.assertEqual((got["release_at"], got["holds"]), (None, True))
        self.assertFalse(self.share(None, 30, 100)["holds"])
        self.assertEqual((self.share(90, 0, 80)["release_at"], self.share(90, 0, 80)["holds"]), (None, False))
        for plan in (None, {}, {"five_hour_reserve_percent": 0}):
            self.assertIsNone(ql.five_hour_share(plan, 90, RESET, RESET - 60, 80, 30), plan)


if __name__ == "__main__":
    unittest.main()
