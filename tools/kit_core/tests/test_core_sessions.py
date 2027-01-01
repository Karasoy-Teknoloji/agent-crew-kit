"""kit_core/sessions.py: the registry, the transcripts, who takes a message and the resume after a limit. Made-up sessions in a scratch folder.
Run: python3 -I -m unittest discover -s tools/kit_core/tests -p 'test_core_sessions.py'"""
import json
import os
import shutil
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")))
from kit_core import sessions as SE  # noqa: E402

NOW = 1_800_000_000
H = 3600
# names that are no side's: a field that is not taken from here would show
N = types.SimpleNamespace(name="n1", started="n2", status="n3", entry="n4", path="n5", model="n6", halt="n7", reset="n8", worker="n9")
SCORES = {"opus": 9, "haiku": 2}


def answer(text="x", model="claude-opus-5-5", error=None, at="2027-01-15T08:00:00Z", uuid="u1", **more):
    return json.dumps({"type": "assistant", "message": {"model": model, "content": [{"type": "text", "text": text}]}, "error": error, "timestamp": at, "uuid": uuid, **more}) + "\n"


def session(name="Alpha", **k):
    return {"pid": 5, "sid": "s", "cwd": "/w", "kind": None, N.name: name, N.started: NOW - H, N.status: "idle", N.entry: "cli", N.path: name, N.model: "claude-opus-5-5", **k}


class Transcripts(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="core-sessions-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.path = os.path.join(self.root, "t.jsonl")

    def write(self, text):
        with open(self.path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)

    def test_path(self):
        self.assertEqual(SE.transcript_path("cfg", "/w/my.app", "id1"), os.path.join("cfg", "projects", "-w-my-app", "id1.jsonl"))
        self.assertEqual(SE.transcript_path("cfg", None, "id1"), os.path.join("cfg", "projects", "", "id1.jsonl"))

    def test_the_last_real_model_counts(self):
        self.write(answer(model="claude-haiku-5") + answer() + '{"type":"user","message":{"model":"x"}}\n' + answer(model="<synthetic>") + "[]\n{broken")
        self.assertEqual(SE.last_model(self.path), "claude-opus-5-5")
        self.write(answer() + "x" * SE.MODEL_TAIL + "\n")
        self.assertIsNone(SE.last_model(self.path))                 # only the tail is read
        self.assertIsNone(SE.last_model(self.path + "x"))

    def test_a_halt_is_the_last_answer_and_a_5_hour_limit(self):
        stop = answer("You've hit your session limit", error="rate_limit")
        self.write(answer() + stop + '{"type":"user"}\n')
        self.assertEqual(SE.limit_halt(self.path, "words"), {"t": NOW, "uuid": "u1", "words": "You've hit your session limit"})
        for text in (stop + answer(), answer("session limit"), answer("weekly limit: usage limit", error="rate_limit"), answer("slow down", error="rate_limit"),
                     answer("session limit", error="rate_limit", at=None), ""):
            with self.subTest(text[:60]):
                self.write(text)
                self.assertIsNone(SE.limit_halt(self.path, "words"))
        self.write(answer("session limit " + "y" * 300, error="rate_limit", uuid=None))
        halt = SE.limit_halt(self.path, "words")
        self.assertEqual((halt["uuid"], len(halt["words"])), ("2027-01-15T08:00:00Z", 160))
        self.assertIsNone(SE.limit_halt(self.path + "x", "words"))

    def test_new_lines_are_whole_lines(self):
        self.write("a\n\nb\nhalf")
        self.assertEqual((SE.new_lines(self.path, 0), SE.new_lines(self.path, 2), SE.new_lines(self.path + "x", 7)), ((["a", "b"], 5), (["b"], 5), ([], 7)))

    def test_score(self):
        self.assertEqual([SE.model_score(m, SCORES) for m in ("claude-opus-5-5", "claude-haiku-4-5-20250929", "other-9", None)], [(9, (5, 5)), (2, (4, 5)), (-1, ()), (-1, ())])

    def test_registry(self):
        folder = os.path.join(self.root, "sessions")
        self.assertEqual(SE.entries(folder, None), [])
        os.makedirs(folder)
        for name in ("2.json", "1.json", "3.txt"):
            open(os.path.join(folder, name), "w").close()
        data = {"1.json": {"pid": "11", "sessionId": "a", "cwd": "/w", "startedAt": 5000, "name": "Alpha", "status": "busy", "kind": "k", "entrypoint": "cli"}, "2.json": {"pid": 12, "sessionId": "b"}}
        found = SE.entries(folder, lambda p: data[os.path.basename(p)])
        self.assertEqual(sorted(n for n, _ in found), ["1.json", "2.json"])
        out = SE.live_sessions(found, N, lambda d: True, lambda cwd, sid: "%s/%s" % (cwd, sid), lambda p: "M " + p)
        self.assertEqual(out, [{"pid": 11, "sid": "a", "cwd": "/w", "kind": "k", N.name: "Alpha", N.started: 5.0, N.status: "busy", N.entry: "cli", N.path: "/w/a", N.model: "M /w/a"},
                               {"pid": 12, "sid": "b", "cwd": "", "kind": None, N.name: "", N.started: 0.0, N.status: "", N.entry: None, N.path: "None/b", N.model: "M None/b"}])
        self.assertEqual([o[N.model] for o in SE.live_sessions(found, N, lambda d: d["pid"] == 12, lambda *a: "p", None)], [None])
        self.assertEqual(SE.live_sessions([("1", {"pid": 1}), ("2", {"sessionId": "x"})], N, lambda d: True, None, None), [])


class Candidates(unittest.TestCase):
    def reason(self, o, target=None, excluding=("be*",)):
        return SE.drop_reason(o, N, excluding, "nightly", "NAMES / names.txt", target)

    def test_who_is_left_out(self):
        for o, expected in ((session(), None), (session(**{N.entry: "sdk-cli"}), "not a terminal session (sdk-cli)"), (session(""), "no name (cannot be addressed)"),
                            (session("Nightly-Alpha"), "nightly's own session"), (session(**{N.worker: "b.md"}), "a worker session (b.md)"), (session("Beta"), "excluded by NAMES / names.txt")):
            with self.subTest(expected):
                self.assertEqual(self.reason(o), expected)
        self.assertEqual([self.reason(session(n), "Beta") for n in ("Beta", "Alpha")], [None, "not the test target"])

    def test_patterns(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.txt")
            with open(p, "w", encoding="utf-8") as f:
                f.write("# no\n  Gamma \n\n")
            self.assertEqual((SE.excluded_names(" a, ,b*", p), SE.excluded_names(None, p + "x")), (["a", "b*", "Gamma"], []))

    def test_order_and_table(self):
        found = [session("Old", **{N.started: NOW - 9 * H, N.model: "claude-opus-5-4"}), session("Young", **{N.started: NOW - H}), session("First", **{N.started: NOW - 2 * H}), session("Small", **{N.model: "claude-haiku-9"}),
                 session("Twin"), session("Twin"), session("None", **{N.model: None}), session("Beta", **{N.status: ""})]
        best, dropped = SE.sort_candidates(found, N, self.reason, lambda m: SE.model_score(m, SCORES))
        self.assertEqual([o[N.name] for o in best], ["First", "Young", "Old", "Small", "None"])
        self.assertEqual([(o[N.name], why) for o, why in dropped], [("Beta", "excluded by NAMES / names.txt")] + [("Twin", "name shared by 2 live sessions")] * 2)
        lines = SE.table_lines(best[:1] + best[-1:], dropped[:1], N, NOW)
        self.assertEqual(lines, ["  ->  %-24s %-20s %-5s age %-7s" % ("First", "claude-opus-5-5", "idle", "2h00m"), "      %-24s %-20s %-5s age %-7s" % ("None", "model unknown", "idle", "1h00m"),
                                 "     %-24s %-20s %-5s excluded: excluded by NAMES / names.txt" % ("Beta", "claude-opus-5-5", "?")])


class Resume(unittest.TestCase):
    FIELDS, WORDS = ("f1", "f2", "f3", "f4"), ("due", "later", "look")

    def status(self, used, resets, handled=None):
        d = SE.resume_status({"five_hour_used": used, "five_hour_resets_at": resets}, handled, NOW, self.FIELDS, self.WORDS)
        self.assertEqual(list(d), ["f1", "f2", "f3", "f4", "r5"])
        return d["f1"], d["f2"], d["f3"], d["r5"]

    def test_when_it_is_due(self):
        self.assertEqual(self.status(100, NOW - 600), (True, NOW - 600, "due", NOW - 600))
        self.assertEqual(self.status(100, NOW - 599), (False, None, "later", NOW - 599))
        self.assertEqual(self.status(100, NOW - 600, NOW - 600), (None, None, "look", NOW - 600))      # handled already
        self.assertEqual(self.status(99, NOW - 600)[0], None)
        self.assertEqual([self.status(100, NOW - s)[0] for s in (5 * H - 1, 5 * H)], [True, None])
        self.assertEqual(self.status(None, None), (None, None, "look", None))

    def test_when_a_stop_resets(self):
        self.assertEqual([SE.halt_reset(NOW, r) for r in (None, NOW + H, NOW + 5 * H, NOW + 7 * H, NOW)], [NOW + 5 * H, NOW + H, NOW + 5 * H, NOW + 2 * H, NOW + 5 * H])

    def stopped(self, found, warned=(), held=None, every=False, now=NOW, r5=None):
        halts = {"Alpha": {"t": NOW - 6 * H, "uuid": "a"}, "Beta": {"t": NOW - 7 * H, "uuid": "b"}, "New": {"t": NOW - H, "uuid": "c"}, "Gone": None, "Ancient": {"t": NOW - 12 * H - 1, "uuid": "d"}}
        return SE.limit_stopped(found, N, r5, now, warned, lambda o: o[N.name] == "Out", lambda p: halts.get(p, {"t": NOW - 6 * H, "uuid": p}), held, every)

    def test_who_is_still_stopped(self):
        found = [session("Alpha", **{N.started: 2}), session("Beta", **{N.started: 1}), session("New"), session("Gone"), session("Ancient"), session("Out"), session("Busy", **{N.status: "busy"})]
        out = self.stopped(found)
        self.assertEqual([(o[N.name], o[N.reset], o[N.halt]["uuid"]) for o in out], [("Beta", NOW - 2 * H, "b"), ("Alpha", NOW - H, "a")])
        self.assertEqual([o[N.name] for o in self.stopped(found, warned=["b"])], ["Alpha"])
        self.assertEqual([o[N.name] for o in self.stopped(found, held=lambda o, d: d["uuid"] == "a")], ["Beta"])
        self.assertEqual({o[N.name] for o in self.stopped(found, every=True)}, {"Alpha", "Beta", "New"})
        self.assertEqual([len(self.stopped([session("Alpha")], now=NOW - H + s)) for s in (599, 600)], [0, 1])
        self.assertEqual(len(self.stopped([session("S%d" % i) for i in range(9)])), 5)

    def test_a_stop_is_recorded_before_the_message_goes_out(self):
        steps, warned = [], ["w%d" % i for i in range(50)]
        found = [session(n, **{N.halt: {"t": NOW, "uuid": n}}) for n in ("Alpha", "Beta")]
        out = SE.wake(found, N, warned, lambda: steps.append(("save", warned[-1], len(warned))), lambda o: steps.append(("send", o[N.name])) or "sent", lambda m: steps.append(m[:22]))
        self.assertEqual(steps, [("save", "Alpha", 50), ("send", "Alpha"), "resume alarm: 'Alpha' ", ("save", "Beta", 50), ("send", "Beta"), "resume alarm: 'Beta' ("])
        self.assertEqual(out, [("Alpha", "sent"), ("Beta", "sent")])


if __name__ == "__main__":
    unittest.main()
