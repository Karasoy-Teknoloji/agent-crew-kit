"""Tests for kit_core/rule_build.py. Run: python -I -m unittest discover -s tools/kit_core/tests"""
import contextlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from kit_core import rule_build as B  # noqa: E402

COMMAND = "python3 tools/orchard.py"
SIDE = {"FRUIT.md": {"values": {"tool": "a brush"}, "add": [{"id": "own", "after": "wash", "text": "- Own."}]}, "TREES.md": {}}


class Build(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        (self.root / B.TEMPLATES).mkdir(parents=True)
        (self.root / B.TEMPLATES / "fruit.md").write_text("# Fruit <!-- title -->\n- Wash with {tool}. <!-- wash -->\n", encoding="utf-8")
        (self.root / B.TEMPLATES / "trees.md").write_text("- Water. <!-- water -->\n", encoding="utf-8")
        (self.root / "garden").mkdir()
        self.side(SIDE)
        self.build = B.Build(self.root, ("FRUIT.md", "TREES.md"), "garden/side.json", COMMAND)
        self.build.write(out=lambda line: None)
        self.fruit = self.root / "garden" / "FRUIT.md"

    def side(self, data):
        (self.root / "garden" / "side.json").write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")

    def run_main(self, *argv):
        with contextlib.redirect_stdout(io.TextIOWrapper(io.BytesIO(), encoding="utf-8", newline="")) as out:
            code = self.build.main("Title.\nMore.", argv)
            out.flush()
            return code, out.buffer.getvalue().decode("utf-8")

    def test_the_files_stand_next_to_the_data_file(self):
        self.assertEqual(self.fruit.read_bytes(), b"# Fruit\n- Wash with a brush.\n- Own.\n")
        self.assertEqual(self.build.problems(), [])

    def test_an_edit_names_its_line_its_source_and_the_command(self):
        self.fruit.write_text("# Fruit\n- Wash with sand.\n- Mine.\n- More.\n", encoding="utf-8")
        note, core, own, extra = self.build.problems()
        self.assertIn("garden/*.md are generated files; the next `%s`" % COMMAND, note)
        self.assertIn('garden/FRUIT.md:2: differs: it comes from the core template tools/kit_core/rule_text/fruit.md, "wash"', core)
        self.assertIn('garden/FRUIT.md:3: differs: it comes from garden/side.json, FRUIT.md, "own"', own)
        self.assertIn('garden/FRUIT.md:4: is extra: no source has this line. Put it into garden/side.json, FRUIT.md, `add`, with "after": "own"', extra)
        self.assertTrue(all(x.endswith("then run " + COMMAND) for x in (core, own, extra)))

    def test_write_prints_what_it_drops_and_check_writes_nothing(self):
        text = self.fruit.read_bytes()
        self.fruit.write_bytes(text + b"- More.\n")
        self.assertEqual(self.run_main("--check")[0], 1)
        self.assertNotEqual(self.fruit.read_bytes(), text)
        self.assertEqual(self.run_main(), (0, "garden/FRUIT.md:4: extra, it was: - More.\nOK\n"))
        self.assertEqual(self.fruit.read_bytes(), text)
        self.assertEqual(self.run_main("--check"), (0, "OK\n"))

    def test_windows_line_ends_are_no_difference(self):
        self.fruit.write_bytes(self.fruit.read_bytes().replace(b"\n", b"\r\n"))
        self.assertEqual(self.build.problems(), [])

    def test_a_missing_file_is_a_problem_and_is_written(self):
        self.fruit.unlink()
        self.assertIn("FRUIT.md", self.build.problems()[0])
        self.assertEqual(self.run_main()[0], 0)
        self.assertEqual(self.build.problems(), [])

    def test_data_that_does_not_fit_is_one_problem_and_writes_nothing(self):
        for data, words in (("{", "garden/side.json: "), ("[]", "needs exactly these parts: FRUIT.md, TREES.md"), ({"FRUIT.md": {}}, "needs exactly these parts"),
                            ({**SIDE, "FRUIT.md": {}}, "no value for {tool} in wash"), ({**SIDE, "TREES.md": []}, "part TREES.md, does not fit"),
                            ('{"FRUIT.md": {}, "FRUIT.md": {}}', '"FRUIT.md" is there twice')):
            with self.subTest(words):
                self.side(data)
                self.assertEqual(len(self.build.problems()), 1)
                self.assertIn(words, self.build.problems()[0])
                self.assertEqual(self.run_main()[0], 1)
        self.assertEqual(self.fruit.read_bytes(), b"# Fruit\n- Wash with a brush.\n- Own.\n")

    def test_another_checkout_and_another_source_of_the_texts(self):
        other = self.root / "other"
        shutil.copytree(self.root / "garden", other / "garden")
        shutil.copytree(self.root / B.TEMPLATES, other / B.TEMPLATES)
        (other / "garden" / "TREES.md").write_text("- Dig.\n", encoding="utf-8")
        self.assertEqual((len(self.build.problems(other)), self.build.problems()), (2, []))
        self.build.write(other, out=lambda line: None)
        self.assertEqual(self.build.problems(other), [])
        got = self.build.render(source=lambda path: json.dumps({"FRUIT.md": {}, "TREES.md": {}}) if path.endswith(".json") else "- %s <!-- a -->\n" % path)
        self.assertEqual(got["TREES.md"], [("- tools/kit_core/rule_text/trees.md", "a", "core")])


if __name__ == "__main__":
    unittest.main()
