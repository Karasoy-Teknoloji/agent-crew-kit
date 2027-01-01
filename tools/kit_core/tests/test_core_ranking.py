"""Tests for kit_core/ranking.py (made-up people and numbers). Run: python -I -m unittest discover -s tools/kit_core/tests"""
import datetime
import re
import sys
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from kit_core import ranking as RK  # noqa: E402

with open(RK.__file__, encoding="utf-8") as f:
    N = types.SimpleNamespace(**{k: k.upper() for k in re.findall(r"\b(?:n|names)\.(\w+)", f.read())})   # every name the module reads, as itself in capitals
TITLES = tuple(["c%d" % i for i in range(k)] for k in (19, 21, 28, 30))
R = RK.Ranking(N, (("big", "Big"), ("mid", "Mid"), ("small", "Small"), ("new", "New")), "rest", (100, 200), "enough", ("on", "off"), TITLES, longer_rows=True)
FULL = "| 2026-12-20 | 1 | 20 | 300 | 45 | $200 | 2026-12-18 | 90 | 1.5 | 0.0 | 0.0 | 0.0 | 2.0 | 3.0 | 0.0 | 0.0 | 0.0 | 0.0 | 4 | 50 | 6 | 80 | 2026-12-25 10:00 | FAST | " \
       "enough | 2026-12-20 09:00 | on | 2026-12-20 09:30 |"


def record(date, **more):
    return {**R.parse(FULL)[0], "DATE": date, **more}


class Texts(unittest.TestCase):
    def test_names_times_and_numbers(self):
        self.assertEqual([RK.clean_name(x) for x in ("A·B|@c\n\u2028<d>", None, "x" * 40)], ["A B c d", "", "x" * 30])
        self.assertEqual([RK.reset_text(x) for x in ("2026-11-01 12:00", "2026-11-1 12:00", None)], ["01.11 12:00", "—", "—"])
        zone = datetime.timezone(datetime.timedelta(hours=3))
        self.assertEqual([RK.time_text(x, zone) for x in (1_800_000_000, "2027-01-15T08:00:00+00:00", "x", None)], ["15.01 11:00", "15.01 11:00", "—", "—"])
        self.assertEqual([RK.cell(x) for x in (None, 3, 2.25)] + [RK.cell(2.25, 0)], ["—", "3", "2.2", "2"])
        self.assertEqual([RK.trend_text(*x, "new", "same") for x in ((5, None), (5, 0), (102, 100), (110, 100), (80, 100))], ["new", "new", "same", "▲ +10%", "▼ -20%"])

    def test_lines(self):
        self.assertEqual([R.lines_text(*x) for x in ((950, 12340), (1_200_000, 0), (None, 1))], ["+950 / −12.3K", "+1.2M / −0", "—"])
        self.assertEqual([R.usd_per_1000_lines(5, *x) for x in ((1000, 1000), (0, 0), (None, 1))], ["$2.50", "—", "—"])
        comma = RK.Ranking(N, (), "rest", (), "enough", (), TITLES, decimal=",")
        self.assertEqual((comma.lines_text(1500, 1), comma.usd_per_1000_lines(5, 1000, 1000)), ("+1,5K / −1", "$2,50"))


class Row(unittest.TestCase):
    def test_a_row_and_its_record(self):
        r, cells = R.parse(FULL)
        self.assertEqual(r, {
            "DATE": "2026-12-20", "d24": 1, "d7": 20, "d30": 300, "QUOTA": 45, "plan": 200, "WEEK": "2026-12-18", "WEEK_USD": 90, "commit": 4, "ADD": 50, "DELETE": 6,
            "usd": {"big": 1.5, "mid": 0.0, "small": 0.0, "new": 0.0, "rest": 2.0}, "tok": {"big": 3.0, "mid": 0.0, "small": 0.0, "new": 0.0, "rest": 0.0},
            "FORECAST": 80, "RESET": "2026-12-25 10:00", "MODE": "FAST", "END_AT": "enough", "FORECAST_TIME": "2026-12-20 09:00", "slack": "on", "SLACK_LAST": "2026-12-20 09:30"})
        self.assertEqual((R.build(r), len(cells)), (FULL, 28))
        self.assertEqual(R.build(r, ["a", "b"]), FULL + " a | b |")
        empty = {"DATE": "2026-12-20", "d24": 0, "d7": 0, "d30": 0, "usd": {}, "tok": {}}
        self.assertEqual({k: v for k, v in R.parse(R.build(empty))[0].items() if v}, {"DATE": "2026-12-20", "usd": dict.fromkeys(R.families, 0.0), "tok": dict.fromkeys(R.families, 0.0)})

    def test_older_and_newer_rows(self):
        cells = FULL.strip("|").split("|")
        old, _ = R.parse("|" + "|".join(cells[:21]) + "|")
        self.assertEqual((old["DELETE"], old["FORECAST"], old["END_AT"], old["slack"]), (6, None, None, None))
        self.assertEqual(len(R.parse(FULL + " a | b | later |")[1]), 30)
        exact = RK.Ranking(N, R.models, "rest", (100, 200), "enough", ("on", "off"), TITLES)
        self.assertEqual(exact.parse(FULL + " a | b | later |"), (None, None))

    def test_what_is_no_row(self):
        for line in (None, "text", "| Date |", "| 2026-12-20 | 1 |", FULL.replace("2026-12-20 | 1", "2026-13-40 | 1"), FULL.replace("| 20 |", "| x |")):
            with self.subTest(line):
                self.assertEqual(R.parse(line), (None, None))

    def test_bad_cells_are_unknown(self):
        r, _ = R.parse(FULL.replace("$200", "$50").replace("FAST", "two words").replace("| on |", "| maybe |").replace("2026-12-25 10:00", "soon").replace("enough", "later"))
        self.assertEqual([r[k] for k in ("plan", "MODE", "slack", "RESET", "END_AT")], [None] * 5)

    def test_the_models_of_a_day(self):
        day = {"model": {"x-BIG-1": {"usd": 2, "in": 1_000_000, "cr": 500_000}, "big-2": {"usd": 1}, "other": {"usd": None, "out": 2_000_000}}}
        self.assertEqual((R.split(day), R.split(None)), (({"big": 3.0, "rest": 0.0}, {"big": 1.5, "rest": 2.0}), ({}, {})))
        self.assertEqual(list(R.split_days({"2026-12-20": day, "2026-12-19": day, "2026-12-13": day, "2026-12-12": day}, "2026-12-20")), ["2026-12-19", "2026-12-13"])
        self.assertEqual(RK.usd_since({"2026-12-18": {"usd": 9.0}, "2026-12-19": {"usd": 1.4}, "2026-12-20": {"usd": 1.4}, "2026-12-21": {}}, "2026-12-19"), 3)


class File(unittest.TestCase):
    def add(self, text, r, late=(), **more):
        return R.add_to_file(text, R.build(r), r["DATE"], lambda s: R.parse(s)[0], late=late, **more)

    def test_a_new_day_is_added_and_an_old_head_grows(self):
        text = self.add("# t\n\n%s\n\n" % R.table_head(TITLES[1]), record("2026-12-19"))
        self.assertEqual(text, "# t\n\n%s\n%s\n" % (R.table_head(), FULL.replace("2026-12-20 | 1", "2026-12-19 | 1")))
        self.assertEqual([r["DATE"] for r in R.records(self.add(text, record("2026-12-18")) + text, lambda s: R.parse(s)[0])], ["2026-12-18", "2026-12-19"])

    def test_when_the_row_of_a_day_is_replaced(self):
        none = dict.fromkeys(R.forecast_fields)
        idle = {"usd": {}}
        for name, old, new, more, replaced in (
                ("the same", {}, {}, {}, False), ("other dollars", {}, {"d7": 21}, {}, False), ("decided", {}, {"d7": 21}, {"instead": True}, True),
                ("quota, not asked", {}, {"QUOTA": 46}, {}, False), ("quota, asked", {}, {"QUOTA": 46}, {"quota_update": True}, True),
                ("quota unknown", {}, {"QUOTA": None}, {"quota_update": True}, False), ("first forecast", none, {}, {}, True), ("no forecast either", none, none, {}, False),
                ("first run-out", {"END_AT": None, "FORECAST_TIME": None}, {}, {}, True), ("more commits", {}, {"commit": 5}, {}, True), ("fewer commits", {}, {"commit": 3}, {}, False),
                ("first commits", {"commit": None}, {}, {}, True), ("an idle day", idle, {}, {}, True), ("still idle", idle, idle, {}, False), ("late", {"ADD": None}, {}, {"late": ("ADD",)}, True),
                ("late, known", {}, {"ADD": 51}, {"late": ("ADD",)}, False)):
            with self.subTest(name):
                text = self.add(R.table_head() + "\n", record("2026-12-20", **old))
                new = record("2026-12-20", d30=7, **new)
                self.assertEqual(self.add(text, new, **more), R.table_head() + "\n" + R.build(new) + "\n" if replaced else text)

    def test_a_row_covers_the_days_since_the_last_one(self):
        asked = []

        def commits(hours):
            asked.append(hours)
            return (1, 2, 3) if hours > 24 else None
        days = {"2026-12-%02d" % d: ({"big": 1.0}, {"big": 2.0}) for d in range(10, 21)}
        for previous, hours, usd, commit in (([], 168, 7.0, 1), (["2026-12-16", "2026-12-18", "2026-12-20"], 48, 2.0, 1), (["2026-12-19"], 24, 1.0, 4)):
            r = record("2026-12-20", MODEL_DAYS=days)
            R.cover(r, [{"DATE": d} for d in previous], commits)
            self.assertEqual((asked.pop(), r["usd"], r["tok"], r["commit"]), (hours, {"big": usd}, {"big": 2 * usd}, commit))
        r = record("2026-12-20", MODEL_DAYS=None)
        R.cover(r, [], lambda hours: (7, 8, 9))
        self.assertEqual((r["usd"]["big"], r["commit"], r["ADD"], r["DELETE"]), (1.5, 7, 8, 9))


class Order(unittest.TestCase):
    PEOPLE = {"b": [record("2026-12-12", d7=10), record("2026-12-13", d7=11), record("2026-12-14", commit=1, ADD=None), record("2026-12-20", d7=50, QUOTA=None, x=1)],
              "a": [record("2026-12-19", d7=50)], "c": [record("2026-12-18", d7=70, commit=None)], "gone": [record("2026-12-13")]}

    def test_rank(self):
        got = R.rank(self.PEOPLE, "2026-12-20", ("x",))
        self.assertEqual([(r["PERSON"], r["d7"], r["PREVIOUS_D7"], r["LAST_DATE"], r["commit"], r["ADD"], r["DELETE"], r["QUOTA"], r["x"]) for r in got],
                         [("c", 70, None, "2026-12-18", None, 50, 6, 45, None), ("a", 50, None, "2026-12-19", 4, 50, 6, 45, None), ("b", 50, 11, "2026-12-20", 5, 50, 12, None, 1)])
        self.assertEqual(list(got[0]), ["PERSON", "d7", "PREVIOUS_D7", "LAST_DATE", "plan", "QUOTA", "FORECAST", "RESET", "MODE", "END_AT", "FORECAST_TIME", "WEEK_USD", "slack", "SLACK_LAST", "x",
                                        "commit", "ADD", "DELETE"])
        seen = []
        self.assertEqual(R.rank({"b": self.PEOPLE["b"]}, "2026-12-20", weekly=lambda rows: seen.append(len(rows)) or rows[0])[0]["QUOTA"], 45)
        self.assertEqual(seen, [2])

    def test_changes(self):
        key = R.change_key(record("2026-12-20", END_AT="2026-12-22 10:00"))
        self.assertEqual((key, R.change_key(record("x"))[4], R.change_key(record("x", END_AT=None))[4]), ((45, 200, "FAST", 80, "2026-12-22", "on"), "enough", None))
        texts = ("rank %s>%d", "mode %s>%s", "quota %s>%s", "box %s>%s")
        other = (46, 200, "SLOW", 80, None, "off")
        self.assertEqual(R.change([("a", key), ("b", key)], [("b", other), ("a", key)], "b", texts, "%d%%"),
                         (key, other, ["rank 2>1", "mode FAST>SLOW", "quota 45%>46%", "box on>off"], True))
        self.assertEqual(R.change([], [("b", key)], "b", texts, "%d")[2:], (["rank —>1", "mode —>FAST", "quota —>45", "box —>on"], True))
        self.assertEqual(R.change([("b", key)], [("b", (46, *key[1:]))], "b", texts, "%d")[2:], (["quota 45>46"], False))
        self.assertEqual(R.change([], [], "b", texts, "%d", size=8), ((None,) * 8, (None,) * 8, [], False))


class Plans(unittest.TestCase):
    PEOPLE = {"a": [record("2026-12-14", WEEK="w1", QUOTA=10, WEEK_USD=20), record("2026-12-15", WEEK="w1", QUOTA=20, WEEK_USD=60), record("2026-12-16", WEEK="w1", QUOTA=22, WEEK_USD=70),
                    record("2026-12-20", WEEK="w2", QUOTA=9, WEEK_USD=90)],
              "b": [record("2026-12-20", WEEK="w1", QUOTA=50, WEEK_USD=100, plan=100), record("2026-12-21", WEEK="w2", QUOTA=10, WEEK_USD=40, plan=100), record("2026-12-22", WEEK="w3", plan=None)]}

    def test_what_a_percent_buys(self):
        self.assertEqual(R.week_ratios(self.PEOPLE), [("a", "w1", 200, 70 / 22), ("b", "w1", 100, 2.0), ("b", "w2", 100, 4.0)])
        self.assertEqual(R.compare_plans({"b": self.PEOPLE["b"]}), {100: {"PERSON": 1, "WEEK": 2, "RATIO": 3.0, "CAPACITY": 300.0, "MONTHLY": 9000 / 7.0, "PLAN_HEAD": 90 / 7.0}})
        self.assertEqual(R.week_table(self.PEOPLE), {"w1": {200: 70 / 22, 100: 2.0}, "w2": {100: 4.0}})
        self.assertEqual(R.day_pattern(self.PEOPLE), {(200, 0): 4.0})                    # Monday; the 2 points of Tuesday are too few, b changed the week
        self.assertEqual(RK.average([]), None)

    def test_models_of_the_last_seven_days(self):
        rows = [record(d, usd={"big": 1.0}, tok={"big": 2.0, "mid": 1.0}) for d in ("2026-12-13", "2026-12-14", "2026-12-20")]
        self.assertEqual(R.model_sums({"a": rows, "b": rows[:1]}, "2026-12-20"), {"a": ({"big": 2.0}, {"big": 4.0, "mid": 2.0})})


if __name__ == "__main__":
    unittest.main()
