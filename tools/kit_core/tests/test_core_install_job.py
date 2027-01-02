"""kit_core/install_job.py with made-up files and programs: no scheduler is called. Run: python -I -m unittest discover -s tools/kit_core/tests"""
import os
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.realpath(os.path.join(HERE, "..", "..")))
from kit_core import install_job as J  # noqa: E402


class Steps(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp(prefix="install-job-"))
        self.addCleanup(shutil.rmtree, self.d, True)
        self.did, self.refused = [], ()

    def host(self, real=True, preview=False):
        """A host that notes what it is asked for: lines as text, calls as tuples."""
        self.did.clear()

        def write(path, text, tag):
            changed = not path.exists() or path.read_text(encoding="utf-8") != text
            self.did.append(("write", path.name, text, tag))
            if changed and not tag:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            return changed

        def delete(path, tag):
            self.did.append(("delete", path.name, tag))
            if path.exists() and not tag:
                path.unlink()

        def call(args, *quiet):
            self.did.append((*args, *quiet))
            return args[0] not in self.refused
        return J.Host(self.d, real, preview, "[try] " if preview else "", self.did.append, write, delete, call, call)


class Units(Steps):
    def test_a_timer_needs_linux_with_systemctl(self):
        for platform, found, expected in (("linux", "/bin/systemctl", True), ("linux2", "/bin/systemctl", True), ("linux", None, False), ("darwin", "/bin/systemctl", False)):
            with mock.patch.object(J.sys, "platform", platform), mock.patch.object(J.shutil, "which", lambda name: found if name == "systemctl" else 1 / 0):
                self.assertIs(J.has_systemd(), expected)

    def test_the_command_of_a_unit(self):
        text = "[Service]\n# ExecStart=x\nExecStart=/old a\nNice=1\nExecStart=\n"
        self.assertEqual(J.unit_with_command(text, r"/new \1 %h"), "[Service]\n# ExecStart=x\nExecStart=/new \\1 %h\nNice=1\nExecStart=/new \\1 %h\n")

    def test_units_are_written_and_a_change_is_told(self):
        a, b = self.d / "a", self.d / "b"
        self.assertIs(J.write_units(self.host(), {a: "1", b: "2"}), True)
        self.assertEqual(self.did, [("write", "a", "1", ""), ("write", "b", "2", "")])
        self.assertIs(J.write_units(self.host(), {a: "1", b: "2"}), False)
        self.assertIs(J.write_units(self.host(), {a: "1", b: "3"}), True)
        self.assertIs(J.write_units(self.host(preview=True), {a: "x", b: "3"}), True)
        self.assertEqual((a.read_text(), self.did[0]), ("1", ("write", "a", "x", "[try] ")))
        own = []
        self.assertIs(J.write_units(self.host(), {a: "x"}, lambda *args: own.append(args)), False)
        self.assertEqual((own, self.did), ([(a, "x", "")], []))

    def test_units_are_started_only_for_the_real_home(self):
        reload, enable = ("daemon-reload",), ("enable", "--now", "x.timer")
        line = "Away: systemctl --user daemon-reload && systemctl --user enable --now x.timer && more"
        for real, preview, expected in ((True, False, [reload, enable]), (False, False, [line]), (True, True, []), (False, True, [])):
            self.assertIs(J.start_units(self.host(real, preview), "x.timer", "Away: ", more=" && more"), True)
            self.assertEqual(self.did, expected)
        self.assertIs(J.start_units(self.host(False), "x", ""), True)
        self.assertEqual(self.did, ["systemctl --user daemon-reload && systemctl --user enable --now x"])
        for refused in ("daemon-reload", "enable"):
            self.refused = (refused,)
            self.assertFalse(J.start_units(self.host(), "x.timer", ""))
            self.assertEqual(self.did, [reload, enable])
            self.assertEqual((J.start_units(self.host(), "x", "", [["restart", "x"]]), self.did), (True, [("restart", "x")]))

    def remove(self, *args, there=(), linked=(), **kw):
        """remove_units() for a.service and a.timer; `linked` are links, with a target when they are also in `there`."""
        host = self.host(*args)._replace(delete=lambda path, tag: self.did.append(("delete", path.name, tag)))
        files = [self.d / "a.service", self.d / "a.timer"]
        for f in files:
            f.unlink(missing_ok=True)
            if f.name in there:
                f.write_text("x")
        with mock.patch.object(Path, "is_symlink", lambda p: p.name in linked), mock.patch.object(Path, "unlink", lambda p: self.did.append(("unlink", p.name))):
            return J.remove_units(host, files, [["disable", "a"], ["stop", "a"]], **kw), list(self.did)

    def test_units_are_stopped_deleted_and_loaded_again(self):
        stop, gone, reload = [("disable", "a"), ("stop", "a")], [("delete", "a.service", ""), ("delete", "a.timer", "")], [("daemon-reload",)]
        shown = [(*g[:2], "[try] ") for g in gone]
        unlinked = [("unlink", "a.service"), ("unlink", "a.timer")]
        for there in (("a.service",), ("a.timer",)):
            self.assertEqual(self.remove(there=there), (True, stop + gone + reload))
        self.assertEqual(self.remove(), (False, gone))
        self.assertEqual(self.remove(reload="always"), (False, gone + reload))
        self.assertEqual(self.remove(there=("a.timer",), reload="always")[1][-1:], reload)
        self.assertNotIn(reload[0], self.remove(there=("a.timer",), reload="")[1])
        for home in ((False,), (True, True), (False, True)):
            for mode in ("found", "always"):
                did = self.remove(*home, there=("a.service",), reload=mode)
                self.assertEqual((did[0], [x[0] for x in did[1]]), (True, ["delete", "delete"]))
        both = ("a.service", "a.timer")
        self.assertEqual(self.remove(linked=both), (False, gone))
        self.assertEqual(self.remove(linked=both, links="seen"), (True, stop + gone + reload))
        self.assertEqual(self.remove(linked=both, links="own"), (True, stop + unlinked + reload))
        self.assertEqual(self.remove(linked=both[:1], links="own"), (True, stop + unlinked[:1] + gone[1:] + reload))
        self.assertEqual(self.remove(True, True, linked=both, links="own"), (True, shown))
        self.assertEqual(self.remove(links="own"), (False, gone))


class Agents(Steps):
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(J.os, "getuid", lambda: 7, create=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.file = self.d / "Library" / "LaunchAgents" / "org.example.plist"

    def test_an_agent_is_written_and_loaded_only_for_the_real_home(self):
        loaded = []
        install = lambda host, text: J.install_agent(host, "org.example", text, "Away: ", lambda changed: loaded.append(changed) or "answer")  # noqa: E731
        self.assertIs(install(self.host(preview=True), "1"), True)
        self.assertEqual((self.did, self.file.exists()), ([("write", self.file.name, "1", "[try] ")], False))
        self.assertIs(install(self.host(False), "1"), True)
        self.assertEqual(self.did[1:], [f"Away: launchctl bootstrap gui/7 {self.file.as_posix()}"])
        self.assertEqual((self.file.read_text(), loaded), ("1", []))
        for text in ("1", "2"):
            self.assertEqual(install(self.host(), text), "answer")
            self.assertEqual(self.did, [("write", self.file.name, text, "")])
        self.assertEqual(loaded, [False, True])

    def test_an_agent_is_dropped_before_it_is_loaded(self):
        for refused, expected in (((), True), (("bootout",), True), (("bootstrap",), False)):
            self.refused = refused
            self.assertIs(J.reload_agent(self.host(), "org.example"), expected)
            self.assertEqual(self.did, [("bootout", "gui/7/org.example", True), ("bootstrap", "gui/7", str(self.file))])

    def test_an_agent_is_unloaded_and_deleted(self):
        gone = ("delete", self.file.name, "")
        self.assertIs(J.remove_agent(self.host(), "org.example"), False)
        self.assertEqual(self.did, [gone])
        self.file.parent.mkdir(parents=True)
        for real, preview, expected in ((True, True, [("delete", self.file.name, "[try] ")]), (False, False, [gone]), (True, False, [("bootout", "gui/7/org.example", True), gone])):
            self.file.write_text("x")
            self.assertIs(J.remove_agent(self.host(real, preview), "org.example"), True)
            self.assertEqual(self.did, expected)


class Tasks(Steps):
    def set(self, host, answer=True, **kw):
        return J.set_task(host, lambda: self.did.append("act") or answer, "away", "preview", "done", **kw), list(self.did)

    def test_a_task_is_set_only_for_the_real_home(self):
        self.assertEqual(self.set(self.host(False), current=lambda: 1 / 0), (True, ["away"]))
        self.assertEqual(self.set(self.host(False, True)), (True, ["[try] away"]))
        self.assertEqual(self.set(self.host(True, True), current=lambda: 1 / 0), (True, ["[try] preview"]))
        self.assertEqual(self.set(self.host()), (True, ["act", "done"]))

    def test_nothing_is_done_when_the_task_is_as_it_should_be(self):
        self.assertEqual(self.set(self.host(), current=lambda: True), (True, []))
        self.assertEqual(self.set(self.host(), current=lambda: False), (True, ["act", "done"]))

    def test_a_failure_is_told_as_done_only_when_asked_for(self):
        changed = lambda: self.did.append("changed")  # noqa: E731
        self.assertEqual(self.set(self.host(), changed=changed), (True, ["act", "done", "changed"]))
        self.assertEqual(self.set(self.host(), False, changed=changed), (False, ["act"]))
        self.assertEqual(self.set(self.host(), False, always=True, changed=changed), (False, ["act", "done", "changed"]))
        self.assertEqual(self.set(self.host(), False, always=True), (False, ["act", "done"]))

    def test_the_text_that_registers_a_task(self):
        names = J.TaskNames("HELPER", "a note", "Register-Quiet", "Name", "About", "TASK", "EXE", "FIRST", "SCRIPT")
        self.assertEqual(J.task_text(names, J.every("-Minutes 5"), "-Hours 2", "It's a job"), """
$ErrorActionPreference = 'Stop'
. ([scriptblock]::Create((Get-Content -Raw -LiteralPath $env:HELPER)))   # a note
$t = New-ScheduledTaskTrigger -Once -At (Get-Date).Date -RepetitionInterval (New-TimeSpan -Minutes 5) -RepetitionDuration (New-TimeSpan -Days 3650)
$s = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 2)
Register-Quiet -Name $env:TASK -Exe $env:EXE -Argument ($env:FIRST + ' "' + $env:SCRIPT + '"') -Trigger $t -Settings $s -About 'It''s a job'
""")
        lines = J.task_text(names, "-Daily -At '17:30'", "-Minutes 9", "x", " --save", "MORE", "8   # low", "Parallel", "   # why").split("\n")
        self.assertEqual((lines[3], lines[5]), ("$t = New-ScheduledTaskTrigger -Daily -At '17:30'", "$s.Priority = 8   # low"))
        self.assertTrue(lines[4].endswith(" -MultipleInstances Parallel -ExecutionTimeLimit (New-TimeSpan -Minutes 9)   # why"))
        self.assertIn("""-Argument ($env:FIRST + ' "' + $env:SCRIPT + '" --save' + $env:MORE) -Trigger""", lines[6])
        self.assertIn(" -At (Noon) ", J.every("-Hours 2", "(Noon)"))


if __name__ == "__main__":
    unittest.main()
