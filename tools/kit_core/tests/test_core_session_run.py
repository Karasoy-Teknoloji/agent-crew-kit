"""kit_core/session_run.py: the relay, the hand-over, and how a session is followed and ended. Nothing is started, stopped or sent: the tmux server,
the clock, the registry and every child process are fakes.
Run: python3 -I -m unittest discover -s tools/kit_core/tests -p 'test_core_session_run.py'"""
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")))
from kit_core import session_run as SR  # noqa: E402

NOW = 1_800_000_000
SID = "12345678-1234-1234-1234-123456789abc"
WORDS = ("SENT", "NOBODY")
A = SR.Answers("a-sent", "a-missing", "a-error", "a-unknown")


def done(code=0, out="", err=""):
    return types.SimpleNamespace(returncode=code, stdout=out, stderr=err)


class Relay(unittest.TestCase):
    def relay(self, result):
        calls, log = [], []

        def run(command, **k):
            calls.append((command, k))
            if isinstance(result, Exception):
                raise result
            return result
        answer = SR.relay("Alpha", "the text", "/bin/claude", 7, WORDS, "block", A, os.curdir, {"QUIET": "1"}, run, log.append)
        return answer, calls[0], log

    def test_the_answers(self):
        for result, expected in ((done(0, "I did.\n**SENT**"), A.sent), (done(0, "SENT? No: NOBODY"), A.missing), (done(1, "SENT"), A.sent), (done(1, "crash"), A.error), (done(0, "SENTRY"), A.unknown), (done(), A.unknown),
                                 (subprocess.TimeoutExpired("x", 7), A.unknown), (FileNotFoundError("x"), A.error)):
            with self.subTest(result=result):
                self.assertEqual(self.relay(result)[0], expected)

    def test_the_call(self):
        _, (command, k), log = self.relay(done(1, "SENT"))
        self.assertEqual(command, ["/bin/claude", "-p", "--model", "haiku", "--tools", "SendMessage,ListAgents", "--allowedTools", "SendMessage,ListAgents", "--strict-mcp-config",
                                   "--permission-mode", "bypassPermissions", "--no-session-persistence"])
        self.assertIn("exactly 'Alpha'", k["input"])
        self.assertTrue(k["input"].endswith("SENT (sent) or NOBODY (no such session or not sent).\n\n<block>\nthe text\n</block>"))
        self.assertEqual((k["timeout"], k["cwd"], k["env"]["QUIET"]), (7, os.curdir, "1"))
        self.assertEqual(log, ["relay to 'Alpha': SENT (exit 1) -> a-sent"])


class HandOff(unittest.TestCase):
    def hand(self, answers, left=9, reserve=None):
        sent, log, root = [], [], tempfile.mkdtemp(prefix="core-hand-")
        self.addCleanup(shutil.rmtree, root, True)
        found = [{"who": "S%d" % i, "file": os.path.join(root, str(i))} for i in range(5)]
        with open(found[0]["file"], "w") as f:
            f.write("12345")
        h, word = SR.hand_off(found, types.SimpleNamespace(name="who", path="file"), NOW, lambda: len(sent) < left, lambda o: sent.append(o["who"]) or answers[len(sent) - 1],
                              lambda o, offset: (o["who"], offset), A, log.append, reserve)
        return h, word, len(sent), log

    def test_the_next_candidate_only_when_nothing_was_sent(self):
        self.assertEqual(self.hand([A.sent])[:3], (("S0", 5), A.sent, 1))
        self.assertEqual(self.hand([A.missing, A.error, A.sent])[:3], (("S2", 0), A.sent, 3))
        self.assertEqual(self.hand([A.unknown, A.sent])[:3], (None, A.unknown, 1))
        self.assertEqual(self.hand([A.missing] * 5)[:3], (None, A.missing, 3))
        self.assertEqual(self.hand([A.missing] * 5, left=1)[:3], (None, "reset", 1))

    def test_a_reserved_session_gets_nothing(self):
        self.assertEqual(self.hand([A.sent], reserve=lambda o: False)[:3], (None, A.missing, 0))
        self.assertEqual(self.hand([A.sent], reserve=lambda o: True)[1], A.sent)


class Children(unittest.TestCase):
    def test_commands(self):
        calls = []

        def run(command, **k):
            calls.append((command, k))
            return done(3, "12\r\n34 x\n", "e")
        self.assertEqual(SR.tmux("/bin/tmux", "own", ("ls", "-a"), 4, run), (3, "12\r\n34 x\ne"))
        self.assertEqual((calls[0][0], calls[0][1]["timeout"]), (["/bin/tmux", "-L", "own", "ls", "-a"], 4))
        SR.taskkill(77, run)
        self.assertEqual(calls[1][0], ["taskkill", "/T", "/F", "/PID", "77"])
        self.assertEqual(SR.sid_processes(SID, run), [12, 34])
        self.assertEqual(calls[2][0][:4], ["powershell", "-NoProfile", "-NonInteractive", "-Command"])
        self.assertIn("CommandLine like '%%%s%%'" % SID, calls[2][0][4])
        for sid in (None, "", "%", "abc", SID + "'"):      # never a filter that matches other processes
            self.assertEqual(SR.sid_processes(sid, run), [])
        self.assertEqual(len(calls), 3)

    def test_no_answer(self):
        for error, name in ((subprocess.TimeoutExpired("x", 1), "TimeoutExpired"), (FileNotFoundError("x"), "FileNotFoundError")):
            run = mock.Mock(side_effect=error)
            self.assertEqual((SR.tmux("t", "s", (), 1, run), SR.sid_processes(SID, run)), ((-1, name), []))

    def test_session_command(self):
        base = ["claude", "do it", "--name", "n", "--session-id", SID, "--permission-mode", "bypassPermissions"]
        self.assertEqual(SR.session_command("claude", "do it", "n", SID), base)
        self.assertEqual(SR.session_command("claude", "do it", "n", SID, ["--x"], "opus", "-a b"), base + ["--x", "--model", "opus", "-a", "b"])


class Followed(unittest.TestCase):
    """The sessions on a fake machine: the registry, the process table and the clock."""
    def setUp(self):
        self.t, self.found, self.log, self.killed, self.opened, self.events = NOW, [], [], [], [], []
        self.by_sid = [71, 72]
        self.root = tempfile.mkdtemp(prefix="core-run-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.host = types.SimpleNamespace(
            now=lambda: self.t, log=self.log.append, entries=lambda: list(self.found), valid=lambda d: d["pid"] not in (13,), transcript=lambda cwd, sid: "%s:%s" % (cwd, sid),
            send=lambda *a: a, wait=lambda: 45, runs=lambda: os.path.join(self.root, "runs"), kill=self.killed.append, pids=lambda sid: self.by_sid if sid == SID else [], open_tab=self.opened.append, answers=A)
        p = mock.patch.object(SR.time, "sleep", self.sleep)
        p.start()
        self.addCleanup(p.stop)

    def sleep(self, secs):
        self.t += secs
        for at, f in list(self.events):
            if self.t >= at:
                self.events.remove((at, f))
                f()

    def make(self, kind, **more):
        h = type("Own", (kind,), {"host": self.host, **more})("run-1", SID, "/w", "own")
        return h

    def entry(self, pid=50, sid=SID, name="run-1", **more):
        return {"pid": pid, "sessionId": sid, "name": name, **more}

    def test_found_by_id_then_by_the_same_pid_and_name(self):
        h = self.make(SR.Session)
        self.assertEqual((h.record(), h.live(), h.idle(), h.path), (None, False, False, "/w:" + SID))
        self.found = [self.entry(13), self.entry(50, status="idle")]           # 13: the process is another one now
        self.assertEqual((h.record()["pid"], h.pid, h.live(), h.idle()), (50, 50, True, True))
        self.found = [self.entry(51, "new"), self.entry(50, "new", "other"), self.entry(50, "new", cwd="/v")]      # /clear: a new id in the same process
        self.assertEqual((h.record()["pid"], h.sid, h.cwd), (50, "new", "/v"))
        self.assertIn("has a new session id new (was %s)" % SID, self.log[0])
        self.found = [self.entry(51, "newer")]
        self.assertIsNone(h.record())
        self.assertEqual((h.message("x", 5), h.stop(), self.killed), (("run-1", "x", 5), None, []))       # a session of the owner is never ended

    # --- tmux
    def tmux(self, screen="", dies=None, start=0):
        calls, ended = [], []

        def answer(h, *a):
            calls.append(a)
            if a[0] == "has-session":
                return (1 if ended or (dies and self.t >= NOW + dies) else 0), ""
            if a[0] == "kill-session" and len(calls) > 1:
                ended.append(1)
            return {"capture-pane": (0, screen), "new-session": (start, " no server ")}.get(a[0], (0, ""))
        return self.make(SR.TmuxSession, tmux=answer), calls

    def test_tmux_start(self):
        h, calls = self.tmux()
        h.start(["claude", "it's"], {"A": "1 2"})
        self.assertEqual(calls, [("kill-session", "-t", "=run-1"), ("new-session", "-d", "-s", "run-1", "-x", "220", "-y", "50", "-c", "/w", "exec env A='1 2' claude 'it'\"'\"'s'")])
        with self.assertRaisesRegex(OSError, "^tmux new-session: no server$"):
            self.tmux(start=1)[0].start(["claude"], {})

    def test_tmux_registers(self):
        h, calls = self.tmux("> 1. Yes, I trust this folder")
        self.events = [(NOW + 3, lambda: self.found.append(self.entry()))]
        self.assertTrue(h.wait_record())
        self.assertEqual([c for c in calls if c[0] == "send-keys"], [("send-keys", "-t", "=run-1:", "Enter")])      # once

    def test_tmux_only_the_trust_dialog_is_answered(self):
        h, calls = self.tmux("> No\n  Yes, I trust this folder")
        self.assertFalse(h.wait_record(2))
        self.assertEqual({c[-1] for c in calls if c[0] == "send-keys"}, {"Down"})
        h, calls = self.tmux("WARNING: Bypass Permissions mode\n\n  last  ")
        self.assertFalse(h.wait_record())
        self.assertEqual([c for c in calls if c[0] == "send-keys"], [])
        self.assertEqual((h.reason, h.last_screen), ("not registered within 45 s (bypass-permissions warning on screen)", "WARNING: Bypass Permissions mode\n  last"))
        self.assertEqual(calls[-1], ("kill-session", "-t", "=run-1"))

    def test_tmux_ends_early(self):
        h, _ = self.tmux(dies=5)
        self.assertEqual((h.wait_record(), h.reason, self.t), (False, "the session ended before it registered", NOW + 5))

    def test_tmux_message_and_stop(self):
        h, calls = self.tmux()
        self.assertEqual(h.message("a\nb"), A.sent)
        self.assertEqual(calls, [("send-keys", "-t", "=run-1:", "-l", "a b"), ("send-keys", "-t", "=run-1:", "Enter")])
        del calls[:]
        h.stop()
        self.assertEqual([c for c in calls if c[0] != "has-session"], [("send-keys", "-t", "=run-1:", "Escape"), ("send-keys", "-t", "=run-1:", "-l", "/exit"), ("send-keys", "-t", "=run-1:", "Enter"), ("kill-session", "-t", "=run-1")])
        self.assertEqual(sum(c[0] == "has-session" for c in calls), 21)
        h, calls = self.tmux(dies=4)
        self.t = NOW
        h.stop()
        self.assertNotIn("kill-session", [c[0] for c in calls])            # it left by itself
        del calls[:]
        h.stop()
        self.assertEqual([c[0] for c in calls], ["has-session"])
        h.tmux = lambda *a: (1, "")
        self.assertEqual(h.message("x"), A.error)
        with self.assertRaises(NotImplementedError):
            SR.TmuxSession("x", SID, "/w", "own").screen()

    # --- the tab
    def test_tab_start(self):
        h = self.make(SR.TabSession)
        for wt, expected in (("wt", ["wt", "-w", "0", "new-tab", "--title", "run-1", "cmd", "/c"]), (None, ["cmd", "/c", "start", "run-1", "cmd", "/c"])):
            with mock.patch.object(SR.shutil, "which", lambda n: wt):
                h.start(["claude", "a b"], {"P": "50%"})
            self.assertEqual(self.opened.pop(), expected + [os.path.join(self.root, "runs", "run-1.cmd")])
        with open(os.path.join(self.root, "runs", "run-1.cmd"), encoding="utf-8") as f:
            self.assertEqual([s for s in f.read().splitlines() if s], ["@echo off", 'cd /d "/w"', 'set "P=50%%"', 'claude "a b"'])

    def test_tab_is_ended_by_its_registered_pid_once(self):
        for extra in (False, True):
            h = self.make(SR.TabSession, stop_unregistered=extra)
            self.found = []
            self.events = [(self.t + 5, lambda: self.found.append(self.entry()))]
            self.assertTrue(h.wait_record())
            h.stop()
            h.stop()
            self.assertEqual(self.killed, [50])
            del self.killed[:]

    def test_tab_that_is_not_registered(self):
        h = self.make(SR.TabSession)
        self.assertEqual((h.wait_record(), h.reason, self.killed), (False, "not registered within 45 s", [71, 72]))
        self.assertIn("stopping its claude: 71, 72", self.log[-1])
        del self.killed[:]
        h.stop()
        self.assertEqual(self.killed, [])
        h = self.make(SR.TabSession, stop_unregistered=True)
        h.stop()
        h.stop()
        self.assertEqual(self.killed, [71, 72])

    def test_alias(self):
        h = self.make(SR.Session, nick=SR.alias("name"))
        h.nick = "b"
        self.assertEqual((h.name, h.nick, getattr(self.make(SR.Session, x=SR.alias("none")), "x", "default")), ("b", "b", "default"))


if __name__ == "__main__":
    unittest.main()
