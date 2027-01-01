"""Tests for kit_core/cost_scan.py (made-up transcripts). Run: python -I -m unittest discover -s tools/kit_core/tests"""
import contextlib
import datetime
import io
import json
import logging
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from kit_core import cost_scan, transcripts, usage_price  # noqa: E402

PRICE = usage_price.Price({"models": {"m-": {"in": 1e6, "out": 0.0, "read": 0.0}}}, {"models": "models", "write_multiplier": "w", "long_prompt_threshold": "t", "long_prompt_multiplier": "m"})
NOW = 1_800_000_000


def names(effort=None):
    return types.SimpleNamespace(signature="SIG", main="MAIN", type="TYPE", first="FIRST", day="DAY", hour="HOUR", minute="MINUTE", unpriced="FREE", adv="ADV",
                                 key="KEY", files="FILES", unknown="?", effort=effort, no_effort="none")


def response(ts, usd, model="m-a", k="k", adv=(), **more):
    return {"ts": ts, "model": model, "k": k, "in": usd, "out": 2, "cr": 3, "cw5": 0, "cw1h": 0, "adv": list(adv), **more}


def call(model, usd):
    return {"model": model, "in": usd, "out": 1, "cr": 0, "cw5": 0, "cw1h": 0}


def line(key, second=0, usd=1):
    return json.dumps({"type": "assistant", "timestamp": "2027-01-15T08:00:%02dZ" % second, "message": {"id": key, "model": "m-a", "usage": {"input_tokens": usd}}}) + "\n"


class Sums(unittest.TestCase):
    def sums(self, responses, main=True, meta=None, effort=None):
        with mock.patch.object(cost_scan.time, "time", return_value=NOW):
            return cost_scan.file_sums(PRICE, main, "p", "s", [1], meta or {}, responses, names(effort), cost_scan.day_of(datetime.timezone.utc))

    def test_by_day_hour_and_minute(self):
        old = NOW - 9 * 86400
        F = self.sums([response(NOW, 2), response(NOW + 1, 3), response(old, 4)])
        self.assertEqual(F, {"SIG": [1], "MAIN": True, "proj": "p", "sid": "s", "TYPE": "", "FIRST": "2027-01-06", "FREE": 0,
                             "DAY": {"2027-01-15": {"model": {"m-a": [2, 5, 4, 6, 0, 0, 5.0]}, "ADV": {}}, "2027-01-06": {"model": {"m-a": [1, 4, 2, 3, 0, 0, 4.0]}, "ADV": {}}},
                             "HOUR": {str(NOW // 3600): [{"m-a": 5.0}, 0.0], str(old // 3600): [{"m-a": 4.0}, 0.0]}, "MINUTE": {str(NOW // 60): 5.0}})

    def test_advisor_calls_count_under_their_own_model_and_unpriced_tokens_apart(self):
        F = self.sums([response(NOW, 2, adv=[call("m-b", 7), call("x", 4)]), response(NOW, 5, model="x")])
        day = F["DAY"]["2027-01-15"]
        self.assertEqual((day["model"], day["ADV"]), ({"m-a": [1, 2, 2, 3, 0, 0, 2.0], "x": [1, 5, 2, 3, 0, 0, 0.0]}, {"m-b": [1, 7.0, 7, 1, 0, 0, 0]}))
        self.assertEqual((F["HOUR"], F["MINUTE"], F["FREE"]), ({str(NOW // 3600): [{"m-a": 2.0, "m-b": 7.0}, 7.0]}, {str(NOW // 60): 9.0}, 15))

    def test_the_split_by_effort(self):
        F = self.sums([response(NOW, 2, EFF="high", adv=[call("m-b", 7)]), response(NOW, 3, EFF="")], effort="EFF")
        self.assertEqual(F["DAY"]["2027-01-15"]["EFF"], {"m-a|high": [1, 2, 2, 3, 0, 0, 2.0], "m-b|none": [0, 7, 1, 0, 0, 0, 7.0], "m-a|none": [1, 3, 2, 3, 0, 0, 3.0]})
        self.assertEqual(F["HOUR"][str(NOW // 3600)][2], {"m-a|high": 2.0, "m-b|none": 7.0, "m-a|none": 3.0})

    def test_the_type_of_a_sub_agent(self):
        self.assertEqual([self.sums([], False, m)["TYPE"] for m in ({"agentType": "explorer"}, {})], ["explorer", "?"])


class Ownership(unittest.TestCase):
    def owner(self, **files):
        got = cost_scan.ownership({k: {"MAIN": v[0], "fork": v[1], "t0": v[2], "t1": v[3], "ids": ["x"]} for k, v in files.items()}, "MAIN")
        return [k for k, v in got.items() if not v]

    def test_the_rank(self):
        self.assertEqual(self.owner(a=(False, False, 1, 1), b=(True, False, 9, 9)), ["b"])
        self.assertEqual(self.owner(a=(False, True, 1, 1), b=(False, False, 9, 9)), ["b"])
        self.assertEqual(self.owner(a=(True, False, None, 1), b=(True, False, 9, 9)), ["b"])
        self.assertEqual(self.owner(a=(True, False, 1, 9), b=(True, False, 1, 8)), ["b"])
        self.assertEqual(self.owner(b=(True, False, 1, 1), a=(True, False, 1, 1)), ["a"])


class Scan(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root, self.cache = os.path.join(d.name, "projects"), os.path.join(d.name, "state", "cache.json")
        self.errors = []
        p = mock.patch.object(cost_scan.time, "time", return_value=NOW)
        p.start()
        self.addCleanup(p.stop)

    def write(self, name, text):
        path = os.path.join(self.root, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        Path(path).write_text(text, encoding="utf-8")

    def scan(self, key="k1", **more):
        files = transcripts.list_files(self.root, ("M", "A"))
        return cost_scan.scan(files, self.root, "M", lambda p, x: transcripts.parse(p, "level", x), PRICE, self.cache, key, names(), cost_scan.day_of(datetime.timezone.utc),
                              self.errors.append, **more)

    def usd(self, files):
        return {os.path.basename(k): sum(a[6] for d in F["DAY"].values() for a in d["model"].values()) for k, F in files.items()}

    def test_only_changed_files_are_read_again(self):
        self.write("p/one.jsonl", line("a", 0, 1))
        self.write("p/one/subagents/agent-x.jsonl", line("b", 1, 2))
        files, summed = self.scan()
        self.assertEqual((self.usd(files), summed), ({"one.jsonl": 1.0, "agent-x.jsonl": 2.0}, 2))
        self.assertEqual(self.scan(), (json.loads(json.dumps(files)), 0))
        with open(self.cache, encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"KEY": "k1", "FILES": files})
        self.write("p/one/subagents/agent-x.meta.json", '{"agentType": "explorer", "description": "text"}')
        files, summed = self.scan()
        self.assertEqual((summed, files[os.path.join("p", "one", "subagents", "agent-x.jsonl")]["TYPE"]), (1, "explorer"))
        self.assertEqual([self.scan(key="k2")[1], self.scan(key="k2")[1], self.scan(key="k2", use_cache=False)[1]], [2, 0, 2])

    def test_a_copied_response_counts_once_and_its_owner_can_change(self):
        self.write("p/b.jsonl", line("a", 5, 1) + line("c", 6, 4))
        self.assertEqual(self.usd(self.scan()[0]), {"b.jsonl": 5.0})
        self.write("p/z.jsonl", line("a", 5, 1).replace("05Z", "01Z"))           # the original, found later: the cached file gives the response away
        files, summed = self.scan()
        self.assertEqual((self.usd(files), summed), ({"b.jsonl": 4.0, "z.jsonl": 1.0}, 2))
        self.assertEqual(self.scan()[1], 0)

    def test_a_deleted_file_leaves_the_cache_and_old_minutes_leave_it_unread(self):
        self.write("p/a.jsonl", line("a"))
        self.write("p/b.jsonl", line("b"))
        self.scan()
        os.remove(os.path.join(self.root, "p", "b.jsonl"))
        files, summed = self.scan()
        self.assertEqual((len(files), summed, len(files[os.path.join("p", "a.jsonl")]["MINUTE"])), (1, 0, 1))
        with mock.patch.object(cost_scan.time, "time", return_value=NOW + 8 * 86400 + 60):
            self.assertEqual((self.scan()[1], self.scan()[0][os.path.join("p", "a.jsonl")]["MINUTE"]), (0, {}))
        with open(self.cache, encoding="utf-8") as f:
            self.assertEqual([F["MINUTE"] for F in json.load(f)["FILES"].values()], [{}])

    def test_an_unwritable_cache_is_reported(self):
        self.write("p/a.jsonl", line("a"))
        Path(os.path.dirname(self.cache)).write_text("")
        self.assertEqual((self.scan()[1], len(self.errors)), (1, 1))
        self.assertIsInstance(self.errors[0], OSError)


class Small(unittest.TestCase):
    def test_the_zone_and_its_days(self):
        unknown = []
        self.assertEqual([cost_scan.time_zone(n, unknown.append) for n in ("local", "No/Zone")], [None, None])
        self.assertEqual(unknown, ["No/Zone"])
        with mock.patch.dict(sys.modules, {"zoneinfo": None}):
            self.assertEqual([cost_scan.time_zone(n, unknown.append).utcoffset(None).seconds for n in ("utc", "Europe/Istanbul")], [0, 3 * 3600])
        day = cost_scan.day_of(datetime.timezone(datetime.timedelta(hours=3)))
        self.assertEqual([day(t) for t in (75_599, 75_600, 75_601)], ["1970-01-01", "1970-01-02", "1970-01-02"])

    def test_a_warning_goes_to_the_console_and_the_run_log(self):
        logger, seen = logging.getLogger("core-warn"), []
        handler = logging.Handler()
        handler.emit = lambda r: seen.append(r.getMessage())
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            cost_scan.warn("one\n", "core-warn")
        with mock.patch.object(sys, "stderr", None):
            cost_scan.warn("two\n", "core-warn")
        self.assertEqual((err.getvalue(), seen), ("one\n", ["one", "two"]))


if __name__ == "__main__":
    unittest.main()
