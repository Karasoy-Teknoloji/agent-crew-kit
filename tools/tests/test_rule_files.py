"""The rule files are what tools/rule_build.py writes: an edit made by hand in one of them fails here, and the message says where it belongs.
The agent files repeat some rules, because an agent starts without CLAUDE.md: they may not go back to an older version of two of them.

Run: python -I -m unittest discover -s tools/tests -p test_rule_files.py
"""
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from kit_core.rule_build import TEMPLATES  # noqa: E402
from rule_build import BUILD  # noqa: E402

POINTER = re.compile(r"→ `([^`]+)`$", re.M)
ROOT_TOKEN = re.compile(r"root[ _-]token", re.I)
BUILD_VM = re.compile(r"\bbuild(?:[ -]|\s*/\s*lab )VMs?\b|\b(?:builds?|tests)\b(?![^.;:,]*\bCI\b)[^.;:,]*\b(?:run|go)\b[^.;:,]*\bVMs?\b", re.I)


def outdated(text):
    """Lines of an agent file that allow a use of the Vault root token or name VMs as the place for builds. UI tests do run on the lab VMs."""
    return [line for line in text.splitlines()
            if ROOT_TOKEN.search(line) and "root token is never used" not in line or BUILD_VM.search(re.sub(r"\bUI tests\b", "", line))]


class RuleFiles(unittest.TestCase):
    def test_the_files_are_what_their_sources_give(self):
        found = BUILD.problems()
        if found:       # not assertEqual: its diff cuts the lines that say what to fix
            self.fail("\n" + "\n".join(found))

    def test_every_file_a_line_points_to_exists(self):
        named = [p for f in BUILD.files for p in POINTER.findall(BUILD.path(f).read_text(encoding="utf-8"))]
        self.assertTrue(named)
        self.assertEqual([p for p in named if not (BUILD.root / p).is_file()], [])

    def test_an_edit_by_hand_is_found_in_each_file(self):
        with tempfile.TemporaryDirectory() as d:
            for folder in ("rules", TEMPLATES):
                shutil.copytree(BUILD.root / folder, Path(d) / folder)
            BUILD.write(d, out=lambda line: None)
            self.assertEqual(BUILD.problems(d), [])
            for f in BUILD.files:
                with self.subTest(f):
                    path = BUILD.path(f, d)
                    text = path.read_text(encoding="utf-8")
                    path.write_text(text + "- By hand.\n", encoding="utf-8")
                    self.assertIn("rules/%s:%d: is extra" % (f, text.count("\n") + 1), BUILD.problems(d)[1])
                    path.write_text(text, encoding="utf-8")


class AgentFiles(unittest.TestCase):
    def test_no_agent_file_uses_the_root_token_or_builds_on_a_vm(self):
        files = sorted((BUILD.root / "agents").glob("*.md"))
        self.assertGreater(len(files), 10)
        self.assertEqual([(f.name, line) for f in files for line in outdated(f.read_text(encoding="utf-8"))], [])

    def test_the_older_wordings_are_found_and_the_rule_is_not(self):
        for line in ("The Vault root token is used for exactly one thing.", "Read it from `vault#root_token`.", "They run on the team's lab/build VMs.",
                     "Builds and tests run on build VMs or in CI.", "Builds on the build/lab VMs go through the runner.", "Builds and tests run on the lab VMs."):
            self.assertEqual(outdated(line), [line])
        for line in ("The Vault root token is never used by a session.", "Builds run on the CI runners, UI tests on the team's lab VMs.", "UI tests run only on the lab VMs."):
            self.assertEqual(outdated(line), [])


if __name__ == "__main__":
    unittest.main()
