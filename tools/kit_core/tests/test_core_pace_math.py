"""Tests for kit_core/pace_math.py. Run: python -I -m unittest discover -s tools/kit_core/tests"""
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from kit_core import pace_math as pm  # noqa: E402

ZONE = timezone(timedelta(hours=2))
HOUR, DAY = 3600, 86400
MODES = ("slow", "even", "fast")
DAYS = ["d%d" % i for i in range(7)]


def local(epoch):
    return datetime.fromtimestamp(epoch, ZONE)


def at(day, hour=0, minute=0):
    """Epoch of an hour of a day of March 2027; the 1st is a Monday."""
    return int(datetime(2027, 3, day, hour, minute, tzinfo=ZONE).timestamp())


def work(days, first=9, last=19):
    return {t // pm.TEN_MIN for d in days for t in range(at(d, first), at(d, last), pm.TEN_MIN)}


def row(ts, used, reset):
    return {"ts": ts, "week_used": used, "week_resets_at": reset}


def flat(weekday):
    return [1.0 / 24.0] * 24


class Rates(unittest.TestCase):
    def setUp(self):
        self.reset, self.now = at(8), at(4, 12)
        self.bins = work([1, 2, 3, 4], 9, 19)

    def rate(self, history=(), used=33.0, bins=None, **kw):
        kw = {"last_week": None, "prior": None, "default": 2.0, **kw}
        return pm.choose_rate(list(history), self.reset, used, self.reset - 7 * DAY, self.now, self.bins if bins is None else bins, **kw)

    def test_active_hours(self):
        self.assertEqual(pm.active_hours_between(self.bins, at(1), at(2)), 10.0)
        self.assertEqual(pm.active_hours_between(self.bins, at(1, 10), at(1, 11)), 1.0)

    def test_the_last_day_is_blended_with_the_week(self):
        got = self.rate([row(at(3, 12), 13.0, self.reset)])
        self.assertEqual((got["source"], got["week"], got["recent"]), ("blend", 1.0, 2.0))
        self.assertAlmostEqual(got["rate"], 1.6)

    def test_the_next_known_rate_stands_in(self):
        self.assertEqual(self.rate()["source"], "week")
        self.assertEqual([self.rate(bins=set(), **kw)["source"] for kw in ({"last_week": 1.0, "prior": 3.0}, {"prior": 3.0}, {})],
                         ["last_week", "prior", "default"])
        self.assertEqual(self.rate(bins=set(), prior=0.0)["rate"], 0.0)          # a rate of 0 is known

    def test_another_week_and_a_falling_meter_say_nothing(self):
        self.assertIsNone(self.rate([row(at(3, 12), 13.0, self.reset - 7 * DAY)])["recent"])
        self.assertIsNone(self.rate([row(at(3, 12), 50.0, self.reset)])["recent"])

    def test_swing_of_finished_days(self):
        history, used = [], 0.0
        for i, gain in enumerate((5.0, 5.0, 10.0, 15.0, 10.0), 1):
            used += gain
            history.append(row(at(i, 20), used, self.reset))
        ratios = pm.daily_rate_ratios(history, work(range(1, 6)), at(6, 12), local)
        self.assertEqual(ratios, [0.5, 1.0, 1.5, 1.0])
        self.assertEqual(pm.daily_rate_ratios(history, work(range(1, 6)), at(5, 21), local), [])       # today is not finished: 3 days


class Stretch(unittest.TestCase):
    def test_the_stretch_going_on_grows_in_weight_towards_the_end(self):
        bins, now = work([4], 9, 12), at(4, 12)
        self.assertEqual(pm.current_stretch_start(bins, now), at(4, 9))
        self.assertIsNone(pm.current_stretch_start(bins, at(4, 16)))

        def weight(hours):
            return pm.persistence(bins, [], now + DAY, 10.0, now, 2.0, now + hours * HOUR)["weight"]
        self.assertEqual((weight(30), weight(12), weight(0)), (0.0, 0.5, 0.95))


class Profile(unittest.TestCase):
    def test_finished_days_without_the_cut_short_oldest(self):
        by_weekday, share, days = pm.build_daily_profile(work([1], 15, 19) | work([2, 4]) | work([5], 9, 11), at(5, 12), local)
        self.assertEqual(days, [10.0, 0.0, 10.0])
        self.assertEqual(dict(by_weekday), {1: [10.0], 2: [0.0], 3: [10.0]})     # a day off between two work days counts
        self.assertAlmostEqual(share(0)[9], 0.1)
        self.assertEqual(share(0)[3], 0.0)
        self.assertEqual(pm.build_daily_profile(set(), at(5), local)[1](0), flat(0))

    def test_the_plan_goes_before_what_was_learned(self):
        day, learned = date(2027, 3, 6), ({5: [4.0, 6.0]}, [8.0])
        self.assertEqual(pm.daily_hours_resolved(day, {"2027-03-06": 1.0}, {5: 2.0}, *learned), (1.0, "plan_date"))
        self.assertEqual(pm.daily_hours_resolved(day, {}, {5: 0.0}, *learned), (0.0, "plan_weekday"))
        self.assertEqual(pm.daily_hours_resolved(day, {}, {}, *learned), (5.0, "weekday_mean"))
        self.assertEqual(pm.daily_hours_resolved(day, {}, {}, {}, [8.0]), (8.0, "overall_mean"))
        self.assertEqual(pm.daily_hours_resolved(day, {}, {}, {}, []), (pm.DAY_HOURS, "default"))

    def test_segments_end_at_midnight(self):
        segs = pm.build_segments(local(at(4, 12)), local(at(6, 9)))
        self.assertEqual([(d.day, (b - a).total_seconds() / HOUR) for d, a, b in segs], [(4, 12.0), (5, 24.0), (6, 9.0)])
        self.assertEqual(len(pm.build_segments(local(at(4, 12)), local(at(4, 13)))), 1)
        self.assertAlmostEqual(pm.share_in_range(flat(0), local(at(4, 12)), local(at(4, 13, 30))), 1.5 / 24)


class Project(unittest.TestCase):
    def project(self, now=at(4, 12), end=at(8), used=40.0, rate=1.0, source="week", **kw):
        return pm.project(now, end, end, used, rate, source, [], work([1, 2, 3, 4], 9, 12), local, **kw)

    def test_same_arguments_same_numbers(self):
        self.assertEqual(self.project(), self.project())
        self.assertLess(self.project()["p10"], self.project()["p50"])

    def test_the_plan_moves_the_forecast(self):
        free = self.project(dates={"2027-03-05": 0.0, "2027-03-06": 0.0, "2027-03-07": 0.0}, weekday_hours={3: 0.0})
        self.assertEqual((free["p50"], free["active_hours_left"]), (40.0, 0.0))
        self.assertLess(self.project(weekday_prior={5: 0.1, 6: 0.1})["p50"], self.project()["p50"])

    def test_last_week_pulls_by_the_part_of_the_week_left(self):
        got = self.project(used=0.0, end=at(4, 12) + 7 * DAY, last_week=(90.0, 50.0))
        self.assertEqual(got["anchor_weight"], 1.0)
        self.assertAlmostEqual(got["p50"], 90.0, delta=1.5)
        self.assertIsNone(self.project()["anchor_weight"])

    def test_never_more_active_hours_than_clock_hours(self):
        self.assertLessEqual(self.project(now=at(4, 9), end=at(4, 11), weekday_hours={3: 500.0})["active_hours_left"], 2.0)

    def test_run_out(self):
        now, end = at(4, 19), at(4, 21)
        day = {date(2027, 3, 4): 10.0}
        self.assertAlmostEqual(pm.runout_time(now, end, 86.0, 102.0, day, flat, 1.0, local), now + 105 * 60, delta=1)
        self.assertIsNone(pm.runout_time(now, end, 86.0, 99.9, day, flat, 1.0, local))
        self.assertEqual(pm.runout_time(now, end, 100.0, 104.0, day, flat, 0.5, local), now)


class Shown(unittest.TestCase):
    def fields(self, runout, reset):
        return pm.runout_fields(runout, reset, local(at(4, 12)), local, DAYS, ("H", "M"))

    def test_run_out_label_and_idle_time(self):
        got = self.fields(at(4, 20, 45), at(4, 21))
        self.assertEqual((got["runout_at"], got["runout_label"], got["idle_min"], got["idle_label"]), (at(4, 20, 45), "20:45", 15, "15M"))
        self.assertEqual(self.fields(at(5, 20), at(5, 21, 30))["runout_label"], "d4 20:00")
        self.assertEqual([self.fields(at(5), at(5) + 60 * m)["idle_label"] for m in (0, 59, 60, 90)], ["0M", "59M", "1H", "1H30M"])
        self.assertEqual(set(self.fields(None, at(5)).values()), {None})

    def mode(self, *a, **kw):
        return pm.decide_mode(MODES, *a, **kw)

    def test_modes_and_their_reasons(self):
        self.assertEqual(self.mode(None, 101.0, 105.0), ("fast", "p50 101.0>100 or p90 105.0>110"))
        self.assertEqual(self.mode(None, 75.0, 85.0), ("slow", "p50 75.0<80 and p90 85.0<100"))
        self.assertEqual(self.mode(None, 91.0, 95.0), ("even", "p50 91.0, p90 95.0 in normal range"))

    def test_a_mode_is_held_past_its_threshold(self):
        self.assertEqual(self.mode("slow", 84.0, 100.0), ("slow", "slow held: p50 84.0<85, p90 100.0<105"))
        self.assertEqual(self.mode("fast", 96.0, 104.0), ("fast", "fast held: p50 96.0>95 or p90 104.0>105"))
        self.assertEqual(self.mode("SLOW", 84.0, 100.0)[0], "even")              # a name the side does not use holds nothing

    def test_only_the_median_counts_early(self):
        self.assertEqual([self.mode(p, m, 120.0, use_p90=False)[0] for p, m in ((None, 104.0), ("fast", 102.0), ("fast", 99.0), (None, 106.0),
                                                                                (None, 79.0), ("slow", 84.0))],
                         ["even", "fast", "even", "fast", "slow", "slow"])

    def test_the_goal_scales_every_threshold(self):
        self.assertEqual(self.mode(None, 91.0, 95.0, goal=90.0), ("fast", "p50 91.0>90 or p90 95.0>99"))
        self.assertEqual(self.mode("slow", 76.0, 92.0, goal=90.0)[1], "slow held: p50 76.0<76.5, p90 92.0<94.5")


if __name__ == "__main__":
    unittest.main()
