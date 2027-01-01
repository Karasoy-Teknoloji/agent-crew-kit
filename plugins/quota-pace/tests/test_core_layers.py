"""The thin layers over tools/kit_core: a copy install brings every module, above the file that imports it, and a removal takes them away again.
What the modules themselves do is tested in tools/kit_core/tests.
Run: python3 -I -m unittest discover -s plugins/quota-pace/tests -p 'test_core_layers.py'"""
import ast
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

PLUG = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path[:0] = [PLUG, os.path.join(PLUG, "bin")]
import install_common  # noqa: E402


def core_imports(path):
    """Names of the kit_core modules a file imports."""
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom) and n.module == "kit_core":
            out |= {a.name for a in n.names}
        elif isinstance(n, ast.ImportFrom) and (n.module or "").startswith("kit_core."):
            out.add(n.module.split(".")[1])
    return out


class CopyInstall(unittest.TestCase):
    def test_a_core_module_is_written_above_the_file_that_imports_it(self):
        lists = {"--free": install_common.FILES, "default": install_common.FILES + install_common.COST_FILES,
                 "--last-window": install_common.FILES + install_common.COST_FILES + install_common.LAST_WINDOW_FILES}
        for option, files in lists.items():
            for platform in ("win", "posix"):
                written = []
                for src, dst, plat in files:
                    if plat not in (platform, "both"):
                        continue
                    if dst.endswith(".py"):
                        for name in core_imports(os.path.join(PLUG, src)):
                            with self.subTest(option=option, platform=platform, file=dst, module=name):
                                self.assertIn("bin/kit_core/__init__.py", written)
                                self.assertIn("bin/kit_core/%s.py" % name, written)
                    written.append(dst)

    def test_every_installed_core_module_is_imported_by_an_installed_file(self):
        files = install_common.FILES + install_common.COST_FILES + install_common.LAST_WINDOW_FILES
        used = set().union(*(core_imports(os.path.join(PLUG, src)) for src, dst, _ in files if dst.endswith(".py")))
        self.assertEqual({os.path.basename(dst)[:-3] for _, dst, _ in files if "/kit_core/" in dst}, used | {"__init__"})

    def test_removal_deletes_the_folder_but_never_a_file_of_the_user(self):
        root = tempfile.mkdtemp(prefix="core-folder-")
        self.addCleanup(shutil.rmtree, root, True)
        folder = Path(root) / "bin" / "kit_core"
        (folder / "__pycache__").mkdir(parents=True)
        (folder / "__pycache__" / "line_wrap.cpython-312.pyc").write_bytes(b"")
        install_common.clean_core_folder(Path(root), "[-WhatIf] ")
        self.assertTrue((folder / "__pycache__" / "line_wrap.cpython-312.pyc").is_file())
        (folder / "own.txt").write_bytes(b"")
        install_common.clean_core_folder(Path(root), "")
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["own.txt"])
        (folder / "own.txt").unlink()
        install_common.clean_core_folder(Path(root), "")
        self.assertFalse(folder.exists())


if __name__ == "__main__":
    unittest.main()
