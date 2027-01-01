"""Tests for kit_core/cost_views.py (made-up records). Run: python -I -m unittest discover -s tools/kit_core/tests"""
import datetime
import os
import re
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from kit_core import cost_views as CV  # noqa: E402

PERIODS, DAY_NAMES, NOTES = ("D", "W", "M", "Y"), ("mo", "tu", "we", "th", "fr", "sa", "su"), ("no today", "today", "full", "none full")
with open(CV.__file__, encoding="utf-8") as f:
    N = types.SimpleNamespace(**{k: k.upper() for k in re.findall(r"\bn\.(\w+)", f.read())})   # every name the module reads, as itself in capitals


def record(usd, session="s", **more):
    return {"v": 1, "DAY": "x", "usd": usd, "n": 1, "in": 10, "cr": 30, "MAIN": {"usd": usd, "n": 1, "in": 5}, "model": {"m": {"usd": usd, "n": 1}},
            "TYPE": {"a": {"usd": usd, "n": 1, "RUNS": 2}}, "PROJECT": {"p": {"usd": usd, "n": 1}}, "SESSION": {session: usd}, **more}


class Periods(unittest.TestCase):
    def test_limits_keys_and_labels(self):
        d = datetime.date(2026, 12, 30)
        for period, limits, key, label in (("D", ("2026-12-30", "2026-12-30"), "2026-12-30", "30.12 we"), ("W", ("2026-12-28", "2027-01-03"), "2026-W53", "2026-W53 (28.12–03.01)"),
                                           ("M", ("2026-12-01", "2026-12-31"), "2026-12", "2026-12"), ("Y", ("2026-01-01", "2026-12-31"), "2026", "2026")):
            with self.subTest(period=period):
                start, end = CV.period_limits(period, d, PERIODS)
                self.assertEqual((start.isoformat(), end.isoformat()), limits)
                self.assertEqual((CV.period_key(period, d, PERIODS), CV.period_label(period, start, end, PERIODS, DAY_NAMES)), (key, label))

    def test_short_names(self):
        self.assertEqual([CV.short_model(m) for m in ("claude-opus-5-6", "claude-haiku-5-20260101", "claude-sonnet-4-5-20260101", "other")], ["Opus 5.6", "Haiku 5", "Sonnet 4.5", "other"])
        with mock.patch.object(os.path, "expanduser", return_value="/srv/x.y"):
            self.assertEqual([CV.short_project(p) for p in ("-srv-x-y-work", "-srv-x-y", "-opt-a")], ["work", "~", "opt-a"])


class Views(unittest.TestCase):
    def view(self, days, period, today="2027-01-06", tokens=False):
        first = {}
        for d in sorted(days):
            for s in days[d].get("SESSION", {}):
                first.setdefault(s, d)
        return CV.view(days, period, today, first, PERIODS, DAY_NAMES, NOTES, tokens, N)

    def test_a_line(self):
        v = self.view({"2027-01-04": record(1.0), "2027-01-06": record(3.0, "t", ADV={"usd": 0.5, "n": 2}, UNPRICED=7, AGENT_RUNS=2), "2027-01-07": {"usd": 0}}, "W")
        group = {"usd": 4.0, "n": 2}
        self.assertEqual(v["LINES"], [{
            "KEY": "2027-W01", "LABEL": "2027-W01 (04.01–10.01)", "START": "2027-01-04", "END": "2027-01-10", "ACTIVE_DAYS": 2, "PARTIAL": True, "usd": 4.0, "USD_DAY": 2.0,
            "REQUEST": 2, "tok": {"in": 20, "out": 0, "cr": 60, "cw5": 0, "cw1h": 0}, "HIT": 0.75, "SESSION_COUNT": 2, "AGENT_RUNS": 2, "ADVISOR": {"usd": 0.5, "n": 2},
            "MAIN": group, "SUB": {"usd": 0.0, "n": 0}, "model": {"m": dict(group, **{"in": 0, "out": 0, "cr": 0, "cw5": 0, "cw1h": 0, "HIT": None})},
            "PROJECT": {"p": group}, "TOP_SESSIONS": [{"id": "t", "DATE": "2027-01-06", "usd": 3.0}, {"id": "s", "DATE": "2027-01-04", "usd": 1.0}], "UNPRICED_TOKEN": 7,
            "TYPE": {"a": dict(group, RUNS=4)}}])
        self.assertEqual(v["PERIOD"], "W")
        tokens = self.view({"2027-01-04": record(1.0)}, "D", tokens=True)["LINES"][0]
        self.assertEqual((tokens["MAIN"]["in"], tokens["SUB"]["HIT"], "in" in tokens["TYPE"]["a"], "in" in tokens["PROJECT"]["p"]), (5, None, True, False))

    def test_partial_periods_stay_out_of_the_averages(self):
        days = {"2027-01-04": record(1.0), "2027-01-05": record(4.0), "2027-01-06": record(100.0)}
        self.assertEqual(self.view(days, "D")["SUMMARY"], {
            "PERIOD_COUNT": 3, "FULL_PERIOD_COUNT": 2, "NO_FULL_PERIOD": False, "TOTAL_USD": 105.0, "ACTIVE_DAYS": 3, "AVG_ACTIVE_DAY_USD": 35.0, "AVG_PERIOD_USD": 2.5,
            "AVG_PERIOD_NOTE": "no today", "BUSIEST": {"LABEL": "05.01 tu", "usd": 4.0}, "CHEAPEST": {"LABEL": "04.01 mo", "usd": 1.0}, "CHEAPEST_NOTE": "no today", "POOL_COUNT": 2})
        notes = [self.view(x, p, t)["SUMMARY"]["AVG_PERIOD_NOTE"] for x, p, t in (({"2027-01-06": record(1.0)}, "D", "2027-01-06"), (days, "W", "2027-02-01"), (days, "M", "2027-02-01"))]
        self.assertEqual(notes, ["today", "full", "none full"])
        self.assertEqual(self.view({}, "D")["SUMMARY"], {"PERIOD_COUNT": 0, "FULL_PERIOD_COUNT": 0, "NO_FULL_PERIOD": True})

    def test_all_views(self):
        days = {"2027-01-04": record(1.0), "2027-01-05": record(1.0), "2027-01-06": record(1.5, "t")}
        V = CV.all_views(days, "2027-01-06", datetime.timezone.utc, "UTC", "a note", PERIODS, DAY_NAMES, NOTES, False, N)
        self.assertEqual(list(V), ["CREATED", "TIME_ZONE", "TODAY", "NOTE", "SCOPE", "TOP_SESSIONS", "D", "W", "M", "Y"])
        self.assertEqual((V["SCOPE"], V["TOP_SESSIONS"]), ({"FIRST_DAY": "2027-01-04", "LAST_DAY": "2027-01-06", "ACTIVE_DAYS": 3},
                                                           [{"id": "s", "DATE": "2027-01-04", "usd": 2.0}, {"id": "t", "DATE": "2027-01-06", "usd": 1.5}]))
        both = CV.combine(V["D"]["LINES"], N)
        self.assertEqual((both["usd"], both["MAIN"], both["SUB"], both["ADVISOR"], both["model"]), (3.5, {"usd": 3.5}, {"usd": 0.0}, {"usd": 0.0, "n": 0}, {"m": {"usd": 3.5}}))


class Windows(unittest.TestCase):
    def test_hours_and_the_share_of_a_day(self):
        hours = {9: {"usd": 1.0, "MAIN": 1.0, "ADV": 0.25, "model": {"a": 1.0}}, 10: {"usd": 2.0, "SUB": 2.0, "model": {"a": 0.5, "b": 1.5}}}
        days = {"d": {"usd": 8.0, "MAIN": {"usd": 6.0}, "SUB": {"usd": 2.0}, "ADV": {"usd": 1.0}, "model": {"b": {"usd": 8.0}}}}

        def parts(length, now_h, first, hour_usd, day_usd):
            self.assertEqual((length, now_h, first, hour_usd, day_usd), (7, 10, 9, {9: 1.0, 10: 2.0}, {"d": 8.0}))
            return [("s", 9, 1.0), ("s", 10, 1.0), ("g", "d", 0.5)]
        self.assertEqual(CV.rolling_windows(days, hours, 10, (("7 days", 7),), parts, N), [{
            "LABEL": "7 days", "WINDOW_DAYS": 7, "usd": 7.0, "MAIN": {"usd": 4.0}, "SUB": {"usd": 3.0}, "ADVISOR": {"usd": 0.75, "n": 0}, "model": {"b": {"usd": 5.5}, "a": {"usd": 1.5}},
            "HOUR_COUNT": 2, "COMPLETED_USD": 4.0}])
        self.assertEqual(CV.rolling_windows({}, {}, 10, (("7 days", 7),), lambda *a: [], N)[0]["usd"], 0.0)


if __name__ == "__main__":
    unittest.main()
