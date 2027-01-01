"""Tests for kit_core/line_wrap.py. Run: python -I -m unittest discover -s tools/kit_core/tests"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(TOOLS))
from kit_core import line_wrap as lw  # noqa: E402

RUN = "import sys; sys.path.insert(0, %r); from kit_core import line_wrap; line_wrap.main('W', 'M')" % str(TOOLS)


class Wrap(unittest.TestCase):
    def test_breaks_between_parts_and_never_inside_one(self):
        self.assertEqual(lw.wrap("aaaa | bbbb | cc · dd · ee", 12), "aaaa | bbbb\ncc · dd · ee")
        self.assertEqual(lw.wrap("aaaa | bbbb · cc · dd", 16), "aaaa | bbbb · cc\ndd")
        self.assertEqual(lw.wrap("a" * 30 + " | b", 20), "a" * 30 + "\nb")

    def test_what_fits_and_given_line_breaks_stay(self):
        self.assertEqual(lw.wrap("aa | bb", 7), "aa | bb")
        self.assertEqual(lw.wrap("aa | bb\r\ncc", 7), "aa | bb\ncc")

    def test_cells_on_screen(self):
        self.assertEqual(lw.cells("\x1b[1;31mab\x1b[0m"), 2)
        self.assertEqual(lw.cells("\x1b]8;;http://x\x07ab\x1b]8;;\x07"), 2)
        self.assertEqual(lw.cells("\U0001F7E2e\u0301\u6f22"), 5)


class Settings(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)

    def width(self, **env):
        with mock.patch.dict(os.environ, env, clear=True):
            return lw.width("W")

    def margin(self, padding=None, **env):
        (Path(self.folder) / "settings.json").write_text(json.dumps({"statusLine": {"padding": padding}}), encoding="utf-8")
        with mock.patch.dict(os.environ, env, clear=True):
            return lw.margin("M", self.folder)

    def test_the_own_variable_wins_over_columns_and_nonsense_is_skipped(self):
        self.assertEqual(self.width(W="50", COLUMNS="100"), 50)
        for bad in ("", "x", "19", "-50", "12345", "\u0665\u0660"):
            self.assertEqual(self.width(W=bad, COLUMNS="100"), 100, bad)

    def test_margin(self):
        self.assertEqual(self.margin(), 4)
        self.assertEqual(self.margin(padding=2), 8)
        self.assertEqual(self.margin(padding=True), 4)
        self.assertEqual(self.margin(padding=2, M="0"), 0)
        os.remove(os.path.join(self.folder, "settings.json"))
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(lw.margin("M", self.folder), 4)

    def test_as_a_process(self):
        def run(**env):
            base = {k: v for k, v in os.environ.items() if k not in ("COLUMNS", "W", "M")}
            r = subprocess.run([sys.executable, "-S", "-E", "-c", RUN, self.folder], input="ö" * 15 + " | " + "b" * 15, capture_output=True,
                               encoding="utf-8", env={**base, **env}, timeout=60, start_new_session=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            return r.stdout.count("\n")
        self.assertEqual(run(), 0)                      # no width known
        self.assertEqual(run(COLUMNS="37"), 0)
        self.assertEqual(run(COLUMNS="36"), 1)
        self.assertEqual(run(COLUMNS="36", M="3"), 0)


if __name__ == "__main__":
    unittest.main()
