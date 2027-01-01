"""Wraps a status line that is wider than the terminal, between its parts and never inside one.

stdin is the text, stdout the same text with line breaks. Breaks fall at " | " and, inside such a segment, at " · ". A side calls main() with the
names of its two environment variables; argv[1] is the Claude folder (default ~/.claude), read only for the padding in settings.json.

  width   the side's width variable > COLUMNS (Claude Code sets it for the status line) > the controlling terminal; none known = no wrapping
  margin  the side's margin variable, else 4 (measured margin of Claude Code) + 2 x statusLine.padding
"""
import json
import os
import re
import sys

ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
WIDE = ((0x1100, 0x115F), (0x2E80, 0xA4CF), (0xAC00, 0xD7A3), (0xF900, 0xFAFF), (0xFE30, 0xFE6F), (0xFF00, 0xFF60),
        (0xFFE0, 0xFFE6), (0x1F300, 0x1FAFF), (0x20000, 0x3FFFD))
ZERO = ((0x300, 0x36F), (0x200B, 0x200F), (0xFE00, 0xFE0F))
MIN_WIDTH = 20


def cells(text):
    """Cells a text takes on screen: escape sequences 0, wide characters and emoji 2, zero-width characters 0."""
    total = 0
    for ch in ANSI.sub("", text):
        cp = ord(ch)
        if not any(a <= cp <= b for a, b in ZERO):
            total += 2 if any(a <= cp <= b for a, b in WIDE) else 1
    return total


def number(name, digits):
    """The whole number in an environment variable, None when it holds anything else."""
    value = os.environ.get(name, "").strip()
    return int(value) if re.fullmatch(r"[0-9]{1,%d}" % digits, value) else None


def width(variable):
    """Usable columns, 0 when nothing tells them."""
    for name in (variable, "COLUMNS"):
        if (number(name, 4) or 0) >= MIN_WIDTH:
            return number(name, 4)
    try:    # the status line process usually has no terminal
        import fcntl
        import struct
        import termios
        fd = os.open("/dev/tty", os.O_RDONLY)
        try:
            return struct.unpack("HHHH", fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\0" * 8))[1]
        finally:
            os.close(fd)
    except Exception:
        return 0


def margin(variable, folder):
    given = number(variable, 3)
    if given is not None:
        return given
    try:
        with open(os.path.join(folder, "settings.json"), encoding="utf-8-sig") as f:
            padding = json.load(f).get("statusLine", {}).get("padding")
        if isinstance(padding, (int, float)) and not isinstance(padding, bool) and 0 < int(padding) <= 50:
            return 4 + 2 * int(padding)
    except (OSError, ValueError, AttributeError):
        pass
    return 4


def wrap(text, limit):
    """A part joins the row, with the separator it had, when it fits, and starts the next row when it does not. A row never starts with a
    separator; a part that is wider than the limit alone stays whole."""
    rows = []
    for line in re.split(r"\r?\n", text):
        if cells(line) <= limit:
            rows.append(line)
            continue
        row = None
        for segment in line.split(" | "):
            for i, part in enumerate(segment.split(" · ")):
                joined = part if row is None else row + (" · " if i else " | ") + part
                if row is None or cells(joined) <= limit:
                    row = joined
                else:
                    rows.append(row)
                    row = part
        rows.append(row)
    return "\n".join(rows)


def main(width_variable, margin_variable):
    text = sys.stdin.buffer.read().decode("utf-8", "replace")
    columns = width(width_variable)
    if columns:
        folder = sys.argv[1] if len(sys.argv) > 1 else os.path.expanduser("~/.claude")
        text = wrap(text, max(columns - margin(margin_variable, folder), MIN_WIDTH))
    sys.stdout.buffer.write(text.encode("utf-8"))
