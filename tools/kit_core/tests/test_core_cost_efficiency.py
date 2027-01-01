"""Tests for kit_core/cost_efficiency.py (made-up people and numbers). Run: python -I -m unittest discover -s tools/kit_core/tests"""
import datetime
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
from kit_core import cost_efficiency as CE  # noqa: E402

DAY, WEEK = "2026-11-04", "2026-W45"
with open(CE.__file__, encoding="utf-8") as f:
    N = types.SimpleNamespace(**{k: k.upper() for k in re.findall(r"\bn\.(\w+)", f.read())})   # every name the module reads, as itself in capitals


def usage(session, usd, **more):
    return {"SESSION": session, "USD_TOTAL": usd, "tl": usd * 40, "QUOTA_SHARE_TL": usd / 2, "WEEK_PERCENT": usd / 10, "in": 10, **more}


class Summary(unittest.TestCase):
    def test_the_sums_of_a_week(self):
        report = {"FX_RATE": 40.123456, "PROJECTS": [{"PROJECT": "small", "JOBS": [usage("s1", 1.0), usage("s1", 2.0, tl=None)]}, {"PROJECT": "", "JOBS": [usage("s2", 9.0)]}],
                  "SESSIONS": [usage("s1", 50.0, out=101), usage("s3", 4.0, QUOTA_SHARE_TL=None)]}

        def bucket(usd, tl, plan, percent, in_, out=0):
            return {"tok": {"in": in_, "out": out, "cr": 0, "cw5": 0, "cw1h": 0}, "usd": usd, "tl_api": tl, "TL_SUBSCRIPTION": plan, "QUOTA_PERCENT": percent}
        got = CE.build_summary(report, "a", DAY, 7, N, 3)
        self.assertEqual(json.dumps(got), json.dumps({      # the order too: the biggest project first
            "VERSION": 7, "PERSON": "a", "WEEK": WEEK, "START": "2026-11-02", "END": "2026-11-08", "FX_RATE": 40.1235, "DONE": 3, "TOTAL": bucket(16.0, 560.0, 6.0, 1.6, 50, 100),
            "PROJECTS": {"UNKNOWN_PROJECT": bucket(9.0, 360.0, 4.5, 0.9, 10), "MAIN_SESSION": bucket(4.0, 160.0, None, 0.4, 10), "small": bucket(3.0, 40.0, 1.5, 0.3, 30, 100)}}))
        self.assertEqual(CE.summary_text({"b": "ş", "a": 1}), '{\n "a": 1,\n "b": "ş"\n}\n')

    def test_an_empty_report(self):
        got = CE.build_summary({}, "a", datetime.date(2027, 1, 3), 1, N)
        self.assertEqual((got["WEEK"], got["END"], got["FX_RATE"], got["DONE"], got["PROJECTS"]), ("2026-W53", "2027-01-03", None, None, {}))
        self.assertEqual((got["TOTAL"]["usd"], got["TOTAL"]["tl_api"]), (0.0, None))


class Done(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="core-done-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.path = os.path.join(self.root, "sub", "d.json")

    def test_distinct_items_of_the_person_in_the_week(self):
        def item(at, url="", who=("Al",), number=1):
            return {"assignees": list(who), "status_at": at, "url": url, "repo": "o/r", "number": number}
        items = [item("2026-11-02T00:30:00Z", "u1"), item("2026-11-04T10:00:00Z", "u1"), item("2026-11-04T10:00:00Z"), item("2026-11-04T10:00:00Z", number=2),
                 item("2026-11-01T22:00:00Z", "u2"), item("2026-11-08T22:30:00Z", "u3"), item("2026-11-04T10:00:00Z", "u4", ("bo",)), item(None, "u5"), item("x", "u6")]
        zone = datetime.timezone(datetime.timedelta(hours=3))
        self.assertEqual((CE.count_done(items, "AL", DAY, datetime.timezone.utc), CE.count_done(items, "al", DAY, zone), CE.count_done(items[4:6], "al", DAY, zone)), (4, 4, 1))

    def count(self, number, now):
        asked = []
        return CE.cached_count(self.path, "Al", DAY, lambda: asked.append(1) or number, now), len(asked)

    def test_the_count_is_kept_for_six_hours(self):
        self.assertEqual([self.count(None, 1000), self.count(5, 1000), self.count(6, 1000 + 6 * 3600 - 1), self.count(7, 1000 + 6 * 3600), self.count(8, 0)],
                         [(None, 1), (5, 1), (5, 0), (7, 1), (8, 1)])
        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"al|2026-W45": {"n": 8, "t": 0}})

    def test_an_old_or_broken_file(self):
        os.makedirs(os.path.dirname(self.path))
        for text in ("[]", "{", '{"al|2026-W45": 3, "bo|2026-W45": 1, "al|2026-W44": 1}'):
            with self.subTest(text):
                with open(self.path, "w", encoding="utf-8") as f:
                    f.write(text)
                self.assertEqual(self.count(2, 1000), (2, 1))
        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(sorted(json.load(f)), ["al|2026-W45", "bo|2026-W45"])      # other weeks go


class People(unittest.TestCase):
    def one(self, tl, done, week=WEEK, usd=250.0):
        return {"WEEK": week, "DONE": done, "TOTAL": {"usd": usd, "tl_api": tl}, "PROJECTS": {"a": {"usd": 6.0}, "b": {"usd": 3.0}, "c": {"usd": 1.0}, "d": {"usd": None}}}

    def test_order_and_change_key(self):
        people = {"z": self.one(900.0, 3), "b": self.one(300.0, 1, usd=None), "a": self.one(300.0, 1), "none": self.one(5.0, 0), "no tl": self.one(None, 2), "old": self.one(1.0, 1, "2026-W44"),
                  "gone": None}
        self.assertEqual(CE.rank(people, DAY, N), [("a", 300.0), ("b", 300.0), ("z", 300.0)])
        self.assertEqual(CE.change_key({k: people[k] for k in ("z", "b", "old", "gone")}, DAY, N), [("b", 1, 0), ("z", 3, 2)])
        self.assertEqual(CE.change_key({"z": people["z"]}, DAY, N, lambda o: o["DONE"] * 2, len), [("z", 3, 2, 6, 4)])
        self.assertEqual([CE.per_item(*x) for x in ((9.0, 2), (9.0, 0), (9.0, None), (None, 2))], [4.5, None, None, None])

    def test_project_split(self):
        o = self.one(1.0, 1)
        self.assertEqual((CE.project_split(o, N, "%s %d%%"), CE.project_split(o, N, "%s: %d", most=4)), ("a 60% · b 30% · c 10% · +1", "a: 60 · b: 30 · c: 10 · d: 0"))
        self.assertEqual([CE.project_split(x, N, "%s %d") for x in ({}, {"PROJECTS": {"a": {}}})], ["—", "—"])


if __name__ == "__main__":
    unittest.main()
