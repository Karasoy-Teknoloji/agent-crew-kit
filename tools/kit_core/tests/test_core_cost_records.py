"""Tests for kit_core/cost_records.py (made-up sums). Run: python -I -m unittest discover -s tools/kit_core/tests"""
import datetime
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from kit_core import cost_records as CR  # noqa: E402

UTC = datetime.timezone.utc


def names(effort=None):
    return types.SimpleNamespace(main="MAIN", type="TYPE", first="FIRST", day="DAY", hour="HOUR", unpriced="FREE", adv="ADV", unknown="?", effort=effort, sub="SUB",
                                 project="PROJ", session="SESS", agent_runs="AGENTS", runs="RUNS", days="DAYS")


def sums(main, type_="", day="2027-01-15", usd=2.0, adv=None, **more):
    G = {"model": {"m": [1, 10, 0, 0, 0, 0, usd]}, "ADV": adv or {}, "EFF": {"m|high": [1, 10, 0, 0, 0, 0, usd]}}
    return {"MAIN": main, "TYPE": type_, "proj": "p", "sid": "s1" if main else "s2", "FIRST": day, "DAY": {day: G}, "FREE": 0,
            "HOUR": {"10": [{"m": usd, "zero": 0.0}, 0.5]}, **more}


class Build(unittest.TestCase):
    def test_a_day_of_main_and_sub_agent(self):
        got = CR.build_days({"a": sums(True, adv={"b": [2, 1.5, 7, 0, 0, 0, 0]}), "b": sums(False, usd=3.0, FREE=9), "c": sums(False, "explorer"), "d": dict(sums(True), DAY={})}, 4, names())
        one, both = {"usd": 2.0, "n": 1, "in": 10}, {"usd": 5.0, "n": 2, "in": 20}
        self.assertEqual(got, {"2027-01-15": {
            "usd": 8.5, "n": 3, "in": 30, "v": 4, "DAY": "2027-01-15", "ADV": {"usd": 1.5, "n": 2}, "MAIN": dict(one, usd=3.5), "SUB": both,
            "model": {"m": {"usd": 7.0, "n": 3, "in": 30}, "b": {"usd": 1.5, "in": 7}},
            "TYPE": {"MAIN": dict(one, usd=3.5), "?": dict(one, usd=3.0, RUNS=1), "explorer": dict(one, RUNS=1)},
            "PROJ": {"p": {"usd": 8.5, "n": 3, "in": 30}}, "SESS": {"s1": 3.5, "s2": 5.0}, "AGENTS": 2, "FREE": 9}})

    def test_hours(self):
        self.assertEqual(CR.build_hours({"a": sums(True), "b": sums(False, usd=3.0)}, names()),
                         {10: {"usd": 5.0, "MAIN": 2.0, "SUB": 3.0, "ADV": 1.0, "model": {"m": 5.0}}})

    def test_the_split_by_effort(self):
        a, b = sums(True), sums(False, usd=3.0)
        for F in (a, b):
            F["HOUR"]["10"].append({"m|high": 1.0, "m|low": 0.0})
        self.assertEqual(CR.build_days({"a": a, "b": b}, 1, names("EFF"))["2027-01-15"]["EFF"],
                         {"MAIN": {"m|high": {"usd": 2.0, "n": 1, "in": 10}}, "SUB": {"m|high": {"usd": 3.0, "n": 1, "in": 10}}})
        self.assertEqual(CR.build_hours({"a": a, "b": b}, names("EFF"))[10]["EFF"], {"MAIN": {"m|high": 1.0}, "SUB": {"m|high": 1.0}})


class Merge(unittest.TestCase):
    def test_a_past_day_that_scans_lower_keeps_its_row(self):
        stored = {d: {"v": v, "usd": u} for d, v, u in (("1", 2, 9), ("2", 2, 9), ("3", 1, 9), ("4", 2, 9), ("5", 2, 9), ("6", 2, 9))}
        scanned = {d: {"v": 2, "usd": u} for d, u in (("2", 8.99), ("3", 1), ("4", 9), ("5", 1), ("7", 1))}
        out, changed, kept = CR.merge_days(stored, scanned, "5", 2)
        self.assertEqual({d: r["usd"] for d, r in out.items()}, {"1": 9, "2": 9, "3": 1, "4": 9, "5": 1, "6": 9, "7": 1})
        self.assertEqual((changed, kept), (3, 1))
        out, changed, kept = CR.merge_days(stored, scanned, "5", 2, True, {"2", "5"})
        self.assertEqual((out["2"]["usd"], out["3"]["usd"], out["5"]["usd"], changed, kept), (9, 1, 1, 3, 1))

    def test_hours_of_the_last_days(self):
        now = 10_000
        stored = {h: {"h": h, "usd": 5} for h in (now - 241, now - 240, now - 48, now - 47)}
        scanned = {h: {"usd": 1} for h in (now - 48, now - 47, now)}
        usd = lambda *a: {now - h: r["usd"] for h, r in CR.merge_hours(stored, scanned, now, 10, UTC, *a).items()}
        self.assertEqual(usd(), {240: 5, 48: 5, 47: 1, 0: 1})
        self.assertEqual(usd(True), {240: 5, 48: 1, 47: 1, 0: 1})
        self.assertEqual(usd(True, {CR.hour_label(now - 48, UTC)[:10]}), {240: 5, 48: 5, 47: 1, 0: 1})
        self.assertEqual(CR.merge_hours({}, scanned, now, 10, UTC)[now], {"usd": 1, "h": now})


class Files(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = d.name
        self.path = os.path.join(d.name, "state", "x.jsonl")

    def text(self, path=None):
        return Path(path or self.path).read_text(encoding="utf-8")

    def test_days_are_written_with_a_backup_or_only_when_changed(self):
        days = {"2": {"DAY": "2", "usd": 1}, "1": {"DAY": "1", "x": "ä"}}
        CR.save_days(self.path, days, self.path + ".old")
        self.assertEqual(self.text(), '{"DAY":"1","x":"ä"}\n{"DAY":"2","usd":1}\n')
        self.assertFalse(os.path.exists(self.path + ".old"))
        with open(self.path, "a", encoding="utf-8") as f:
            f.write("{broken\n\n[1]\n{}\n")
        self.assertEqual(CR.read_days(self.path, names()), days)
        CR.save_days(self.path, {}, self.path + ".old")
        self.assertIn("{broken", self.text(self.path + ".old"))
        if os.name == "posix":
            self.assertEqual([os.stat(p).st_mode & 0o777 for p in (os.path.dirname(self.path), self.path, self.path + ".old")], [0o700, 0o600, 0o600])
        CR.refresh_days(self.path, days)
        os.utime(self.path, (1, 1))
        CR.refresh_days(self.path, days)
        CR.refresh_days(self.path, {})
        self.assertEqual((os.stat(self.path).st_mtime, CR.read_days(self.path, names())), (1, days))

    def test_hours_lose_their_zero_values(self):
        CR.write_hours(self.path, {7: {"usd": 1.0, "MAIN": 0.0, "model": {}, "EFF": {}, "text": "x"}}, UTC, names("EFF"))
        self.assertEqual(self.text(), '{"usd":1.0,"model":{},"EFF":{},"h":7,"HOUR":"1970-01-01T07"}\n')
        os.utime(self.path, (1, 1))
        CR.write_hours(self.path, CR.read_hours(self.path), UTC, names("EFF"))
        self.assertEqual(os.stat(self.path).st_mtime, 1)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write('{broken\n{"h": "x"}\n[1]\n')
        self.assertEqual(list(CR.read_hours(self.path)), [7])
        CR.write_hours(self.path, {}, UTC, names())
        self.assertEqual(self.text(), "")

    def test_the_status_cache(self):
        now = datetime.datetime.now(UTC)
        h, day = int(now.timestamp() // 3600), lambda n: (now.date() - datetime.timedelta(days=n)).isoformat()
        CR.write_status(self.path, {day(0): {"usd": 1.23456}, day(31): {"usd": 2}, day(32): {"usd": 3}}, {h: {"usd": 4}, h - 31 * 24: {"usd": 5}, h - 1: {"usd": 0}}, UTC, names())
        d = json.loads(self.text())
        self.assertEqual(list(d), ["t", "DAYS", "e", "HOUR"])
        self.assertEqual((d["DAYS"], d["e"], d["HOUR"]), ({day(0): 1.2346, day(31): 2}, h - 31 * 24, {str(h): 4}))

    def test_days_with_a_session_that_is_gone(self):
        os.makedirs(os.path.join(self.root, "projects", "p", "folder"))
        Path(self.root, "projects", "p", "file.jsonl").write_text("")
        stored = {"1": {"SESS": {"file": 1, "folder": 1}}, "2": {"SESS": {"file": 1, "gone": 1}}, "3": {}}
        self.assertEqual(CR.missing_days(stored, os.path.join(self.root, "projects"), names()), {"2"})
        self.assertEqual(CR.missing_days(stored, os.path.join(self.root, "none"), names()), {"1", "2"})


if __name__ == "__main__":
    unittest.main()
