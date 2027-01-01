"""Tests for kit_core/usage_price.py (made-up models and prices). Run: python -I -m unittest discover -s tools/kit_core/tests"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from kit_core import usage_price as up  # noqa: E402

NAMES = {"models": "rows", "write_multiplier": "writes", "long_prompt_threshold": "over", "long_prompt_multiplier": "times", "local_file": "from"}
TEXTS = ("no table: %s (%s)", "bad override: %s (%s)")
TABLE = {"rows": {"m-a": {"in": 3.0, "out": 7.0, "read": 0.5}, "m-a-long": {"in": 1.0, "out": 2.0, "read": 0.25, "over": 1000, "times": 4}},
         "writes": {"5m": 1.5, "1h": 3.0}, "note": "x"}


def response(model="m-a", adv=(), **tokens):
    return {"model": model, "in": 0, "out": 0, "cr": 0, "cw5": 0, "cw1h": 0, "adv": list(adv), **tokens}


class Table(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.package, self.override, self.other = (os.path.join(d.name, n) for n in ("package.json", "override.json", "other.json"))
        self.write(self.package, TABLE)
        p = mock.patch.dict(os.environ)
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop("KIT_TEST_PRICES", None)

    def write(self, path, d):
        Path(path).write_text(d if isinstance(d, str) else json.dumps(d), encoding="utf-8")

    def load(self):
        return up.load_price(self.package, self.override, "KIT_TEST_PRICES", NAMES, TEXTS)

    def test_without_an_override_the_package_is_the_table(self):
        self.assertEqual(self.load(), TABLE)

    def test_an_override_replaces_single_models_and_multipliers(self):
        self.write(self.override, {"rows": {"m-a": {"in": 9}}, "writes": {"1h": 5}, "note": "y"})
        self.assertEqual(self.load(), {"rows": {"m-a": {"in": 9}, "m-a-long": TABLE["rows"]["m-a-long"]}, "writes": {"5m": 1.5, "1h": 5},
                                       "note": "x", "from": self.override})
        self.write(self.override, {})
        self.assertEqual(self.load(), {**TABLE, "from": self.override})

    def test_the_variable_names_another_override(self):
        self.write(self.override, {"rows": {"m-b": {}}})
        self.write(self.other, {"rows": {"m-c": {}}})
        os.environ["KIT_TEST_PRICES"] = self.other
        d = self.load()
        self.assertEqual((sorted(d["rows"]), d["from"]), (["m-a", "m-a-long", "m-c"], self.other))
        os.environ["KIT_TEST_PRICES"] = self.other + ".none"
        self.assertEqual(self.load(), TABLE)

    def test_a_file_that_cannot_be_read_is_named_with_the_text_of_the_side(self):
        for text in ("{", "[1]", ""):
            self.write(self.override, text)
            with self.assertRaises(up.PriceError) as e:
                self.load()
            self.assertTrue(str(e.exception).startswith("bad override: %s (" % self.override), e.exception)
        os.remove(self.package)
        with self.assertRaises(up.PriceError) as e:
            self.load()
        self.assertTrue(str(e.exception).startswith("no table: %s (" % self.package), e.exception)

    def test_the_summary_follows_the_content_and_not_the_order(self):
        self.assertEqual(up.price_summary({"a": 1, "b": 2}), up.price_summary({"b": 2, "a": 1}))
        self.assertNotEqual(up.price_summary({"a": 1}), up.price_summary({"a": 2}))


class Cost(unittest.TestCase):
    price = up.Price(TABLE, NAMES)

    def test_the_longest_prefix_wins_and_an_unknown_model_has_no_price(self):
        self.assertEqual([(self.price.find(m) or {}).get("in") for m in ("m-a-2", "m-a-long-2", "m-b", "m-a-2", "m-b")], [3.0, 1.0, None, 3.0, None])

    def test_every_kind_of_token_has_its_price(self):
        for kind, usd in (("in", 3.0), ("out", 7.0), ("cr", 0.5), ("cw5", 4.5), ("cw1h", 9.0)):
            self.assertEqual(up.request_cost(self.price, response(**{kind: 1_000_000})), (usd, [], 0), kind)

    def test_without_multipliers_the_usual_ones_count(self):
        price = up.Price({"rows": {"m": {"in": 1.0, "out": 1.0, "read": 1.0}}}, NAMES)
        self.assertEqual((price.w5, price.w1), (1.25, 2.0))
        self.assertIsNone(up.Price({}, NAMES).find("m"))

    def test_a_long_prompt_multiplies_the_whole_response(self):
        for tokens, times in (({"in": 1000}, 1), ({"in": 1001}, 4), ({"in": 250, "cr": 250, "cw5": 250, "cw1h": 251}, 4), ({"in": 1, "out": 5000}, 1)):
            usd = (tokens.get("in", 0) + 2 * tokens.get("out", 0) + 0.25 * tokens.get("cr", 0) + 1.5 * tokens.get("cw5", 0) + 3 * tokens.get("cw1h", 0)) / 1e6
            self.assertAlmostEqual(up.request_cost(self.price, response("m-a-long", **tokens))[0], usd * times, places=12, msg=tokens)

    def test_advisor_calls_are_priced_by_their_own_model(self):
        calls = [response("m-a", **{"in": 1_000_000, "cw5": 1_000_000, "cw1h": 1_000_000}), response("x", out=4, cr=1)]
        self.assertEqual(up.request_cost(self.price, response("y", calls, **{"in": 10, "cw1h": 1})), (None, [("m-a", 16.5)], 16))


class OneResponse(unittest.TestCase):
    def merged(self, *usages):
        r = up.new_request(5.0, "m-a", "ab", "effort")
        for u in usages:
            up.merge_usage(r, u)
        return up.finish_request(r)

    def test_the_time_of_a_line(self):
        self.assertEqual([up.ts_epoch(s) for s in ("1970-01-02T00:00:01Z", "1970-01-02T00:00:01.25Z", "1970-01-02T00:00:01.Z")], [86401, 86401.25, 86401])
        self.assertEqual([up.ts_epoch(s) for s in ("1969-12-31T23:59:59Z", "2024-02-29T12:30:00Z", "2100-03-01T00:00:00Z")], [-1, 1709209800, 4107542400])
        for bad in ("", "yesterday", "1970-01-0xT00:00:01Z"):
            with self.assertRaises(ValueError):
                up.ts_epoch(bad)

    def test_the_key_is_the_first_id_there_is(self):
        line = {"requestId": "r", "uuid": "u"}
        self.assertEqual([up.request_key(o, m) for o, m in ((line, {"id": "i"}), (line, {}), ({"uuid": "u"}, {"id": ""}), ({}, {}), (line, {"id": 7}))],
                         ["i", "r", "u", None, None])
        self.assertEqual(len(up.key_summary("i\ud800")), 12)
        self.assertNotEqual(up.key_summary("i"), up.key_summary("j"))

    def test_only_a_plain_word_is_an_effort(self):
        self.assertEqual([up.read_effort({"effort": e}) for e in ("high", "x-1_b", "High", "a b", "a\n", "a" * 17, "", None, 3)], ["high", "x-1_b"] + [""] * 7)
        self.assertEqual(up.read_effort({}), "")

    def test_the_effort_has_the_name_of_the_side(self):
        self.assertEqual(up.new_request(1.0, "m", "k", "level")["level"], "")

    def test_growing_lines_count_once(self):
        r = self.merged({"input_tokens": 4, "output_tokens": 1}, {"input_tokens": 4, "output_tokens": 9, "cache_read_input_tokens": 6}, {"output_tokens": 2})
        self.assertEqual(r, {"ts": 5.0, "model": "m-a", "effort": "", "k": "ab", "in": 4, "out": 9, "cr": 6, "cw5": 0, "cw1h": 0, "adv": []})

    def test_cache_writes_without_a_length_count_as_5_minutes(self):
        r = self.merged({"cache_creation_input_tokens": 10, "cache_creation": {"ephemeral_1h_input_tokens": 3, "ephemeral_5m_input_tokens": 2}})
        self.assertEqual((r["cw5"], r["cw1h"]), (7, 3))
        r = self.merged({"cache_creation_input_tokens": 1, "cache_creation": {"ephemeral_1h_input_tokens": 3}})
        self.assertEqual((r["cw5"], r["cw1h"]), (0, 3))

    def test_the_last_line_with_the_advisor_calls_wins(self):
        def call(**kw):
            return {"type": "advisor_message", "model": "m-b", **kw}
        r = self.merged({"iterations": [call(input_tokens=1)]}, {"iterations": [call(input_tokens=5, cache_creation_input_tokens=4), {"type": "message"}, 3]}, {})
        self.assertEqual(r["adv"], [{"model": "m-b", "in": 5, "out": 0, "cr": 0, "cw5": 4, "cw1h": 0}])

    def test_odd_figures_are_0(self):
        r = self.merged({"input_tokens": "x", "output_tokens": None, "cache_read_input_tokens": [], "cache_creation": 3, "iterations": None})
        self.assertEqual([r[k] for k in ("in", "out", "cr", "cw5", "cw1h")], [0] * 5)


if __name__ == "__main__":
    unittest.main()
