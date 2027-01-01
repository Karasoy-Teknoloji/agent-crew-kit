"""Tests for kit_core/cost_tail.py (made-up transcripts). Run: python -I -m unittest discover -s tools/kit_core/tests"""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from kit_core import cost_tail, usage_price  # noqa: E402

NAMES = {"models": "models", "write_multiplier": "w", "long_prompt_threshold": "t", "long_prompt_multiplier": "m"}
PRICE = usage_price.Price({"models": {"m-a": {"in": 1.0, "out": 1e6, "read": 0.1}}}, NAMES)   # one output token = 1 USD
FIELDS = ("now", "done", "free", "start")


def line(key, out=1, **more):
    return json.dumps({"type": "assistant", "message": {"id": key, "model": "m-a", "usage": {"output_tokens": out}}, **more}) + "\n"


def prompt(content="go", **more):
    return json.dumps({"type": "user", "message": {"content": content}, **more}) + "\n"


class Tail(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = d.name
        self.folder, self.file = os.path.join(d.name, "states"), os.path.join(d.name, "t.jsonl")

    def add(self, text, mode="a"):
        with open(self.file, mode, encoding="utf-8", newline="") as f:
            f.write(text)

    def cost(self, version=1, table=lambda: PRICE, **more):
        return cost_tail.cost(self.file, self.folder, "s", version, FIELDS, table, lambda ts, model, k: usage_price.new_request(ts, model, k, "level"), **more)

    def state(self):
        with open(cost_tail.state_path(self.folder, "s"), encoding="utf-8") as f:
            return json.load(f)

    def test_only_new_whole_lines_are_read_and_the_final_usage_counts(self):
        self.add(line("a", 1) + line("a", 5) + line("b", 2)[:-9])
        self.assertEqual(self.cost(), (5.0, 5.0))
        self.assertEqual((self.state()["off"], self.state()["usd"], self.state()["done"]), (len(line("a", 1) + line("a", 5)), 0.0, []))
        self.add(line("b", 2)[-9:] + line("a", 9) + line("c", 3) + line("", 50))
        with mock.patch.object(cost_tail, "_read_line", wraps=cost_tail._read_line) as read:
            self.assertEqual(self.cost(), (10.0, 10.0))      # "a" came back after it was closed: counted once
            self.assertEqual(self.cost(), (10.0, 10.0))
            self.assertEqual(read.call_count, 4)
        d = self.state()
        self.assertEqual(list(d), ["v", "off", "usd", "now", "done", "free"])
        self.assertEqual((d["usd"], d["done"], d["now"]["k"], d["now"]["level"]), (7.0, [usage_price.key_summary(k) for k in "ab"], usage_price.key_summary("c"), ""))
        self.assertEqual(os.listdir(self.folder), ["s.json"])
        if os.name == "posix":
            self.assertEqual(os.stat(cost_tail.state_path(self.folder, "s")).st_mode & 0o777, 0o600)

    def test_a_turn_starts_at_a_prompt_and_skips_the_sub_agents(self):
        self.add(line("a", 4) + prompt() + line("b", 2) + line("x", 50, isSidechain=True) + prompt([{"type": "tool_result"}]) + line("c", 1))
        self.assertEqual(self.cost(main=True), (7.0, 3.0))
        self.assertEqual(self.state()["start"], 4.0)

    def test_what_is_a_prompt(self):
        yes = [prompt(), prompt([{"type": "text"}]), prompt([{"type": "image"}, 3])]
        no = [prompt(" "), prompt([]), prompt(None), prompt([{"type": "text"}, {"type": "tool_result"}]), prompt(isMeta=True), prompt(isSidechain=True),
              prompt(isCompactSummary=True), line("a")]
        self.assertEqual([cost_tail.is_prompt(json.loads(x)) for x in yes + no], [True] * 3 + [False] * 8)

    def test_a_shorter_file_or_another_version_starts_over(self):
        self.add(line("a", 4) + line("b", 4))
        self.cost()
        self.add(line("c", 1), "w")
        self.assertEqual(self.cost(), (1.0, 1.0))
        with mock.patch.object(cost_tail, "_read_line", wraps=cost_tail._read_line) as read:
            self.cost(version=2)
            self.assertEqual((read.call_count, self.state()["v"]), (1, 2))

    def test_the_first_read_of_a_long_main_transcript_starts_near_its_end(self):
        self.add("".join(line("k%d" % i) for i in range(50)))
        with mock.patch.object(cost_tail, "FIRST_READ", 5 * len(line("k10"))):
            self.assertEqual(self.cost(main=True)[0], 4.0)
            os.remove(cost_tail.state_path(self.folder, "s"))
            self.assertEqual(self.cost()[0], 50.0)

    def test_only_the_last_keys_are_kept_and_unpriced_tokens_are_counted(self):
        self.add("".join(line("k%d" % i) for i in range(30)) + line("u", 7).replace("m-a", "other") + line("z"))
        self.assertEqual(self.cost(), (31.0, 31.0))
        self.assertEqual((len(self.state()["done"]), self.state()["free"]), (24, 7))

    def test_nothing_raises_for_a_file(self):
        self.assertIsNone(self.cost())
        self.add("{\n[1]\n\nnull\n" + line("a", message="x") + line("a", isApiErrorMessage=True) + line("a").replace("m-a", "<none>") + line("a").replace('"m-a"', "3"))
        self.assertEqual(self.cost(), (0.0, 0.0))

        def no_table():
            raise usage_price.PriceError("no table")
        self.assertIsNone(self.cost(table=no_table))

    def test_an_old_state_goes_when_a_new_one_is_made(self):
        os.makedirs(self.folder)
        for name, days in (("old", 7.01), ("young", 6.99)):
            path = os.path.join(self.folder, name)
            Path(path).write_text("")
            os.utime(path, (time.time() - days * 86400,) * 2)
        self.add(line("a"))
        self.cost()
        self.assertEqual(sorted(os.listdir(self.folder)), ["s.json", "young"])

    def test_the_name_of_a_state_file(self):
        self.assertEqual(os.path.basename(cost_tail.state_path("d", "a/b.c-_9")), "a_b_c-_9.json")
        self.assertEqual(len(os.path.basename(cost_tail.state_path("d", "x" * 200))), 125)

    def test_the_transcript_of_a_sub_agent(self):
        main = os.path.join(self.root, "s.jsonl")
        direct, flow = os.path.join(self.root, "s", "subagents", "agent-1.jsonl"), os.path.join(self.root, "s", "subagents", "workflows", "w", "agent-2.jsonl")
        os.makedirs(os.path.dirname(flow))
        for p in (direct, flow):
            Path(p).write_text("")
        self.assertEqual([cost_tail.agent_file(main, a) for a in ("1", "2", "3", "", "../1", None)], [direct, flow, None, None, None, None])
        self.assertEqual([cost_tail.agent_file(p, "1") for p in (None, "s", main[:-1])], [None] * 3)


if __name__ == "__main__":
    unittest.main()
