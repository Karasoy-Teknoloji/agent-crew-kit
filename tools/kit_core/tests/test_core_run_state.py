"""kit_core/run_state.py: state files, lock files, processes and the journal. Made-up files in a scratch folder; no signal leaves the test.
Run: python3 -I -m unittest discover -s tools/kit_core/tests -p 'test_core_run_state.py'"""
import json
import os
import shutil
import signal
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")))
from kit_core import run_state as RS  # noqa: E402

NOW = 1_800_000_000


class Scratch(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="core-state-")
        self.addCleanup(shutil.rmtree, self.root, True)

    def path(self, *names):
        return os.path.join(self.root, *names)

    def write(self, name, text):
        with open(self.path(name), "w", encoding="utf-8") as f:
            f.write(text)
        return self.path(name)

    def read(self, name):
        with open(self.path(name), encoding="utf-8") as f:
            return f.read()


class Texts(unittest.TestCase):
    def test_numbers_and_times(self):
        self.assertEqual([RS.number(v) for v in ("7", 1.5, None, "x", [], 10 ** 400)], [7.0, 1.5, None, None, None, None])
        self.assertEqual((RS.iso_epoch("2027-01-15T08:00:00Z"), RS.iso_epoch("x"), RS.iso_epoch(None)), (NOW, None, None))
        self.assertEqual([RS.duration_text(s) for s in (-5, 59, 3660, 86399, 90000)], ["0h00m", "0h00m", "1h01m", "23h59m", "1d01h"])
        self.assertEqual(RS.local_time(NOW), time.strftime("%Y-%m-%d %H:%M", time.localtime(NOW)))
        self.assertEqual(RS.local_time(NOW, True), time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(NOW)))

    def test_cells_and_references(self):
        self.assertEqual(RS.cell("a|b \n c"), "a/b c")
        self.assertEqual([RS.short_ref(u) for u in ("https://github.com/acme/shop/issues/12", "https://github.com/acme/shop/pull/3#x", "http://x", None)],
                         ["#".join(("shop", n)) for n in ("12", "3")] + [None, None])


class Files(Scratch):
    def test_json_is_written_whole_and_read_back(self):
        p = self.path("new", "a.json")
        RS.write_json(p, {"a": "é"})
        self.assertEqual((RS.read_json(p), self.read(os.path.join("new", "a.json"))), (({"a": "é"}, False), '{\n "a": "é"\n}'))
        self.assertEqual(os.listdir(self.path("new")), ["a.json"])
        for text in ("", "{", "[1]"):
            self.assertEqual(RS.read_json(self.write("b.json", text)), ({}, False))
        self.assertEqual(RS.read_json(self.write("b.json", "\ufeff{\"b\": 1}")), ({"b": 1}, False))
        self.assertEqual(RS.read_json(self.path("none.json")), ({}, False))

    def test_a_locked_file_is_tried_again_and_named_as_locked(self):
        for attempts, waits in ((1, 0), (4, 3)):
            with mock.patch("builtins.open", side_effect=PermissionError("locked")), mock.patch.object(RS.time, "sleep") as sleep:
                self.assertEqual(RS.read_json("x", attempts, 0.5), ({}, True))
            self.assertEqual([c.args for c in sleep.call_args_list], [(0.5,)] * waits)

    def test_a_replace_that_meets_a_reader_is_tried_again(self):
        p, real, calls = self.path("a.json"), os.replace, []

        def busy(a, b):
            calls.append(b)
            if len(calls) < 3:
                raise PermissionError("locked")
            real(a, b)
        with mock.patch.object(RS.os, "replace", busy), mock.patch.object(RS.time, "sleep"):
            RS.write_json(p, {"a": 1}, 3, 0.1)
        self.assertEqual(RS.read_json(p)[0], {"a": 1})
        with mock.patch.object(RS.os, "replace", side_effect=PermissionError("locked")), mock.patch.object(RS.time, "sleep"), self.assertRaises(PermissionError):
            RS.write_json(p, {"a": 2}, 2, 0.1)
        self.assertEqual((RS.read_json(p)[0], os.listdir(self.root)), ({"a": 1}, ["a.json"]))      # the old content, no temp file

    def test_the_log_is_one_line_per_call_and_stays_small(self):
        p = self.path("d", "x.log")
        RS.log_line(p, "one\ntwo\x00", NOW)
        self.assertEqual(self.read(os.path.join("d", "x.log")), RS.local_time(NOW, True) + " one two \n")
        self.write("big.log", "".join("line %05d %s\n" % (i, "x" * 60) for i in range(4000)))
        RS.log_line(self.path("big.log"), "z" * 900, NOW)
        lines = self.read("big.log").splitlines()
        self.assertEqual((len(lines), lines[0][:10], len(lines[-1])), (301, "line 03700", 20 + 600))
        RS.log_line(self.root, "a folder is no log", NOW)       # no exception


class Locks(Scratch):
    def test_a_lock_is_taken_once(self):
        p, asked = self.path("d", "a.lock"), []
        self.assertEqual(RS.take_lock(p, lambda: asked.append(1), {"pid": 5, "t": 7}), p)
        self.assertEqual((RS.read_json(p)[0], asked), ({"pid": 5, "t": 7}, []))
        self.assertIsNone(RS.take_lock(p, lambda: True, {"pid": 6}))
        self.assertEqual(RS.read_json(p)[0]["pid"], 5)
        self.assertEqual(RS.take_lock(p, lambda: False), p)       # left over: taken, here without a record
        self.assertEqual(os.path.getsize(p), 0)

    def test_a_left_over_lock_that_cannot_be_removed_is_not_taken(self):
        p = self.write("a.lock", "{}")
        with mock.patch.object(RS.os, "remove", side_effect=PermissionError("x")):
            self.assertIsNone(RS.take_lock(p, lambda: False))

    def test_age(self):
        p = self.write("a.lock", "")
        os.utime(p, (NOW, NOW))
        self.assertEqual([RS.younger_than(p, 3600, NOW + s) for s in (3599, 3600)], [True, False])
        self.assertTrue(RS.younger_than(self.path("none"), 3600, NOW))

    def test_a_record_is_live_by_pid_and_age(self):
        live = [5].__contains__
        self.assertEqual([RS.record_live(k, NOW, 100, live) for k in ({"pid": 5, "t": NOW - 99}, {"pid": "5", "t": NOW}, {"pid": 5, "t": NOW - 100}, {"pid": 6, "t": NOW}, {"pid": 5}, {})],
                         [True, True, False, False, False, False])

    def test_only_the_own_record_is_changed_or_removed(self):
        read = lambda p: RS.read_json(p)[0]  # noqa: E731
        for pid, mine in ((os.getpid(), True), (os.getpid() + 1, False)):
            p = self.write("a.lock", json.dumps({"pid": pid, "t": 1}))
            RS.update_own(p, {"session": "Alpha"}, read, RS.write_json)
            self.assertEqual(read(p).get("session"), "Alpha" if mine else None)
            RS.release_own(p, read)
            self.assertEqual(os.path.exists(p), not mine)
        RS.release_own(self.path("none"), read)


class Processes(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "os.kill is not asked there")
    def test_alive(self):
        def kill(pid, sig):
            self.assertEqual(sig, 0)
            if pid != 5:
                raise {6: PermissionError, 7: ProcessLookupError}[pid]("x")
        with mock.patch.object(RS.os, "kill", kill):
            self.assertEqual([RS.pid_live(p) for p in (5, 6, 7, 0, -1)], [True, True, False, False, False])

    def test_the_start_time_is_the_22nd_field_after_any_program_name(self):
        stat = "5 (a) b) S " + " ".join(str(n) for n in range(4, 30))
        with mock.patch("builtins.open", mock.mock_open(read_data=stat)):
            self.assertEqual(RS.process_begin(5), "22")
        for broken in ({"side_effect": OSError("x")}, {"new": mock.mock_open(read_data="5 (a) S 1")}):
            with mock.patch("builtins.open", **broken):
                self.assertIsNone(RS.process_begin(5))

    def test_a_pid_number_that_was_used_again_is_another_process(self):
        begin = {5: "100", 6: None}.get
        cases = (({"pid": 5, "procStart": "100"}, True), ({"pid": 5, "procStart": 100}, True), ({"pid": 5, "procStart": "99"}, False), ({"pid": 5}, True), ({"pid": 5, "procStart": ""}, True),
                 ({"pid": 6, "procStart": "99"}, True), ({"pid": 7}, False), ({"pid": None}, False), ({}, False))
        for d, expected in cases:
            with self.subTest(d):
                self.assertIs(RS.same_process(d, [5, 6].__contains__, begin), expected)

    def test_signals(self):
        set_, log = [], []
        with mock.patch.object(RS.signal, "signal", lambda s, f: (set_.append((s, f)), "old")[1]):
            RS.on_signals("handler")
            there = [getattr(signal, n) for n in ("SIGTERM", "SIGINT", "SIGHUP") if hasattr(signal, n)]
            self.assertEqual(set_, [(s, "handler") for s in there])
            del set_[:]
            RS.without_signals(lambda: set_.append("step") or 1 / 0, log.append)
        self.assertEqual(set_, [(s, signal.SIG_IGN) for s in there] + ["step"] + [(s, "old") for s in there])
        self.assertEqual(log, ["cleanup failed: ZeroDivisionError: division by zero"])


class Journal(Scratch):
    def test_items_after_an_offset(self):
        p = RS.day_journal(self.path("j"), NOW)
        self.assertEqual(os.path.basename(p), time.strftime("%Y-%m-%d", time.localtime(NOW)) + ".md")
        RS.append(p, "# x\n- [10:00] DONE item-a | first\n")
        offset = os.path.getsize(p)
        RS.append(p, b"- [10:01] WIP item-b\r\n")
        RS.append(p, "- [10:02] NOTE a | b\n- [10:03] done item-c\n")
        with open(p, "rb") as f:
            self.assertIn(b"item-b\r\n", f.read())
        self.assertEqual(RS.journal_items(p), [("DONE", "item-a", "first"), ("WIP", "item-b", ""), ("NOTE", "", "a | b")])
        self.assertEqual([k for k, _, _ in RS.journal_items(p, offset)], ["WIP", "NOTE"])
        self.assertEqual(RS.journal_items(self.path("none")), [])


if __name__ == "__main__":
    unittest.main()
