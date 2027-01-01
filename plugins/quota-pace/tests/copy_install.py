"""The bin folder of a copy install, for tests that run the scripts from a scratch ~/.claude: taken from the installer's own lists."""
import os
import shutil
import sys

PLUG = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, PLUG)
import install_common  # noqa: E402


def copy_bin(claude):
    for src, dst, _ in install_common.FILES + install_common.COST_FILES:
        if dst.startswith("bin/"):
            target = os.path.join(claude, dst)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.copy(os.path.join(PLUG, src), target)
