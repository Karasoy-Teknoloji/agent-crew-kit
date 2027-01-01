"""Tests for kit_core/transcripts.py (made-up transcripts). Run: python -I -m unittest discover -s tools/kit_core/tests"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from kit_core import transcripts, usage_price  # noqa: E402


def line(key, second=0, out=1, **more):
    return {"type": "assistant", "timestamp": "1970-01-01T00:00:%02dZ" % second, "message": {"id": key, "model": "m-a", "usage": {"output_tokens": out}}, **more}


class Folder(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = d.name

    def write(self, name, *lines):
        path = os.path.join(self.root, *name.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        Path(path).write_text("".join((x if isinstance(x, str) else json.dumps(x)) + "\n" for x in lines), encoding="utf-8")
        return path


class Parse(Folder):
    def parse(self, *lines, excluding=None):
        return transcripts.parse(self.write("t.jsonl", *lines), "level", excluding)

    def test_one_response_has_its_first_time_its_final_usage_and_its_first_effort(self):
        d = self.parse(line("a", 5, 1), line("b", 6, 7), line("a", 7, 30, effort="low"), line("a", 8, 20, effort="high"))
        self.assertEqual([(r["k"], r["ts"], r["out"], r["level"]) for r in d["reqs"]],
                         [(usage_price.key_summary("a"), 5.0, 30, "low"), (usage_price.key_summary("b"), 6.0, 7, "")])
        self.assertEqual((d["t0"], d["t1"]), (5.0, 8.0))

    def test_what_is_no_response_of_a_model_is_left_out(self):
        user, failed, synthetic, no_key = line("u", 1, type="user"), line("f", isApiErrorMessage=True), line("s"), line(None, 9)
        synthetic["message"]["model"] = "<none>"
        d = self.parse(user, failed, synthetic, no_key, "", "{", "[1]", "no json", json.dumps(line("x"))[:-9], line("y", message="text"), line("a", 2))
        self.assertEqual(([r["k"] for r in d["reqs"]], d["t0"], d["t1"]), ([usage_price.key_summary("a")], 0.0, 9.0))
        self.assertEqual(self.parse(), {"reqs": [], "t0": None, "t1": None})

    def test_a_line_without_a_time_has_the_latest_one_before_it(self):
        self.assertEqual([r["ts"] for r in self.parse(line("a", timestamp=3), line("b", 4), line("c", timestamp="soon"), line("d", 2))["reqs"]], [0.0, 4.0, 4.0, 2.0])

    def test_a_response_without_usage_counts_nothing(self):
        r = self.parse(line("a", message={"id": "a", "model": "m-a", "usage": None}))["reqs"][0]
        self.assertEqual([r[k] for k in ("in", "out", "cr", "cw5", "cw1h", "adv")], [0, 0, 0, 0, 0, []])

    def test_the_responses_of_another_file_are_skipped(self):
        got = self.parse(line("a"), line("b"), excluding={usage_price.key_summary("a")})
        self.assertEqual([r["k"] for r in got["reqs"]], [usage_price.key_summary("b")])


class Files(Folder):
    def test_every_transcript_with_its_kind_project_and_session(self):
        for name in ("p2/s1.jsonl", "p1/s2.jsonl", "p1/s2/subagents/agent-b.jsonl", "p1/s2/subagents/agent-a.jsonl", "p1/s2/subagents/agent-a.meta.json",
                     "p1/s2/subagents/other.jsonl", "p1/s2/subagents/workflows/w/agent-c.jsonl", "p1/s2/subagents/workflows/agent-d.jsonl",
                     "p1/s3/notes.txt", "p1/notes.txt", "top.jsonl"):
            self.write(name)
        got = [(kind, os.path.relpath(path, self.root).replace(os.sep, "/"), project, session)
               for kind, path, project, session in transcripts.list_files(self.root, ("talk", "helper"))]
        self.assertEqual(got, [("helper", "p1/s2/subagents/agent-a.jsonl", "p1", "s2"),
                               ("helper", "p1/s2/subagents/agent-b.jsonl", "p1", "s2"), ("helper", "p1/s2/subagents/workflows/w/agent-c.jsonl", "p1", "s2"),
                               ("talk", "p1/s2.jsonl", "p1", "s2"), ("talk", "p2/s1.jsonl", "p2", "s1")])
        self.assertEqual(transcripts.list_files(os.path.join(self.root, "none"), ("talk", "helper")), [])

    def test_the_signature_follows_the_file(self):
        path = self.write("t.jsonl", "ab")
        os.utime(path, ns=(5, 7_000_000_000))
        self.assertEqual(transcripts.stat_signature(path), [os.path.getsize(path), 7_000_000_000])
        self.assertIsNone(transcripts.stat_signature(path + ".none"))


if __name__ == "__main__":
    unittest.main()
