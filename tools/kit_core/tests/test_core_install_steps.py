"""kit_core/install_steps.py with made-up files and programs: no scheduler is called. Run: python -I -m unittest discover -s tools/kit_core/tests"""
import ctypes
import datetime
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
import uuid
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


class Home(Folder):
    def test_the_user_database_answers_first(self):
        database = types.SimpleNamespace(getpwuid=lambda n: types.SimpleNamespace(pw_dir=f"/accounts/{n}"))
        with mock.patch.dict(sys.modules, {"pwd": database}), mock.patch.object(S.os, "getuid", lambda: 7, create=True), \
                mock.patch.object(S, "_profile_folder", lambda: 1 / 0):
            self.assertEqual(S.real_home(), Path("/accounts/7"))

    def test_without_it_windows_asks_its_shell_and_others_have_no_answer(self):
        def refuse():
            raise OSError("no")
        for name, folder, expected in (("nt", lambda: Path("/p"), Path("/p")), ("nt", refuse, None), ("posix", lambda: Path("/p"), None)):
            with mock.patch.dict(sys.modules, {"pwd": None}), mock.patch.object(S, "os", types.SimpleNamespace(name=name)), \
                    mock.patch.object(S, "_profile_folder", folder):
                self.assertEqual(S.real_home(), expected)

    def test_the_shell_is_asked_for_the_profile_and_its_text_is_freed(self):
        calls = []

        def ask(guid, flags, token, found):
            calls.append((bytes(guid._obj), flags, token))
            found._obj.value = "/profile"
            return answer
        windll = types.SimpleNamespace(shell32=types.SimpleNamespace(SHGetKnownFolderPath=ask), ole32=types.SimpleNamespace(CoTaskMemFree=lambda p: calls.append(p.value)))
        asked = (uuid.UUID("5E6C858F-0E22-4760-9AFE-EA3317B67173").bytes_le, 0, None)
        with mock.patch.object(ctypes, "windll", windll, create=True):
            for answer, expected, seen in ((0, Path("/profile"), [asked, "/profile"]), (1, None, [asked])):
                calls.clear()
                self.assertEqual((S._profile_folder(), calls), (expected, seen))

    @unittest.skipUnless(os.name == "nt", "Windows")
    def test_a_scratch_profile_variable_is_not_the_home(self):
        with mock.patch.dict(os.environ, {"USERPROFILE": str(self.d), "HOME": str(self.d)}):
            self.assertTrue(S.real_home().is_dir())
            self.assertFalse(S.is_real_home(self.d, S.real_home()))

    def test_the_real_home_is_compared_as_a_folder(self):
        (self.d / "a").mkdir()
        self.assertTrue(S.is_real_home(self.d / "a" / "..", self.d))
        self.assertTrue(S.is_real_home(self.d, self.d / "a" / ".."))
        self.assertFalse(S.is_real_home(self.d / "a", self.d))
        self.assertIs(S.is_real_home(self.d, None), False)


class Units(Folder):
    def test_another_home_never_gets_the_configured_folder(self):
        h = Path("/h")
        for env, real, expected in (({"XDG_CONFIG_HOME": "/x"}, True, "/x"), ({"XDG_CONFIG_HOME": "/x"}, False, "/h/.config"), ({"XDG_CONFIG_HOME": ""}, True, "/h/.config"),
                                    ({}, True, "/h/.config"), ({}, False, "/h/.config")):
            with mock.patch.dict(os.environ, env, clear=True):
                self.assertEqual(S.unit_folder(h, real), Path(expected) / "systemd" / "user")

    def test_lines_for_the_variables_that_are_set(self):
        with mock.patch.dict(os.environ, {"A": '5% "x"', "B": "", "C": "c", "D": "d"}, clear=True):
            self.assertEqual(S.env_lines(("C", "A", "B", "NONE")), 'Environment="C=c"\nEnvironment="A=5%% \\"x\\""\n')
            self.assertEqual(S.env_lines(()), "")

    def test_a_linked_unit_is_replaced_and_a_preview_leaves_it(self):
        for link, tag, unlinked in ((True, "", 1), (True, "[try] ", 0), (False, "", 0)):
            path = mock.Mock(is_symlink=lambda: link)
            self.assertEqual(S.write_unit(path, "text", tag, lambda *a: a), (path, "text", tag))
            self.assertEqual(path.unlink.call_count, unlinked)

    def clean(self, function, files, *args, tag=""):
        """The names `function` removes from a folder with these files; what it says and keeps is checked here."""
        folder = Path(tempfile.mkdtemp(dir=self.d))
        for name, text in files.items():
            (folder / name).write_bytes(text.encode("utf-8"))
        self.lines = []
        found = function(folder, *args, "a note", tag, self.lines.append, WORDS, lambda p: S.backup_path(p, ".old"))
        kept = [n[:-4] for n in sorted(os.listdir(folder)) if n.endswith(".old")]
        for name in kept:
            self.assertEqual((folder / (name + ".old")).read_bytes(), files[name].encode("utf-8"))
        self.assertEqual(sorted(os.listdir(folder)), sorted((set(files) if tag else set(files) - set(kept)) | {n + ".old" for n in kept}))
        shown = [line[len(tag + "a note: "):].split(" -> BACKUP ") for line in self.lines]
        self.assertEqual(shown, [[(folder / Path(a).name).as_posix(), a + ".old"] for a, _ in shown])
        self.assertTrue(all(line.startswith(tag + "a note: ") for line in self.lines))
        names = [Path(a).name for a, _ in shown]
        self.assertEqual((found, kept), (bool(names), [] if tag else names))
        return names

    def test_dropins_that_run_the_copied_scripts_go(self):
        home = Path("/accounts/7")   # not the temporary folder: its name can have a space or, as a short Windows name, a "~"
        scripts, run = home / "s", (home / "s" / "x.py").as_posix()
        files = {"b.conf": f'[Service]\nExecStart=\n  ExecStart=/usr/bin/python3 "{run}" --save\n', "a.conf": f"ExecStartPre={run}", "home.conf": "ExecStart=~/s/x.py",
                 "unit.conf": "ExecStart=%h/s/x.py", "braces.conf": "ExecStart='${HOME}/s/../s/x.py'", "shell.conf": "ExecStart=$HOME/s/x.py",
                 "own.conf": f"ExecStart=/opt/x.py\nEnvironment=A={run}\n# {run}", "folder.conf": f"ExecStart={scripts.as_posix()} {scripts.as_posix()}-2/x.py", "word.conf": f"ExecStart {run}",
                 "twice.conf": "ExecStart=~/~/s/x.py", "back.conf": "ExecStart=~/~/../s/x.py", "equals.conf": f"ExecStart=env A=1 {run}", "b.txt": f"ExecStart={run}", "empty.conf": ""}
        gone = ["a.conf", "b.conf", "back.conf", "braces.conf", "equals.conf", "home.conf", "shell.conf", "unit.conf"]
        for tag in ("", "[try] "):
            self.assertEqual(self.clean(S.clean_script_dropins, files, scripts, home, tag=tag), gone)

    def test_dropins_that_only_set_the_times_go(self):
        files = {"a.conf": "[Timer]\nOnCalendar=\n OnCalendar=17:30 \n\n# a note\n ; another\n", "b.conf": "OnCalendar=daily", "more.conf": "[Timer]\nOnCalendar=daily\nPersistent=true",
                 "other.conf": "[Unit]\nOnCalendar=daily", "none.conf": "[Timer]\n# OnCalendar=daily\n", "empty.conf": ""}
        for tag in ("", "[try] "):
            self.assertEqual(self.clean(S.clean_calendar_dropins, files, tag=tag), ["a.conf", "b.conf"])

    def test_no_folder_and_an_unreadable_dropin_are_left_alone(self):
        self.assertIs(S.clean_calendar_dropins(self.d / "none", "", "", self.lines.append, WORDS, None), False)
        (self.d / "a.conf").mkdir()
        (self.d / "b.conf").write_bytes(b"OnCalendar=\xff")
        self.assertIs(S.clean_calendar_dropins(self.d, "n", "t", self.lines.append, WORDS, lambda p: p), True)
        self.assertEqual(len(self.lines), 1)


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
