"""kit_core/upstream_check.py on two throwaway git repos. Run: python -I -m unittest discover -s tools/kit_core/tests"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.realpath(os.path.join(HERE, "..", "..")))
from kit_core import upstream_check as uc  # noqa: E402


def git(repo, *args):
    env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull, GIT_AUTHOR_NAME="t",
               GIT_AUTHOR_EMAIL="t@example.invalid", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, env=env).stdout.strip()


def commit(repo, files, message):
    for rel, text in files.items():
        p = Path(repo, rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


class Repos(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.up, self.kit = os.path.join(self.d, "up"), os.path.join(self.d, "kit")
        for repo in (self.up, self.kit):
            os.makedirs(repo)
            git(repo, "init", "-q", "-b", "main")
        up_base = commit(self.up, {"arac/a.py": "1\n", "kural/r.md": "1\n"}, "base")
        kit_base = commit(self.kit, {"tools/a.py": "1\n", "rules/r.md": "1\n"}, "base")
        commit(self.up, {"arac/a.py": "2\n"}, "change a")
        commit(self.up, {"rapor/x.md": "1\n"}, "a report")
        commit(self.up, {"arac/new.py": "1\n"}, "a tool nobody mapped")
        commit(self.kit, {"tools/a.py": "2\n"}, "port a\n\nUpstream-port: abc")
        commit(self.kit, {"rules/r.md": "2\n", "tools/own.py": "1\n", "tools/kit-only.md": "1\n"}, "own work")
        self.data = {"ref": "main", "kit_baseline": kit_base, "kit_only": ["tools/kit-only.md"],
                     "company_only": [{"why": "reports", "paths": ["rapor/*"]}],
                     "components": [{"name": "a", "ported": up_base, "map": [["arac/a.py", "tools/a.py"]]},
                                    {"name": "rules", "ported": up_base, "map": [["kural/*", "rules/*"]]}]}

    def run_main(self, *args):
        path = os.path.join(self.d, "data.json")
        Path(path).write_text(json.dumps(self.data), encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = uc.main(["--data", path, "--kit", self.kit, "--upstream", self.up, *args])
        return code, out.getvalue(), err.getvalue()


class UpstreamCheck(Repos):
    def test_pending_commits_per_component_and_unmapped_files(self):
        rows, unmapped, distinct = uc.forward(self.data, self.up, "main")
        self.assertEqual({c["name"]: [x[1] for x in p] for c, p in rows}, {"a": ["change a"], "rules": []})
        self.assertEqual(unmapped, ["arac/new.py"])   # the report is company-only
        self.assertEqual(distinct, 1)

    def test_a_ported_commit_is_not_reported_again(self):
        self.data["components"][0]["ported"] = git(self.up, "rev-parse", "HEAD")
        self.assertEqual(uc.forward(self.data, self.up, "main", "a")[0][0][1], [])

    def test_reverse_leaves_out_port_commits_and_kit_only_files(self):
        self.assertEqual(uc.reverse(self.data, self.kit), [("rules", ["rules/r.md"]), ("(unmapped)", ["tools/own.py"])])

    def test_a_component_that_moved_to_the_core_is_not_ported_any_more(self):
        self.data["components"][0]["core"] = True
        rows, unmapped, distinct = uc.forward(self.data, self.up, "main")
        self.assertEqual(([c["name"] for c, _ in rows], unmapped, distinct), (["rules"], ["arac/new.py"], 0))
        self.data["components"][1]["core"] = True
        self.assertEqual(uc.reverse(self.data, self.kit), [("(unmapped)", ["tools/own.py"])])

    def test_an_upstream_file_under_the_kits_name_is_mapped_too(self):
        commit(self.up, {"tools/a.py": "3\n"}, "a has its new name")
        rows, unmapped, _ = uc.forward(self.data, self.up, "main")
        self.assertEqual([x[1] for x in rows[0][1]], ["a has its new name", "change a"])
        self.assertEqual(unmapped, ["arac/new.py"])
        self.assertIn("tools/a.py  <->  tools/a.py", self.run_main("--find", "tools/a.py")[1])

    def test_the_upstream_clone_is_not_touched(self):
        before = git(self.up, "rev-parse", "HEAD"), git(self.up, "status", "--porcelain")
        self.assertEqual(self.run_main()[0], 0)
        self.assertEqual((git(self.up, "rev-parse", "HEAD"), git(self.up, "status", "--porcelain")), before)

    def test_errors_end_with_exit_code_2(self):
        self.assertEqual(self.run_main("--component", "nope")[0], 2)
        code, _, err = self.run_main("--ref", "no-such-ref")
        self.assertEqual(code, 2)
        self.assertIn("git log", err)


class Find(Repos):
    """--find: is a topic solved on the other side."""

    def setUp(self):
        super().setUp()
        commit(self.up, {"arac/bekle.py": "# waits for a run\n", "arac/klasor/x.py": "run\n"}, "bekle: a run that never starts")
        lock = {"modules": {"wait": {"version": "1.2.0", "files": {"tools/kit_core/wait.py": "0"}, "layers": ["tools/wait.py"]}}}
        commit(self.kit, {"tools/wait.py": "# waits for a run\n", "tools/dir/x.py": "run\n", uc.LOCK: json.dumps(lock)}, "wait: first version")
        self.data["components"][0]["map"] += [["arac/bekle.py", "tools/wait.py"], ["arac/klasor/*", "tools/dir/*"]]

    def test_a_file_of_one_side_names_its_counterpart_and_the_core_module(self):
        code, out, _ = self.run_main("--find", "bekle.py")
        self.assertEqual(code, 0)
        self.assertIn("arac/bekle.py  <->  tools/wait.py   [core: wait 1.2.0]", out)
        self.assertIn("bekle: a run that never starts", out)
        self.assertIn("wait: first version", out)   # the other side's work on the counterpart, whatever it is called there

    def test_a_topic_is_found_in_the_text_of_both_sides(self):
        out = self.run_main("--find", "RUN")[1]
        self.assertIn("arac/bekle.py  <->  tools/wait.py", out)
        self.assertIn("arac/klasor/x.py  <->  tools/dir/x.py", out)

    def test_a_file_without_a_counterpart_says_so(self):
        self.assertIn("arac/new.py  <->  (not there)", self.run_main("--find", "new.py")[1])

    def test_files_over_the_same_core_module_belong_together_without_a_map(self):
        self.data["components"][0]["map"] = []
        mine = {"modules": {"wait": {"version": "1.1.0", "files": {}, "layers": ["arac/bekle.py"]}}}
        commit(self.up, {uc.LOCK: json.dumps(mine)}, "pin")
        self.assertIn("arac/bekle.py  <->  tools/wait.py   [core: wait 1.1.0]", self.run_main("--find", "bekle.py")[1])
        shutil.rmtree(os.path.join(self.kit, "tools"))   # the other repo is the core itself: no lock file, but the manifest
        listed = {"modules": {"wait": {"version": "1.2.0", "files": ["wait.py"]}}}
        commit(self.kit, {uc.MANIFEST: json.dumps(listed), "tools/kit_core/wait.py": "x\n"}, "core")
        self.assertIn("arac/bekle.py  <->  tools/kit_core/wait.py", self.run_main("--find", "bekle.py")[1])

    def test_a_subject_the_console_cannot_show_does_not_stop_it(self):
        env = dict(os.environ, PYTHONIOENCODING="cp1254")
        code = "import sys; sys.path.insert(0, sys.argv[1]); from kit_core import upstream_check as u; u.utf8_output(); print('a \\u2192 b')"
        r = subprocess.run([sys.executable, "-c", code, str(Path(uc.__file__).resolve().parents[1])], capture_output=True, env=env)
        self.assertEqual((r.returncode, r.stdout.decode("utf-8").strip()), (0, "a \u2192 b"), r.stderr)

    def test_nothing_found_is_exit_code_1(self):
        self.assertEqual(self.run_main("--find", "no such thing")[0], 1)

    def test_a_rename_table_works_as_the_name_map(self):
        self.data = {"paths": {"arac/bekle.py": "tools/wait.py"}, "dirs": {"arac/klasor": "tools/dir"}}
        out = self.run_main("--find", "bekle", "--ref", "main")[1]
        self.assertIn("arac/bekle.py  <->  tools/wait.py", out)
        self.assertIn("arac/klasor/x.py  <->  tools/dir/x.py", self.run_main("--find", "klasor", "--ref", "main")[1])
        self.assertEqual(self.run_main()[0], 2)   # no components: the port lists need the other format


if __name__ == "__main__":
    unittest.main()
