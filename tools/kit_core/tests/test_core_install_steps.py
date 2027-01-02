"""kit_core/install_steps.py with made-up files and programs: no scheduler is called. Run: python -I -m unittest discover -s tools/kit_core/tests"""
import datetime
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.realpath(os.path.join(HERE, "..", "..")))
from kit_core import install_steps as S  # noqa: E402

WORDS = {"same": "SAME", "backup": "BACKUP", "write": "WRITE", "delete": "DELETE", "error": "ERR", "scheduler": "TASKS", "exit": "code"}


class Folder(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp(prefix="install-steps-"))
        self.addCleanup(shutil.rmtree, self.d, True)
        self.lines = []


class Files(Folder):
    def write(self, path, text, tag="", **kw):
        self.lines = []
        return S.write_file(path, text, tag, self.lines.append, WORDS, lambda p: S.backup_path(p, ".old"), **kw)

    def test_a_backup_never_takes_the_name_of_an_older_one(self):
        f = self.d / "a.txt"
        self.assertEqual(S.backup_path(f, ".old"), self.d / "a.txt.old")
        (self.d / "a.txt.old").write_bytes(b"")
        clock = types.SimpleNamespace(datetime=types.SimpleNamespace(now=lambda: datetime.datetime(2027, 1, 15, 8, 5, 9)))
        with mock.patch.object(S, "datetime", clock):
            self.assertEqual(S.backup_path(f, ".old"), self.d / "a.txt.old-080509")

    def test_a_new_file_gets_its_folder_and_exact_bytes(self):
        f = self.d / "x" / "y" / "a.cmd"
        self.assertTrue(self.write(f, "çay\r\nb\n"))
        self.assertEqual((f.read_bytes(), self.lines), ("çay\r\nb\n".encode("utf-8"), ["WRITE: " + f.as_posix()]))

    def test_the_same_content_is_left_alone(self):
        f = self.d / "a.txt"
        f.write_bytes(b"a\n")
        os.utime(f, (1, 1))
        self.assertFalse(self.write(f, "a\n"))
        self.assertEqual((f.stat().st_mtime, self.lines, os.listdir(self.d)), (1, ["SAME: " + f.as_posix()], ["a.txt"]))

    def test_other_content_is_kept_as_a_backup(self):
        f = self.d / "a.txt"
        f.write_bytes(b"mine")
        self.assertTrue(self.write(f, "new"))
        self.assertEqual((f.read_bytes(), (self.d / "a.txt.old").read_bytes()), (b"new", b"mine"))
        self.assertEqual(self.lines, ["BACKUP: " + f.as_posix() + ".old", "WRITE: " + f.as_posix()])

    def test_a_preview_shows_the_lines_and_writes_nothing(self):
        f, new = self.d / "a.txt", self.d / "x" / "b.txt"
        f.write_bytes(b"mine")
        self.assertTrue(self.write(f, "new", "[try] "))
        self.assertEqual(self.lines, ["[try] BACKUP: " + f.as_posix() + ".old", "[try] WRITE: " + f.as_posix()])
        self.assertTrue(self.write(new, "new", "[try] ", executable=True))
        self.assertFalse(self.write(f, "mine", "[try] "))
        self.assertEqual(self.lines, ["[try] SAME: " + f.as_posix()])
        self.assertEqual((os.listdir(self.d), f.read_bytes()), (["a.txt"], b"mine"))

    def test_only_a_command_is_made_executable(self):
        for options, modes in (({}, []), ({"executable": True}, [mock.call(0o755)])):
            with mock.patch.object(Path, "chmod") as chmod:
                self.write(self.d / str(len(options)), "x", **options)
            self.assertEqual(chmod.mock_calls, modes)

    def test_delete(self):
        f = self.d / "a.txt"
        self.assertFalse(S.delete_file(f, "", self.lines.append, WORDS))
        f.write_bytes(b"")
        self.assertTrue(S.delete_file(f, "[try] ", self.lines.append, WORDS))
        self.assertTrue(f.exists())
        self.assertTrue(S.delete_file(f, "", self.lines.append, WORDS))
        self.assertFalse(f.exists())
        self.assertEqual(self.lines, ["[try] DELETE: " + f.as_posix(), "DELETE: " + f.as_posix()])


class Links(Folder):
    def test_a_link_to_a_folder_is_made_seen_and_removed_without_its_target(self):
        target, link = self.d / "target", self.d / "link"
        target.mkdir()
        (target / "own.txt").write_bytes(b"x")
        self.assertEqual([S.is_link(p) for p in (target, target / "own.txt", link)], [False] * 3)
        S.create_link(target, link)
        self.assertTrue(S.is_link(link) and S.is_link(str(link)))
        self.assertTrue(os.path.samefile(link, target))
        os.rename(target, self.d / "moved")
        self.assertTrue(S.is_link(link))           # it points at nothing now
        os.rename(self.d / "moved", target)
        S.delete_link(link)
        self.assertEqual((os.path.lexists(link), (target / "own.txt").read_bytes()), (False, b"x"))

    def test_a_symlink_and_a_junction_are_links(self):
        for symlink, junction in ((True, False), (False, True), (False, False)):
            with mock.patch.object(Path, "is_symlink", lambda p: symlink), \
                    mock.patch.object(S, "os", types.SimpleNamespace(path=types.SimpleNamespace(isjunction=lambda p: junction))):
                self.assertEqual(S.is_link(self.d), symlink or junction)

    def test_a_python_without_isjunction_reads_the_kind_of_the_entry(self):
        folder = self.d / "folder"
        folder.mkdir()
        for tag, expected in ((0xA0000003, True), (0xA000000C, False), (0, False)):
            old = types.SimpleNamespace(path=types.SimpleNamespace(), lstat=lambda p: types.SimpleNamespace(st_reparse_tag=tag))
            with mock.patch.object(S, "os", old), mock.patch("stat.IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003, create=True):
                self.assertEqual(S.is_link(folder), expected)
        with mock.patch.object(S, "os", types.SimpleNamespace(path=types.SimpleNamespace(), lstat=os.lstat)):
            self.assertEqual((S.is_link(folder), S.is_link(self.d / "none")), (False, False))

    def fake(self, name, rmdir=None):
        calls = []

        def call(kind, error=None):
            def f(*a, **kw):
                calls.append((kind, a, kw))
                if error:
                    raise error
            return f
        return calls, mock.patch.object(S, "os", types.SimpleNamespace(name=name, rmdir=call("rmdir", rmdir), unlink=call("unlink"), symlink=call("symlink")))

    def test_windows_removes_the_folder_entry_first_and_others_never_do(self):
        for name, error, expected in (("nt", None, ["rmdir"]), ("nt", OSError(), ["rmdir", "unlink"]), ("posix", None, ["unlink"])):
            calls, patch = self.fake(name, error)
            with patch:
                S.delete_link("p")
            self.assertEqual(calls, [(kind, ("p",), {}) for kind in expected])

    def test_windows_makes_a_junction_and_a_symlink_only_without_that_call(self):
        made, symlink = [], [("symlink", ("t", "p"), {"target_is_directory": True})]
        api = types.SimpleNamespace(CreateJunction=lambda *a: made.append(a))
        for name, module, junctions, others in (("nt", api, [("t", "p")], []), ("nt", types.SimpleNamespace(), [], symlink), ("nt", None, [], symlink),
                                                ("posix", api, [], symlink)):
            made.clear()
            calls, patch = self.fake(name)
            with patch, mock.patch.dict(sys.modules, {"_winapi": module}):
                S.create_link("t", "p")
            self.assertEqual((made, calls), (junctions, others))

    def test_a_refused_junction_is_an_error_of_the_caller(self):
        def refuse(*a):
            raise OSError("no")
        calls, patch = self.fake("nt")
        with patch, mock.patch.dict(sys.modules, {"_winapi": types.SimpleNamespace(CreateJunction=refuse)}), self.assertRaises(OSError):
            S.create_link("t", "p")
        self.assertEqual(calls, [])


class Programs(unittest.TestCase):
    """systemctl, launchctl and the PowerShell texts with a made-up `run`."""
    def call(self, function, *args, code=0, out="", err="", error=None, **kw):
        self.lines, self.ran = [], []

        def run(cmd, **options):
            self.ran.append((cmd, options))
            if error:
                raise error
            return subprocess.CompletedProcess(cmd, code, out, err)
        return function(*args, run, self.lines.append, WORDS, **kw)

    def test_systemctl(self):
        args = ["enable", "--now", "x.timer"]
        name = "systemctl --user enable --now x.timer"
        self.assertTrue(self.call(S.systemctl, args, err="a note"))
        self.assertEqual(self.ran, [(["systemctl", "--user", *args], {"capture_output": True, "text": True, "timeout": 60})])
        self.assertEqual(self.lines, ["  [OK] " + name])
        self.assertFalse(self.call(S.systemctl, args, code=1, out="never shown", err="first\n" + "x" * 300 + "\n\n"))
        self.assertEqual(self.lines, ["  [ERR] " + name, "    " + "x" * 200])
        self.assertFalse(self.call(S.systemctl, args, code=1, out="never shown", err=" \n"))
        self.assertEqual(self.lines, ["  [ERR] " + name])
        self.assertFalse(self.call(S.systemctl, args, error=FileNotFoundError("gone")))
        self.assertEqual(self.lines, [f"  [ERR] {name}: gone"])

    def test_launchctl(self):
        args, name = ["bootout", "gui/1/x"], "launchctl bootout gui/1/x"
        self.assertTrue(self.call(S.launchctl, args, err="a note"))
        self.assertEqual(self.ran, [(["launchctl", *args], {"capture_output": True, "text": True, "timeout": 60})])
        self.assertEqual(self.lines, ["  [OK] " + name])
        for out, err, shown in (("a\nb\n", "", ["    b"]), ("a", "c\nd", ["    d"]), ("", "", []), ("a", " ", [])):
            self.assertFalse(self.call(S.launchctl, args, code=5, out=out, err=err))
            self.assertEqual(self.lines, ["  [ERR] " + name] + shown)
        for code, expected in ((0, True), (5, False)):
            self.assertEqual((self.call(S.launchctl, args, code=code, err="x", quiet=True), self.lines), (expected, []))
        self.assertFalse(self.call(S.launchctl, args, error=OSError("gone"), quiet=True))
        self.assertEqual(self.lines, [f"  [ERR] {name}: gone"])

    def test_a_powershell_text_gets_its_values_through_the_environment(self):
        with mock.patch.dict(os.environ, {"KEPT": "1", "TWICE": "old"}, clear=True):
            self.assertTrue(self.call(S.run_task, "pwsh", "text", {"TWICE": "new", "MINE": "a 'b'"}))
        self.assertEqual(self.ran, [(["pwsh", "-NoProfile", "-NonInteractive", "-Command", "text"],
                                     {"capture_output": True, "text": True, "encoding": "utf-8", "errors": "replace", "timeout": 120,
                                      "env": {"KEPT": "1", "TWICE": "new", "MINE": "a 'b'"}})])
        self.assertEqual(self.lines, [])
        r = S.run_snippet("pwsh", "text", {}, lambda cmd, **kw: (cmd[-1], kw["timeout"]), 7)
        self.assertEqual(r, ("text", 7))

    def test_a_task_that_cannot_be_set_is_shown(self):
        for out, err, shown in (("a\nb\n", "", ["    b"]), ("a", "c\n" + "d" * 300, ["    " + "d" * 200]), ("", "", []), ("a", " ", [])):
            self.assertFalse(self.call(S.run_task, "pwsh", "text", {}, code=3, out=out, err=err))
            self.assertEqual(self.lines, ["  [ERR] TASKS (code 3)"] + shown)
        self.assertFalse(self.call(S.run_task, "pwsh", "text", {}, error=subprocess.TimeoutExpired("pwsh", 120)))
        self.assertEqual(len(self.lines), 1)
        self.assertTrue(self.lines[0].startswith("  [ERR] TASKS: Command 'pwsh' timed out"))


class Texts(unittest.TestCase):
    def test_a_word_of_a_unit(self):
        for value, word in (("/a/b", "/a/b"), ("/a b/c", '"/a b/c"'), ("/50%/x", "/50%%/x"), ("/5 %", '"/5 %%"'), (Path("x"), "x")):
            self.assertEqual(S.unit_word(value), word)

    def test_the_plist_of_an_agent(self):
        made = S.agent_plist("org.example.job", ("/usr/bin/python3", "-I"), {"A": "1"}, "/tmp/x.log", StartInterval=300, Nice=10)
        self.assertEqual(plistlib.loads(made.encode("utf-8")), {
            "Label": "org.example.job", "ProgramArguments": ["/usr/bin/python3", "-I"], "ProcessType": "Background", "StartInterval": 300, "Nice": 10,
            "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin", "A": "1"}, "StandardOutPath": "/tmp/x.log", "StandardErrorPath": "/tmp/x.log"})
        self.assertEqual(made, S.agent_plist("org.example.job", ["/usr/bin/python3", "-I"], {"A": "1"}, "/tmp/x.log", Nice=10, StartInterval=300))

    def test_the_own_keys_and_the_own_path_win(self):
        d = plistlib.loads(S.agent_plist("x", ["y"], {"PATH": "/mine"}, StandardOutPath="/out").encode("utf-8"))
        self.assertEqual((d["EnvironmentVariables"], d["StandardOutPath"], d["StandardErrorPath"]), ({"PATH": "/mine"}, "/out", "/dev/null"))


if __name__ == "__main__":
    unittest.main()
