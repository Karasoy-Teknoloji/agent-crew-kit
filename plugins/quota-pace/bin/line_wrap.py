"""Wraps the status line of statusline.sh (Linux/macOS) at the terminal width: the same rule as statusline-local.ps1 (Windows). The rule is
tools/kit_core/line_wrap.py; here are only the names of this plugin: QUOTA_LINE_WIDTH (width) and QUOTA_LINE_MARGIN (margin).
Usage: line_wrap.py [claude dir]   (default ~/.claude, only used for settings.json)"""
import os
import sys

BIN = os.path.dirname(os.path.realpath(__file__))
sys.path[:0] = [BIN, os.path.join(BIN, "..", "..", "..", "tools")]   # a --copy install has kit_core next to this file, the clone in tools/
from kit_core import line_wrap  # noqa: E402

if __name__ == "__main__":
    line_wrap.main("QUOTA_LINE_WIDTH", "QUOTA_LINE_MARGIN")
