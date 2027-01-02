"""kit_core/share_git.py on throwaway git repos with a local remote. Run: python -I -m unittest discover -s tools/kit_core/tests"""
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.realpath(os.path.join(HERE, "..", "..")))
from kit_core import share_git as SG  # noqa: E402

PLAIN = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
NAMED = {**PLAIN, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}


def remove(folder):
    """Delete a folder with git repos; git's object files are read-only, which Windows does not delete."""
    def writable(action, path, _error):
        os.chmod(path, stat.S_IWRITE)
        action(path)
    shutil.rmtree(folder, onerror=writable)


def git(folder, *args, env=NAMED):
    return subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True, text=True, encoding="utf-8", env=env).stdout.strip()


class Folder(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="share-git-")
        self.addCleanup(remove, self.d)
        self.failed = []

    def path(self, *names):
        return os.path.join(self.d, *names)

    def tool(self, env=NAMED, **more):
        return SG.Git(lambda: {**env, "LC_ALL": "C", "GIT_TERMINAL_PROMPT": "0"}, lambda *a: self.failed.append(a), **more)

    def commit(self, repo, files, *args, env=NAMED):
        for name, text in files.items():
            SG.write_text(os.path.join(repo, *name.split("/")), text)
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "x", *args, env=env)


class SharedFiles(Folder):
    def test_a_written_file_has_the_same_line_ends_everywhere(self):
        SG.write_text(self.path("a", "b.md"), "ç\nx\n")
        self.assertEqual(Path(self.path("a", "b.md")).read_bytes(), "ç\nx\n".encode("utf-8"))
        self.assertEqual(SG.read_text(self.path("a", "b.md")), "ç\nx\n")

    def test_a_file_that_cannot_be_read_is_not_an_empty_one(self):
        Path(self.path("bad")).write_bytes(b"\xff\xfe")
        self.assertEqual((SG.read_text(self.path("bad")), SG.read_text(self.path("none"))), (None, None))
        self.assertEqual(SG.read_existing(self.path("none"), "no"), "")
        with self.assertRaisesRegex(RuntimeError, "^keep it$"):
            SG.read_existing(self.path("bad"), "keep it")
        self.assertEqual(SG.read_existing(self.path("bad"), "no", lambda path: "text of " + os.path.basename(path)), "text of bad")


class Numstat(unittest.TestCase):
    def test_the_new_path_of_a_renamed_file(self):
        for field, path in (("a.cs", "a.cs"), ("a => b", "b"), ("x/{a => b}/f", "x/b/f"), ("x/{a => }/f", "x/f"), ("{ => y}/f", "y/f")):
            self.assertEqual(SG.numstat_path(field), path, field)

    def test_lines_per_commit_without_noise_binaries_and_renames(self):
        text = "\n".join(["5\t5\tbefore.cs", "\x01h1", "", "10\t2\tsrc/a.cs", "-\t-\tlogo.png", "9\t9\tCargo.lock", "0\t0\ta => b", "3\t1\tsrc/{bin => b}/c.cs",
                          "7\t7\tdump_2020", "\x01h2", "9\t9\tobj/x.cs"])
        self.assertEqual(SG.numstat(text, SG.noise("dump_")), {"h1": (13, 3), "h2": (0, 0)})
        self.assertEqual(SG.numstat(text, SG.noise()), {"h1": (20, 10), "h2": (0, 0)})
        self.assertEqual((SG.numstat(None, SG.noise()), SG.numstat("", SG.noise())), ({}, {}))

    def test_what_is_noise(self):
        pattern = SG.noise("dump_", "a.b")
        for path in ("package-lock.json", "w/yarn.lock", "w/a.min.js", "a.js.map", "D/XModelSnapshot.cs", "Migrations/1_A.Designer.cs", "r.pdf", "r.cdr", "r.bad",
                     "l.jsonl", "i.svg", "C.g.cs", "C.g.i.cs", "bin/x", "a/obj/y.cs", "node_modules/p.js", "ui/dist/m.js", "build/m.js", "w/wwwroot/lib/j.js",
                     "x/dump_1", "a.b"):
            self.assertTrue(pattern.search(path), path)
        for path in ("a.cs", "builder/a.cs", "Migrations/1_A.cs", "my-package-lock.json", "x/a_dump_1", "dump_1/a.cs", "axb", "pdf", "src/binary/a.cs"):
            self.assertFalse(pattern.search(path), path)


class Retry(unittest.TestCase):
    def run_with(self, *outcomes, tries=3, **more):
        left = list(outcomes)

        def attempt():
            self.calls += 1
            x = left.pop(0)
            if isinstance(x, Exception):
                raise x
            return x
        self.calls = 0
        with mock.patch.object(SG.time, "sleep") as sleep:
            result = SG.retry(attempt, tries, **more)
        self.waits = [c.args[0] for c in sleep.call_args_list]
        self.assertTrue(all(1 <= w <= 4 for w in self.waits))
        return result

    def test_a_refused_attempt_is_made_again_and_the_last_one_is_not_waited_for(self):
        self.assertEqual((self.run_with(RuntimeError("a"), RuntimeError("b"), "ok"), self.calls, len(self.waits)), (("ok", None), 3, 2))
        self.assertEqual((self.run_with(RuntimeError("a"), RuntimeError("b"), RuntimeError("c")), self.calls, len(self.waits)), ((None, "c"), 3, 2))
        self.assertEqual((self.run_with(False), self.calls), ((False, None), 1))

    def test_a_hopeless_error_ends_it_and_another_kind_of_error_is_not_caught(self):
        self.assertEqual((self.run_with(RuntimeError("not listed"), "ok", hopeless=lambda e: "listed" in e), self.calls, self.waits), ((None, "not listed"), 1, []))
        with self.assertRaises(KeyError):
            self.run_with(KeyError("x"), "ok")


@unittest.skipUnless(shutil.which("git"), "git not installed")
class Share(Folder):
    def setUp(self):
        super().setUp()
        self.remote, self.seed, self.clone = self.path("remote.git"), self.path("seed"), self.path("new", "clone")
        git(self.d, "init", "-q", "--bare", "-b", "main", self.remote)
        git(self.d, "clone", "-q", self.remote, self.seed)
        git(self.seed, "checkout", "-q", "-B", "main")
        self.commit(self.seed, {"r/a.md": "1\n"})
        git(self.seed, "push", "-q", "origin", "HEAD:main")

    def head(self, *args):
        return git(self.remote, "log", "-1", *args, "main")

    def other_push(self):
        git(self.seed, "pull", "-q", "origin", "main")
        self.commit(self.seed, {"other.txt": str(len(self.failed))})
        git(self.seed, "push", "-q", "origin", "HEAD:main")

    def test_the_clone_is_made_and_then_always_what_the_remote_is(self):
        t = self.tool()
        t.prepare(self.clone, self.remote)
        self.commit(self.clone, {"r/a.md": "own\n", "r/local.md": "x\n"})
        SG.write_text(os.path.join(self.clone, "left", "over.txt"), "x")
        SG.write_text(os.path.join(self.clone, "r", "a.md"), "changed\n")
        self.other_push()
        t.prepare(self.clone, self.remote)
        self.assertEqual(git(self.clone, "rev-parse", "HEAD"), self.head("--format=%H"))
        self.assertEqual(sorted(os.listdir(self.clone)), [".git", "other.txt", "r"])
        self.assertEqual((os.listdir(os.path.join(self.clone, "r")), git(self.clone, "status", "--porcelain"), self.failed), (["a.md"], "", []))

    def test_a_repo_named_in_the_environment_is_left_alone(self):
        other = self.path("other")
        git(self.d, "clone", "-q", self.remote, other)
        SG.write_text(os.path.join(other, "r", "a.md"), "unsaved work\n")
        SG.write_text(os.path.join(other, "new.txt"), "x\n")
        before = (git(other, "rev-parse", "HEAD"), git(other, "status", "--porcelain"))
        dot_git = os.path.join(other, ".git")
        place = {"GIT_DIR": dot_git, "GIT_WORK_TREE": other}
        more = {"GIT_COMMON_DIR": dot_git, "GIT_INDEX_FILE": os.path.join(dot_git, "index"), "GIT_OBJECT_DIRECTORY": os.path.join(dot_git, "objects"),
                "GIT_NAMESPACE": "n", "GIT_PREFIX": "r/"}
        self.tool().prepare(self.clone, self.remote)
        for named, clone in ((place, self.clone), ({**place, **more}, self.clone), ({**place, **more}, self.path("new", "second"))):
            t = self.tool({**NAMED, **named})
            t.prepare(clone, self.remote)
            self.assertEqual((git(other, "rev-parse", "HEAD"), git(other, "status", "--porcelain")), before)
        SG.write_text(os.path.join(self.clone, "r", "b.md"), "x\n")
        self.assertTrue(t.publish(self.clone, "r", "m", "N", "n@example.invalid"))
        self.assertEqual(Path(t.read(self.clone, "rev-parse", "--show-toplevel")).resolve(), Path(self.clone).resolve())
        self.assertEqual((git(other, "rev-parse", "HEAD"), git(other, "status", "--porcelain"), self.failed), (*before, []))
        self.assertEqual(git(self.remote, "show", "--name-only", "--format=", "main"), "r/b.md")

    def test_a_clone_of_another_repo_is_not_touched(self):
        other = self.path("other.git")
        git(self.d, "clone", "-q", "--bare", self.remote, other)
        t = self.tool()
        t.prepare(self.clone, other)
        SG.write_text(os.path.join(self.clone, "r", "a.md"), "unsaved work\n")
        lock = os.path.join(self.clone, ".git", "index.lock")
        for change in (lambda: None, lambda: (Path(lock).touch(), os.utime(lock, (1, 1))), lambda: git(self.clone, "config", "--unset", "remote.origin.url")):
            change()
            left = os.path.exists(lock)
            with self.assertRaisesRegex(RuntimeError, "is not a clone of the repo to share with.*nothing in it was changed. Move it away") as e:
                t.prepare(self.clone, self.remote)
            self.assertNotIn(other, str(e.exception))
            self.assertEqual((SG.read_text(os.path.join(self.clone, "r", "a.md")), os.path.exists(lock)), ("unsaved work\n", left))
        self.assertEqual(self.failed, [])

    def test_what_git_writes_beside_its_answer_does_not_make_a_clone_foreign(self):
        t = self.tool({**NAMED, "GIT_TRACE": "1"})
        t.prepare(self.clone, self.remote)
        self.other_push()
        t.prepare(self.clone, self.remote)
        self.assertEqual((git(self.clone, "rev-parse", "HEAD"), self.failed), (self.head("--format=%H"), []))

    def test_the_addresses_of_one_repo(self):
        same = ["https://Host.example.com/Team/x.git", "https://host.example.com/team/x", "https://me:secret@host.example.com/team/x/", "ssh://git@host.example.com:22/team/x.git",
                "git@host.example.com:team/x.git", "host.example.com:team/x"]
        self.assertEqual({SG._repo(a) for a in same}, {"host.example.com/team/x"})
        for a in ("https://host.example.com/team/y", "https://host.example.com/other/x", "https://other.example/team/x", "git@host.example.com:team/x2", self.path("x")):
            self.assertNotEqual(SG._repo(a), "host.example.com/team/x", a)
        self.assertEqual({SG._repo(a) for a in ("https://host.example.com:443/team/x", "http://host.example.com:80/team/x.git")}, {"host.example.com/team/x"})
        self.assertEqual({SG._repo(a) for a in ("https://host.example.com:8443/team/x", "HTTPS://me@Host.example.com:8443/Team/x.git/")}, {"host.example.com:8443/team/x"})
        here = {SG._repo(a) for a in (self.remote, self.remote + os.sep, self.path("seed", "..", "remote.git"), Path(self.remote).resolve().as_uri())}
        self.assertEqual(len(here), 1, here)

    def test_the_index_lock_of_a_killed_git_goes_when_no_git_can_hold_it_any_more(self):
        t = self.tool(timeout=50, clone_timeout=70)
        t.prepare(self.clone, self.remote)
        lock = os.path.join(self.clone, ".git", "index.lock")
        Path(lock).touch()
        os.utime(lock, (time.time() - 60,) * 2)
        with self.assertRaisesRegex(RuntimeError, "index.lock"):
            t.prepare(self.clone, self.remote)
        self.assertTrue(os.path.exists(lock), "a git call may last longer than that")
        os.utime(lock, (time.time() - 80,) * 2)
        t.prepare(self.clone, self.remote)
        SG.write_text(os.path.join(self.clone, "r", "b.md"), "x\n")
        self.assertTrue(t.publish(self.clone, "r", "m", "N", "n@example.invalid"))
        self.assertFalse(os.path.exists(lock))

    def test_only_the_folder_is_published_and_nothing_new_is_no_commit(self):
        t = self.tool()
        t.prepare(self.clone, self.remote)
        before = self.head("--format=%H")
        SG.write_text(os.path.join(self.clone, "outside.txt"), "x")
        self.assertIs(t.publish(self.clone, "r", "m", "N", "n@example.invalid"), False)
        self.assertEqual(self.head("--format=%H"), before)
        SG.write_text(os.path.join(self.clone, "r", "b.md"), "ç\n")
        self.assertIs(t.publish(self.clone, "r", "rows: ç · 1", "N", "n@example.invalid"), True)
        self.assertEqual(self.head("--format=%s|%an|%ae"), "rows: ç · 1|t|t@example.invalid")
        self.assertEqual((git(self.remote, "show", "--name-only", "--format=", "main"), self.failed), ("r/b.md", []))

    def test_a_machine_without_an_identity_commits_under_the_given_name(self):
        SG.write_text(self.path("home", ".gitconfig"), "[user]\n\tuseConfigOnly = true\n")
        env = {k: v for k, v in PLAIN.items() if not k.startswith(("GIT_AUTHOR_", "GIT_COMMITTER_")) and k != "EMAIL"}
        t = self.tool({**env, "GIT_CONFIG_GLOBAL": self.path("home", ".gitconfig")})
        t.prepare(self.clone, self.remote)
        SG.write_text(os.path.join(self.clone, "r", "b.md"), "x\n")
        self.assertTrue(t.publish(self.clone, "r", "m", "Some Body", "job@example.invalid"))
        self.assertEqual(self.head("--format=%an|%ae|%cn"), "Some Body|job@example.invalid|Some Body")

    def test_a_refused_push_is_an_error_and_the_next_attempt_wins_without_a_merge(self):
        t, attempts = self.tool(), []

        def attempt():
            t.prepare(self.clone, self.remote)
            attempts.append(1)
            if len(attempts) == 1:
                self.other_push()
            SG.write_text(os.path.join(self.clone, "r", "b.md"), "x\n")
            return t.publish(self.clone, "r", "m", "N", "n@example.invalid")
        with mock.patch.object(SG.time, "sleep"):
            self.assertEqual(SG.retry(attempt, 3), (True, None))
        self.assertEqual((len(attempts), git(self.remote, "rev-list", "--count", "main"), git(self.remote, "rev-list", "--merges", "--count", "main")), (2, "3", "0"))
        self.assertEqual([x[:2] for x in self.failed], [("git push", 1)])

    def test_a_push_can_be_tried_without_writing(self):
        t = self.tool()
        t.prepare(self.clone, self.remote)
        before = self.head("--format=%H")
        self.commit(self.clone, {"r/b.md": "x\n"})
        t.push(self.clone, only_try=True)
        self.assertEqual(self.head("--format=%H"), before)
        self.other_push()
        with self.assertRaisesRegex(RuntimeError, "^push: "):
            t.push(self.clone, only_try=True)

    def test_an_unreachable_remote_is_a_short_error_on_one_line(self):
        t = self.tool()
        with self.assertRaisesRegex(RuntimeError, "^clone: ") as e:
            t.prepare(self.clone, self.path("none.git"))
        self.assertNotIn("\n", str(e.exception))
        t.prepare(self.clone, self.remote)
        git(self.clone, "remote", "set-url", "origin", self.path("none.git"))
        with self.assertRaisesRegex(RuntimeError, "^git fetch: "):
            t.prepare(self.clone, self.path("none.git"))
        self.assertEqual([x[0] for x in self.failed], ["git clone", "git fetch"])   # the program and its first argument, never the address
        self.assertEqual({type(x[1]) for x in self.failed}, {int})

    def test_another_branch(self):
        git(self.seed, "push", "-q", "origin", "HEAD:data")
        t = self.tool(branch="data")
        t.prepare(self.clone, self.remote)
        SG.write_text(os.path.join(self.clone, "r", "b.md"), "x\n")
        self.assertTrue(t.publish(self.clone, "r", "m", "N", "n@example.invalid"))
        self.assertEqual((git(self.remote, "rev-list", "--count", "data"), git(self.remote, "rev-list", "--count", "main")), ("2", "1"))

    def test_an_answer_is_no_failure_and_a_failure_is_reported_once(self):
        t = self.tool()
        self.assertIsNone(t.read(self.seed, "config", "--get", "no.such"))
        self.assertIsNone(t.read(self.seed, "rev-parse", "--verify", "-q", "none^{commit}"))
        SG.write_text(os.path.join(self.seed, "r", "a.md"), "2\n")
        self.assertEqual((t.run(self.seed, "diff", "--quiet"), self.failed), ((1, ""), []))
        self.assertIsNone(t.read(self.seed, "log", "none"))
        self.assertNotEqual(t.run(self.seed, "log", "none")[0], 0)
        self.assertEqual([x[0] for x in self.failed], ["git log", "git log"])
        self.assertIn("none", self.failed[0][2])

    def test_a_command_that_takes_too_long_or_does_not_start(self):
        t = self.tool(timeout=5, clone_timeout=7)
        for error, kind in ((subprocess.TimeoutExpired("git", 1), "TimeoutExpired"), (FileNotFoundError("git"), "FileNotFoundError")):
            self.failed.clear()
            with mock.patch.object(SG.hidden, "run", side_effect=error) as run:
                self.assertIsNone(t.read(self.seed, "status", timeout=3))
                self.assertEqual(t.run(self.seed, "status"), (1, kind))
                with self.assertRaisesRegex(RuntimeError, "^clone: %s$" % kind):
                    t.prepare(self.clone, self.remote)
            self.assertEqual([c.kwargs["timeout"] for c in run.call_args_list], [3, 5, 7])
            self.assertEqual(self.failed, [("git status", kind, ""), ("git status", kind, ""), ("git clone", kind, "")])

    def test_the_environment_asks_nothing(self):
        env = SG.quiet_environment()
        self.assertEqual((env["GIT_TERMINAL_PROMPT"], env["GCM_INTERACTIVE"], env["LC_ALL"]), ("0", "never", "C"))
        self.assertLessEqual({k for k in os.environ if k not in ("GIT_TERMINAL_PROMPT", "GCM_INTERACTIVE", "LC_ALL")}, set(env))

    def test_a_program_in_the_settings_of_a_clone_is_not_started(self):
        mark = self.path("started").replace("\\", "/")
        git(self.seed, "config", "core.fsmonitor", "touch '%s'; false" % mark)
        self.assertEqual(self.tool().read(self.seed, "status", "--porcelain"), "")
        self.tool().run(self.seed, "status", "--porcelain")
        self.assertFalse(os.path.exists(mark))
        git(self.seed, "status", "--porcelain")
        self.assertTrue(os.path.exists(mark), "the setting would have started a program")


@unittest.skipUnless(shutil.which("git"), "git not installed")
class OwnCommits(Folder):
    ME = {**NAMED, "GIT_AUTHOR_EMAIL": "Me@example.invalid"}

    def repo(self, *names):
        folder = self.path("root", *names)
        os.makedirs(folder)
        git(folder, "init", "-q", "-b", "main")
        return folder

    def test_clones_are_found_two_levels_deep_and_not_below_a_clone(self):
        for names in (("b",), ("group", "a"), ("group", "sub", "deep"), (".hidden",), ("node_modules", "x"), ("b", "inner")):
            os.makedirs(self.path("root", *names, ".git"))
        self.assertEqual(SG.clones(self.path("root")), [self.path("root", "b"), self.path("root", "group", "a")])
        self.assertEqual(SG.clones(self.path("root"), 3), [self.path("root", "b"), self.path("root", "group", "a"), self.path("root", "group", "sub", "deep")])
        self.assertEqual(SG.clones(self.path("root", "b")), [self.path("root", "b")])
        self.assertEqual(SG.clones(self.path("none")), [])

    def test_own_finished_commits_of_the_last_hours_count_once(self):
        a = self.repo("a")
        self.commit(a, {"old.cs": "1\n"}, "--date=2020-01-01T00:00:00Z", env={**self.ME, "GIT_COMMITTER_DATE": "2020-01-01T00:00:00Z"})
        self.commit(a, {"x.cs": "1\n2\n", "ç ş.cs": "1\n", "y.lock": "1\n"}, env=self.ME)
        self.commit(a, {"x.cs": "1\n3\n"}, env=self.ME)
        self.commit(a, {"z.cs": "1\n"})                                            # somebody else
        git(a, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.d, "clone", "-q", a, self.path("root", "b"))                      # the same commits in a second clone
        git(a, "update-ref", "refs/remotes/origin/dev", "HEAD~1")
        self.commit(a, {"unfinished.cs": "1\n"}, env=self.ME)
        t = self.tool()
        self.assertEqual(t.own_commits("me@example.invalid", self.path("root"), SG.noise()), (2, 4, 1))
        self.assertEqual(t.own_commits("me@example.invalid", self.path("root"), SG.noise("x.c")), (2, 1, 0))
        self.assertEqual(t.own_commits("me@example.invalid", self.path("root"), SG.noise(), 24 * 365 * 15), (3, 5, 1))
        self.assertEqual(t.own_commits("nobody@example.invalid", self.path("root"), SG.noise()), (0, 0, 0))
        self.assertEqual((t.own_commits("", self.path("root"), SG.noise()), t.own_commits("me@example.invalid", None, SG.noise())), (None, None))
        self.assertEqual(self.failed, [])


if __name__ == "__main__":
    unittest.main()
