"""kit_core/core_sync.py on throwaway git repos. Run: python -I -m unittest discover -s tools/kit_core/tests

Private-looking test data is put together at run time, so that this file itself passes the guard."""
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
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from kit_core import core_sync as cs  # noqa: E402

BOT = "1+dev" + "@users.noreply.github.com"
D = cs.CORE_DIR


def git(repo, *args, email=BOT, check=True):
    env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL=email,
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL=email)
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, env=env)
    if check and r.returncode:
        raise AssertionError(r.stderr)
    return r.stdout.strip() if check else r


def modules(**versions):
    m = {"base": {"version": "1.0.0", "files": ["base.py"], "needs": []}, "wait": {"version": "1.0.0", "files": ["wait.py"], "needs": ["base"]}}
    for name, v in versions.items():
        m[name]["version"] = v
    return json.dumps({"modules": m})


class Case(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.core, self.side = os.path.join(self.d, "core"), os.path.join(self.d, "side")
        for repo in (self.core, self.side):
            os.makedirs(repo)
            git(repo, "init", "-q", "-b", "main")
        self.words = os.path.join(self.d, "words")
        Path(self.words).write_text("# names\nAcme\n\u015eirin \u0130\u015fler\nzebra*\n", encoding="utf-8")
        empty = mock.patch.object(cs, "CONFIG", os.path.join(self.d, "no-config"))
        empty.start()
        self.addCleanup(empty.stop)
        env = mock.patch.dict(os.environ, {"GIT_AUTHOR_EMAIL": BOT, "GIT_COMMITTER_EMAIL": BOT, "GIT_AUTHOR_NAME": "t", "GIT_COMMITTER_NAME": "t",
                                           "GIT_CONFIG_GLOBAL": os.devnull})
        env.start()
        self.addCleanup(env.stop)
        for key in ("KIT_CORE_REPO", "KIT_CORE_WORDS"):
            os.environ.pop(key, None)
        self.v1 = self.commit({cs.MANIFEST: modules(), D + "base.py": "B = 1\n", D + "wait.py": "a = 1\n\n\n\nz = 1\n"}, "first")

    def put(self, repo, files):
        for rel, text in files.items():
            p = Path(repo, rel)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")

    def commit(self, files, message, **kw):
        self.put(self.core, files)
        git(self.core, "add", "-A")
        git(self.core, "commit", "-q", "--no-verify", "-m", message, **kw)
        return git(self.core, "rev-parse", "HEAD")

    def run_main(self, *args, repo=None):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cs.main(["--repo", repo or self.side, "--core", self.core, *args])
        return code, out.getvalue() + err.getvalue()

    def text(self, rel, repo=None):
        return Path(repo or self.side, rel).read_text(encoding="utf-8")

    def lock(self):
        return json.loads(self.text(cs.LOCK))["modules"]


class Gate(Case):
    """`gate`, as a side's pre-commit hook runs it."""

    def setUp(self):
        super().setUp()
        self.run_main("take", "wait")
        self.stage()
        git(self.side, "commit", "-q", "-m", "taken")

    def stage(self, files=None):
        self.put(self.side, files or {})
        git(self.side, "add", "-A")

    def gate(self):
        return self.run_main("gate")

    def test_a_change_in_a_copy_is_refused_with_the_way_to_the_core(self):
        self.stage({D + "wait.py": "a = 2\n"})
        code, out = self.gate()
        self.assertEqual(code, 3)
        self.assertIn(D + "wait.py   (wait)", out)
        self.assertIn("core_sync.py offer wait", out)
        git(self.side, "commit", "-q", "-m", "by force")
        self.stage({"other.py": "x\n"})
        self.assertEqual(self.gate()[0], 0)                                   # a later commit that touches no core file is not held up

    def test_a_deleted_copy_and_a_file_of_ones_own_are_refused(self):
        os.remove(os.path.join(self.side, D, "base.py"))
        self.stage({D + "own.py": "x\n"})
        code, out = self.gate()
        self.assertEqual(code, 3)
        self.assertIn(D + "base.py   (base)", out)
        self.assertIn(D + "own.py   (no core module", out)

    def test_take_passes_and_half_of_it_does_not(self):
        self.commit({cs.MANIFEST: modules(wait="1.1.0"), D + "wait.py": "a = 2\n"}, "second")
        self.run_main("take", "wait")
        git(self.side, "add", D + "wait.py")
        self.assertEqual(self.gate()[0], 3)
        self.stage()
        self.assertEqual(self.gate(), (0, ""))

    def test_windows_line_ends_pass(self):
        Path(self.side, D, "wait.py").write_bytes(b"a = 1\r\n\r\n\r\n\r\nz = 1\r\n")
        self.stage()
        self.assertEqual(self.gate()[0], 0)

    def test_other_work_and_a_repo_without_a_lock_pass(self):
        self.stage({"own/wait.py": "x\n"})
        self.assertEqual(self.gate(), (0, ""))
        self.put(self.core, {D + "wait.py": "a = 3\n"})
        git(self.core, "add", "-A")
        self.assertEqual(self.run_main("gate", repo=self.core), (0, ""))

    def test_the_first_commit_of_a_repo_is_checked_too(self):
        new = os.path.join(self.d, "new")
        shutil.copytree(self.side, new, ignore=shutil.ignore_patterns(".git"))
        git(self.d, "init", "-q", "-b", "main", new)
        self.put(new, {D + "wait.py": "a = 9\n"})
        git(new, "add", "-A")
        self.assertEqual(self.run_main("gate", repo=new)[0], 3)


class Copies(Case):
    def test_take_brings_the_module_and_what_it_needs_and_pins_them(self):
        self.assertEqual(self.run_main("take", "wait")[0], 0)
        self.assertEqual(self.text(D + "base.py"), "B = 1\n")
        self.assertEqual({k: (m["version"], m["commit"]) for k, m in self.lock().items()}, {"base": ("1.0.0", self.v1), "wait": ("1.0.0", self.v1)})
        self.assertEqual(self.run_main("status")[0], 0)

    def test_a_changed_copy_is_reported_with_the_way_back(self):
        self.run_main("take", "wait")
        self.put(self.side, {D + "wait.py": "a = 2\n"})
        code, out = self.run_main("status")
        self.assertEqual(code, 1)
        self.assertIn("wait 1.0.0: changed here", out)
        self.assertIn("core_sync.py offer wait", out)
        self.assertIn("base 1.0.0: same as the core", out)
        self.assertEqual(self.run_main("take", "wait")[0], 2)            # never overwritten silently
        self.assertEqual(self.text(D + "wait.py"), "a = 2\n")
        self.assertEqual(self.run_main("take", "wait", "--force")[0], 0)
        self.assertEqual(self.run_main("status")[0], 0)

    def test_pins_that_the_core_does_not_have_are_found(self):
        self.run_main("take", "wait")
        self.assertEqual(self.run_main("status", "--pins", "main")[0], 0)
        good = self.text(cs.LOCK)
        self.put(self.side, {D + "wait.py": "a = 6\n", cs.LOCK: good.replace(cs.digest("a = 1\n\n\n\nz = 1\n"), cs.digest("a = 6\n"))})
        self.assertEqual(self.run_main("status")[0], 0)                       # lock and copy agree with each other
        code, out = self.run_main("status", "--pins", "main")
        self.assertEqual(code, 1)
        self.assertIn("false pin: wait 1.0.0: " + D + "wait.py", out)
        git(self.core, "checkout", "-q", "-b", "side-branch")
        self.commit({cs.MANIFEST: modules(wait="1.1.0")}, "not on main")
        self.run_main("take", "wait", "--force")
        code, out = self.run_main("status", "--pins", "main")
        self.assertEqual(code, 1)
        self.assertIn("false pin: wait 1.1.0: its commit", out)

    def test_a_missing_copy_and_a_side_file_in_the_core_folder_are_reported(self):
        self.run_main("take", "wait")
        os.remove(os.path.join(self.side, D, "wait.py"))
        self.put(self.side, {D + "own.py": "x\n"})
        code, out = self.run_main("status")
        self.assertEqual(code, 1)
        self.assertIn("missing " + D + "wait.py", out)
        self.assertIn("not from the core: " + D + "own.py", out)

    def test_windows_line_ends_are_no_change(self):
        self.run_main("take", "wait")
        Path(self.side, D, "wait.py").write_bytes(b"a = 1\r\n\r\n\r\n\r\nz = 1\r\n")
        self.assertEqual(self.run_main("status")[0], 0)

    def test_update_and_rollback_by_version(self):
        self.run_main("take", "wait")
        self.commit({cs.MANIFEST: modules(wait="1.1.0", base="1.1.0"), D + "wait.py": "a = 2\n", D + "base.py": "B = 2\n"}, "second")
        self.assertIn("the core has 1.1.0", self.run_main("status")[1])
        self.assertEqual(self.run_main("take", "wait")[0], 0)
        self.assertEqual((self.text(D + "wait.py"), self.text(D + "base.py")), ("a = 2\n", "B = 2\n"))
        self.assertEqual(self.run_main("take", "wait@1.0.0")[0], 0)
        self.assertEqual(self.text(D + "wait.py"), "a = 1\n\n\n\nz = 1\n")
        self.assertEqual(self.lock()["base"]["version"], "1.1.0")        # what another module may need is not rolled back with it
        self.assertEqual(self.run_main("take", "wait@9.9.9")[0], 2)

    def second(self, **versions):
        return self.commit({cs.MANIFEST: modules(**versions), D + "wait.py": "a = %s\n" % versions.get("wait", "0"), D + "base.py": "B = %s\n" % versions.get("base", "0")}, "next")

    def test_update_takes_what_is_newer_and_says_when_nothing_is(self):
        self.run_main("take", "wait")
        self.assertEqual(self.run_main("update", "--ref", "main"), (0, "nothing newer in the core\n"))
        self.second(wait="1.1.0", base="1.1.0")
        self.assertEqual(self.run_main("update", "--ref", "main")[0], 0)
        self.assertEqual({k: m["version"] for k, m in self.lock().items()}, {"base": "1.1.0", "wait": "1.1.0"})
        self.assertEqual(self.run_main("update", "--ref", "no-such-ref")[0], 2)

    def test_update_does_not_bring_back_what_was_rolled_back(self):
        self.run_main("take", "wait")
        self.second(wait="1.1.0")
        self.run_main("update", "--ref", "main")
        self.run_main("take", "wait@1.0.0")
        self.assertEqual(self.lock()["wait"]["skip"], "1.1.0")
        self.assertIn("nothing newer", self.run_main("update", "--ref", "main")[1])
        self.assertEqual(self.lock()["wait"]["version"], "1.0.0")
        self.second(wait="1.1.1")
        self.assertEqual(self.run_main("update", "--ref", "main")[0], 0)
        self.assertEqual(self.lock()["wait"]["version"], "1.1.1")
        self.assertNotIn("skip", self.lock()["wait"])

    def test_a_module_that_needs_a_rolled_back_one_stays_and_holds_up_no_other(self):
        self.run_main("take", "wait")
        self.second(base="1.1.0")
        self.run_main("update", "--ref", "main")
        self.run_main("take", "base@1.0.0")
        self.second(wait="1.1.0", base="1.1.0")
        code, out = self.run_main("update", "--ref", "main")
        self.assertEqual(code, 2)
        self.assertIn("wait 1.0.0 stays: needs base 1.1.0", out)
        self.assertEqual({k: m["version"] for k, m in self.lock().items()}, {"base": "1.0.0", "wait": "1.0.0"})
        self.put(self.side, {D + "wait.py": "mine\n"})                       # changed here: that one stays, the newer base comes
        self.second(wait="1.1.0", base="1.2.0")
        self.assertEqual(self.run_main("update", "--ref", "main")[0], 2)
        self.assertEqual((self.lock()["base"]["version"], self.text(D + "wait.py")), ("1.2.0", "mine\n"))

    def test_the_layers_of_a_side_survive_an_update(self):
        self.run_main("take", "wait")
        lock = json.loads(self.text(cs.LOCK))
        lock["modules"]["wait"]["layers"] = ["tools/w.py"]
        self.put(self.side, {cs.LOCK: json.dumps(lock)})
        self.run_main("take", "wait")
        self.assertEqual(self.lock()["wait"]["layers"], ["tools/w.py"])
        code, out = self.run_main("status")
        self.assertEqual(code, 1)
        self.assertIn("layer not found: tools/w.py", out)   # a renamed layer must not drop out of the record
        self.put(self.side, {"tools/w.py": "x\n"})
        self.assertEqual(self.run_main("status")[0], 0)


    def test_a_file_that_is_not_from_the_core_is_not_overwritten(self):
        self.put(self.side, {D + "wait.py": "mine\n"})
        code, out = self.run_main("take", "wait")
        self.assertEqual((code, self.text(D + "wait.py")), (2, "mine\n"))
        self.assertIn("did not come from the core", out)
        self.assertFalse(os.path.exists(os.path.join(self.side, D + "base.py")), "refused as a whole: nothing was written")
        self.assertEqual(self.run_main("take", "wait", "--force")[0], 0)
        self.assertEqual(self.run_main("status")[0], 0)

    def two(self, a, z, version):
        return json.dumps({"modules": {n: {"version": version, "files": f, "needs": []} for n, f in (("a", a), ("z", z))}})

    def test_a_file_that_moves_to_another_module_survives(self):
        self.commit({cs.MANIFEST: self.two(["a.py"], ["z.py", "m.py"], "1.0.0"), D + "a.py": "a\n", D + "z.py": "z\n", D + "m.py": "m\n"}, "before")
        self.assertEqual(self.run_main("take", "a", "z")[0], 0)
        self.commit({cs.MANIFEST: self.two(["a.py", "m.py"], ["z.py"], "1.1.0")}, "moved")
        code, out = self.run_main("take", "a")
        self.assertEqual((code, self.text(D + "m.py")), (2, "m\n"))
        self.assertIn("take both", out)
        self.assertEqual(self.run_main("take", "a", "z")[0], 0)
        self.assertEqual((self.text(D + "m.py"), self.run_main("status")[0]), ("m\n", 0))

    def test_a_lock_or_a_manifest_cannot_name_a_file_elsewhere(self):
        self.assertEqual(self.run_main("take", "wait")[0], 0)
        lock = Path(self.side, cs.LOCK)
        good = lock.read_text(encoding="utf-8")
        for bad in (D + "../../outside.txt", "outside.txt", D + "..\\\\outside.txt", "/outside.txt"):
            lock.write_text(good.replace(D + "wait.py", bad), encoding="utf-8")
            for cmd in (("status",), ("take", "wait", "--force")):
                code, out = self.run_main(*cmd)
                self.assertEqual(code, 2, (bad, out))
                self.assertIn("not a file in", out)
        lock.write_text(good, encoding="utf-8")
        self.commit({cs.MANIFEST: modules(wait="1.0.1").replace("wait.py", "../../outside.txt"), "outside.txt": "x\n"}, "bad manifest")
        self.assertEqual(self.run_main("take", "wait")[0], 2)

    def test_a_lone_carriage_return_is_copied_as_it_is(self):
        Path(self.core, D, "wait.py").write_bytes(b"a = 'x\\\ry'\n")
        git(self.core, "add", "-A")
        git(self.core, "commit", "-q", "--no-verify", "-m", "cr")
        self.assertEqual(self.run_main("take", "wait")[0], 0)
        self.assertEqual(Path(self.side, D, "wait.py").read_bytes(), b"a = 'x\\\ry'\n")


class Offer(Case):
    def setUp(self):
        super().setUp()
        self.run_main("take", "wait")

    def test_a_fix_of_a_side_is_merged_with_what_the_core_did_meanwhile(self):
        self.commit({cs.MANIFEST: modules(wait="1.1.0"), D + "wait.py": "a = 1\n\n\n\nz = 2\n"}, "core work")
        self.put(self.side, {D + "wait.py": "a = 5\n\n\n\nz = 1\n"})
        code, out = self.run_main("offer", "wait", "--words", self.words)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.text(D + "wait.py", self.core), "a = 5\n\n\n\nz = 2\n")
        self.assertIn("raise the version of wait", out)

    def test_the_side_that_gave_the_fix_takes_the_new_version_without_force(self):
        self.put(self.side, {D + "wait.py": "a = 5\n"})
        self.run_main("offer", "wait", "--words", self.words)
        self.commit({cs.MANIFEST: modules(wait="1.0.1")}, "the fix")
        self.assertEqual(self.run_main("take", "wait")[0], 0)
        self.assertEqual((self.lock()["wait"]["version"], self.run_main("status")[0]), ("1.0.1", 0))

    def test_a_conflict_is_left_in_the_file_and_said(self):
        self.commit({cs.MANIFEST: modules(wait="1.1.0"), D + "wait.py": "a = 7\n\n\n\nz = 1\n"}, "core work")
        self.put(self.side, {D + "wait.py": "a = 5\n\n\n\nz = 1\n"})
        code, out = self.run_main("offer", "wait", "--words", self.words)
        self.assertEqual(code, 1)
        self.assertIn("solve 1 conflict(s)", out)
        self.assertIn("<<<<<<< side", self.text(D + "wait.py", self.core))

    def test_private_text_does_not_reach_the_core_clone(self):
        self.put(self.side, {D + "wait.py": "a = 1  # as acme wants\n\n\n\nz = 1\n"})
        code, out = self.run_main("offer", "wait", "--words", self.words)
        self.assertEqual(code, 1)
        self.assertIn("private-word", out)
        self.assertNotIn("acme", out.lower())
        self.assertEqual(git(self.core, "status", "--porcelain"), "")

    def test_nothing_to_offer_and_unfinished_core_work(self):
        self.assertEqual(self.run_main("offer", "wait", "--words", self.words)[0], 0)
        self.put(self.side, {D + "wait.py": "a = 5\n"})
        self.put(self.core, {D + "wait.py": "half done\n"})
        self.assertEqual(self.run_main("offer", "wait", "--words", self.words)[0], 2)
        self.assertEqual(self.text(D + "wait.py", self.core), "half done\n")


PRIVATE = {   # rule -> samples, each cut in two so that no line of this file is one
    "home-path": ["/ho" + "me/alice/x", "C:" + "\\Users\\alice\\x", "/Us" + "ers/alice", "/ho" + "me/user-alice"],
    "issue-ref": ["see tool" + "#12", "fix (" + "#97)", "kit" + "#35/123456"],
    "chat-id": ["U0" + "ABC12DEF"],
    "vault-path": ["kv" + "/ops/mail/smtp"],
    "private-address": ["10.1" + ".2.3", "192.16" + "8.1.20", "100.7" + "0.1.2"],
    "internal-host": ["db1.lo" + "cal", "box.tail1.ts" + ".net", "on build01.la" + "n."],
    "e-mail": ["someone" + "@corp.test"],
    "private-word": ["for ACME", "sirin i\u015fler", "\u015e\u0130R\u0130N \u0130\u015eLER", "zebraland", "x_acme_y"],
}
FINE = ["kv/<team>/<system>", "git@github.com:o/r.git", "user@example.com", "noreply@anthropic.com", "192.0.2.10", "threading.local()",
        "settings.local.json", "color #a1b2c3", "/home/user/x", "the folder /home/user.", "acmeology", "version 10.2.3", "take wait@1.0.0", "a.b-c#top", "BUILDING"]


class Guard(Case):
    def staged(self, files, message="a change"):
        self.put(self.core, files)
        git(self.core, "add", "-A")
        msg = os.path.join(self.d, "msg")
        Path(msg).write_text(message, encoding="utf-8")
        return self.run_main("guard", "--commit-msg", msg, "--words", self.words, repo=self.core)

    def test_every_rule_refuses_its_samples_without_repeating_them(self):
        for rule, samples in PRIVATE.items():
            for s in samples:
                with self.subTest(rule=rule):
                    code, out = self.staged({"docs/x.md": "first\n%s\n" % s})
                    self.assertEqual(code, 1)
                    self.assertRegex(out, rule + r" +docs/x\.md:2")
                    self.assertNotIn(s.lower(), out.lower())

    def test_harmless_text_passes(self):
        code, out = self.staged({"docs/x.md": "\n".join(FINE) + "\n"})
        self.assertEqual((code, out), (0, ""))

    def test_the_message_the_file_name_and_the_address_count_too(self):
        self.assertIn("message:3", self.staged({"docs/x.md": "ok\n"}, "subject\n\nfor acme\n# acme in a git comment\n")[1])
        self.assertIn("path of a file:1", self.staged({"docs/acme.md": "ok\n"})[1])
        with mock.patch.dict(os.environ, {"GIT_AUTHOR_EMAIL": "a" + "@corp.test"}):
            self.assertIn("author-address", self.staged({"docs/x.md": "ok 2\n"})[1])

    def raw(self, data):
        Path(self.core, "docs").mkdir(exist_ok=True)
        Path(self.core, "docs", "x.md").write_bytes(data)
        return self.staged({})

    def test_bytes_that_would_hide_a_word_are_no_way_past_it(self):
        self.assertIn("private-word", self.raw(b"ok\rfor Acme\n")[1])
        self.assertIn("not-utf-8          docs/x.md:1", self.raw("Şirin".encode("cp1254") + b"\n")[1])

    def test_a_byte_order_mark_does_not_switch_off_the_first_word(self):
        Path(self.words).write_bytes(b"\xef\xbb\xbfAcme\r\nzebra\r\n")
        self.assertIn("private-word", self.staged({"docs/x.md": "for acme\n"})[1])
        Path(self.words).write_bytes("Acme\n".encode("utf-16"))
        self.assertEqual(self.staged({"docs/x.md": "fine\n"})[0], 2, "a list it cannot read refuses")

    def test_the_users_git_settings_do_not_blind_it(self):
        Path(self.core, ".gitattributes").write_text("*.md diff=quiet\n", encoding="utf-8")
        for key, value in (("diff.noprefix", "true"), ("diff.mnemonicPrefix", "true"), ("diff.quiet.textconv", "true"), ("diff.external", "true")):
            git(self.core, "config", key, value)
            out = self.staged({D + "wait.py": "a = 3\n", "docs/x.md": "acme\n"})[1]
            self.assertIn("version-not-raised", out, key)
            self.assertIn("docs/x.md:1", out, key)
            git(self.core, "config", "--unset", key)

    def test_a_message_given_on_the_command_line_keeps_its_hash_lines(self):
        with mock.patch.dict(os.environ, {"GIT_EDITOR": ":"}):
            self.assertIn("message:3", self.staged({"docs/x.md": "ok\n"}, "subject\n\n# for acme\n")[1])

    def test_the_names_and_texts_a_push_publishes(self):
        git(self.core, "tag", "-a", "v1", "-m", "release\n\nfor acme")
        git(self.core, "tag", "-a", "v2", "-m", "fine", email="a" + "@corp.test")
        git(self.core, "tag", "-a", "v3", "-m", "fine")

        def push(name, sha):
            args = type("A", (), {"commit_msg": None, "range": None, "pre_push": "origin", "words": [self.words]})
            out = []
            code = cs.guard(self.core, args, ["%s %s %s %s\n" % (name, git(self.core, "rev-parse", sha), name, "0" * 40)], out.append)
            return code, "\n".join(out)
        git(self.core, "update-ref", "refs/remotes/origin/main", self.v1)
        self.assertIn("name of the branch or tag", push("refs/heads/fix-acme-1", "HEAD")[1])
        self.assertIn("text of the tag:3", push("refs/tags/v1", "v1")[1])
        self.assertIn("author of the tag", push("refs/tags/v2", "v2")[1])
        self.assertEqual(push("refs/tags/v3", "v3")[0], 0)
        self.assertEqual(push("refs/heads/fix-1", "HEAD")[0], 0)

    def test_a_branch_name_is_read_as_utf8_on_every_console(self):
        line = "refs/heads/x %s refs/heads/fix-şirin-işler %s\n" % (self.v1, "0" * 40)
        Path(self.words).write_text("şirin-işler\n", encoding="utf-8")
        r = subprocess.run([sys.executable, cs.__file__, "--repo", self.core, "guard", "--pre-push", "origin", "--words", self.words],
                           input=line.encode("utf-8"), capture_output=True, env=dict(os.environ, PYTHONIOENCODING="cp1254"))
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn(b"name of the branch or tag", r.stdout)

    def test_old_lines_are_not_judged_again(self):
        self.commit({"docs/old.md": "acme\nx\n"}, "before the guard")
        self.assertEqual(self.staged({"docs/old.md": "acme\ny\n"})[0], 0)

    def test_without_a_readable_word_list_it_refuses(self):
        self.assertEqual(self.run_main("guard", "--range", "HEAD~0..HEAD", repo=self.core)[0], 2)
        self.assertEqual(self.run_main("guard", "--range", "HEAD~0..HEAD", "--words", self.words + "-gone", repo=self.core)[0], 2)

    def test_a_module_change_needs_a_higher_version_a_listing_and_no_outside_import(self):
        self.assertIn("version-not-raised", self.staged({D + "wait.py": "a = 3\n"})[1])
        self.assertEqual(self.staged({D + "wait.py": "a = 3\n", cs.MANIFEST: modules(wait="1.0.1")})[0], 0)
        out = self.staged({D + "wait.py": "import settings\nfrom kit_core import base\nimport json\n", D + "new.py": "x = 1\n"})[1]
        self.assertIn("outside-import     " + D + "wait.py:1", out)
        self.assertEqual(out.count("outside-import"), 1)
        self.assertIn("unlisted-file      " + D + "new.py", out)

    def test_a_top_level_import_that_fails_on_windows_is_refused(self):
        up = {cs.MANIFEST: modules(wait="1.0.1")}
        self.assertIn("not-on-windows     " + D + "wait.py:2", self.staged({D + "wait.py": "import os\nimport fcntl\n", **up})[1])
        self.assertEqual(self.staged({D + "wait.py": "try:\n    import fcntl\nexcept ImportError:\n    fcntl = None\n", **up})[0], 0)

    def test_a_binary_file_is_refused(self):
        Path(self.core, "x.bin").write_bytes(b"\0\1\2")
        self.assertIn("binary-file", self.staged({})[1])

    def test_a_range_judges_every_commit_even_what_a_later_one_removes(self):
        self.commit({"docs/x.md": "acme\n"}, "in")
        self.commit({"docs/x.md": "gone\n"}, "out")
        code, out = self.run_main("guard", "--range", self.v1 + "..HEAD", "--words", self.words, repo=self.core)
        self.assertEqual((code, out.count("private-word")), (1, 1))

    def test_the_installed_hooks_stop_a_commit_and_a_push(self):
        self.put(self.core, {D + "core_sync.py": "print('fetched code ran')\n"})   # the hook runs the copy that installed it, not the clone's own
        self.assertEqual(self.run_main("install-hook", repo=self.core)[0], 0)
        self.assertEqual(self.run_main("install-hook", repo=self.core)[0], 0)   # again: its own hooks are replaced
        remote = os.path.join(self.d, "remote")
        git(self.core, "init", "-q", "--bare", remote)
        git(self.core, "remote", "add", "origin", remote)
        with mock.patch.dict(os.environ, {"KIT_CORE_WORDS": self.words}):
            git(self.core, "push", "-q", "--no-verify", "origin", "main")
            self.put(self.core, {"docs/x.md": "acme\n"})
            git(self.core, "add", "docs")
            r = git(self.core, "commit", "-q", "-m", "x", check=False)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("private-word", r.stdout + r.stderr)
            git(self.core, "commit", "-q", "--no-verify", "-m", "x")
            r = git(self.core, "push", "origin", "main", check=False)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("private-word", r.stdout + r.stderr)
            self.assertEqual(git(remote, "rev-parse", "main"), self.v1)
            self.assertNotEqual(git(self.core, "push", "origin", "main:new", check=False).returncode, 0)   # a new branch is judged too

    def test_a_shared_hook_folder_is_not_written_to_and_is_said(self):
        shared = os.path.join(self.d, "shared-hooks")
        os.makedirs(shared)
        git(self.core, "config", "core.hooksPath", shared)
        code, out = self.run_main("install-hook", repo=self.core)
        self.assertEqual((code, os.listdir(shared)), (0, []))
        self.assertTrue(os.path.isfile(os.path.join(self.core, ".git", "hooks", "commit-msg")))
        self.assertIn("note: core.hooksPath is", out)

    def test_a_hook_of_someone_else_is_left_alone(self):
        self.put(self.core, {".git/hooks/commit-msg": "#!/bin/sh\n"})
        self.assertEqual(self.run_main("install-hook", repo=self.core)[0], 2)
        self.assertEqual(self.text(".git/hooks/commit-msg", self.core), "#!/bin/sh\n")


if __name__ == "__main__":
    unittest.main()
