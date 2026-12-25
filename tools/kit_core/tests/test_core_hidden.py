"""Tests for kit_core/hidden.py. Run: python -I -m unittest discover -s tools/kit_core/tests"""
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from kit_core import hidden  # noqa: E402

NT = os.name == "nt"


class Hidden(unittest.TestCase):
    def test_flags_are_create_no_window_on_windows_only(self):
        self.assertEqual(hidden.NO_WINDOW, 0x08000000 if NT else 0)
        self.assertEqual(hidden.flags(0x200), 0x200 | hidden.NO_WINDOW)

    def test_run_and_popen_add_the_flag_and_keep_the_callers_flags(self):
        with mock.patch.object(subprocess, "run") as run:
            hidden.run(["x"], creationflags=0x200, timeout=5)
        kw = run.call_args.kwargs
        self.assertEqual(kw["creationflags"], 0x200 | hidden.NO_WINDOW if NT else kw.get("creationflags", 0x200))
        self.assertEqual(kw["timeout"], 5)
        with mock.patch.object(subprocess, "Popen") as po:
            hidden.popen(["x"])
        self.assertEqual(po.call_args.kwargs.get("creationflags", 0), hidden.NO_WINDOW)

    def test_visible_leaves_the_flag_out_but_keeps_the_callers_own(self):
        with mock.patch.object(subprocess, "run") as run:
            hidden.run(["x"], visible=True)
            self.assertNotIn("creationflags", run.call_args.kwargs)
            hidden.run(["x"], visible=True, creationflags=0x200)
            self.assertEqual(run.call_args.kwargs["creationflags"], 0x200)
        with mock.patch.object(subprocess, "Popen") as po:
            hidden.popen(["x"], visible=True)
        self.assertNotIn("creationflags", po.call_args.kwargs)

    def test_a_real_child_still_runs_and_returns_output(self):
        r = hidden.run([sys.executable, "-c", "print('ok')"], capture_output=True, text=True, timeout=60)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "ok"))


if __name__ == "__main__":
    unittest.main()
