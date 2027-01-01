"""The rule files are what tools/rule_build.py writes: an edit made by hand in one of them fails here, and the message says where it belongs.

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


if __name__ == "__main__":
    unittest.main()
