#!/usr/bin/env python3
"""rule_build: writes rules/WORKING-RULES.md, AUTONOMY.md and SCREEN.md from the general text and the team's own part.

  python3 tools/rule_build.py            write the three files; prints every line it changes
  python3 tools/rule_build.py --check    exit 1 when a file is not what its sources give; names the line and its source

The sources: the templates in tools/kit_core/rule_text/ and rules/team.json, which holds the team's values, records and pointers per line, its own
lines, and the template lines it replaces or leaves out (format: tools/kit_core/rule_text.py). The build itself is tools/kit_core/rule_build.py.
Python 3 standard library only.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # python -I drops the script dir
from kit_core import rule_build  # noqa: E402

BUILD = rule_build.Build(Path(__file__).resolve().parent.parent, ("WORKING-RULES.md", "AUTONOMY.md", "SCREEN.md"), "rules/team.json",
                         "python3 tools/rule_build.py")

if __name__ == "__main__":
    sys.exit(BUILD.main(__doc__))
