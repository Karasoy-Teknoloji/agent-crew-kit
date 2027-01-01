"""The build of a side's rule files: each one is a template of the core (rule_text/*.md; format and data: rule_text.py) plus the side's own data.

A side has a thin layer outside this folder:

  build = rule_build.Build(root, ("WORKING-RULES.md", "SCREEN.md"), "rules/team.json", "python3 tools/rule_build.py")
  sys.exit(build.main(__doc__))

  files     names of the generated files; each has a template of the same name in lower case and its own part in the data file
  data      the side's data file: a JSON object {file name: data as rule_text.render takes it}; the files are written next to it
  command   what a person runs to write the files; the messages name it

`problems()` is for a test or a CI step: [] when the files are what their sources give, else lines that name the edited line and its source.
"""
import argparse
import json
import sys
from pathlib import Path

from kit_core import rule_text

TEMPLATES = "tools/kit_core/rule_text/"
KIND = {"changed": "differs", "extra": "is extra", "missing": "a line is missing here"}


def read(path):
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def once(pairs):
    """A JSON object; json itself keeps the last of two equal keys and says nothing."""
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError('the key "%s" is there twice in one object' % key)
        out[key] = value
    return out


class Build:
    """`root` of a method: another checkout with the same layout (default: the one of the layer)."""

    def __init__(self, root, files, data, command):
        self.root, self.files, self.data, self.command = Path(root), tuple(files), data, command
        self.folder = data.rpartition("/")[0]

    def path(self, name, root=None):
        return Path(root or self.root) / self.folder / name

    def render(self, root=None, source=None):
        """{file: rendering}. ValueError with a readable text when the sources do not fit together. source(path) gives the text of a source, default: of `root`."""
        source, out = source or (lambda path: read(Path(root or self.root) / path)), {}
        try:
            data = json.loads(source(self.data), object_pairs_hook=once)
        except ValueError as e:
            raise ValueError("%s: %s" % (self.data, e))
        if not isinstance(data, dict) or set(data) != set(self.files):
            raise ValueError("%s: needs exactly these parts: %s" % (self.data, ", ".join(self.files)))
        for f in self.files:
            try:
                out[f] = rule_text.render(source(TEMPLATES + f.lower()), data[f])
            except (ValueError, KeyError, TypeError, AttributeError) as e:
                raise ValueError("%s, part %s, does not fit %s%s: %s" % (self.data, f, TEMPLATES, f.lower(), e if isinstance(e, ValueError) else repr(e)))
        return out

    def advice(self, f, kind, rule, origin):
        """Where the person who edited the generated file has to make the change instead."""
        if kind == "extra":
            return "no source has this line. Put it into %s, %s, `add`, with \"after\": \"%s\"" % (self.data, f, rule)
        if origin == "side":
            return "it comes from %s, %s, \"%s\". Change it there" % (self.data, f, rule)
        return ("it comes from the core template %s%s, \"%s\". Its values, record and skill: %s, `values` and `lines`. Our own wording, or not this line: `replace` "
                "or `leave_out` there. The general sentence for everyone: in the core (tools/kit_core/README.md)" % (TEMPLATES, f.lower(), rule, self.data))

    def problems(self, root=None):
        """[] when the files are what their sources give."""
        try:
            want = self.render(root)
            out = ["%s/%s:%d: %s: %s, then run %s" % (self.folder, f, n, KIND[kind], self.advice(f, kind, rule, origin), self.command)
                   for f in self.files for n, kind, rule, origin in rule_text.compare(read(self.path(f, root)), want[f])]
        except (OSError, ValueError) as e:
            return [str(e)]
        return out and ["%s/*.md are generated files; the next `%s` overwrites an edit made in them" % (self.folder, self.command)] + out

    def write(self, root=None, out=print):
        """Writes what differs; prints the lines it drops, so an edit made in a generated file is not lost without a trace."""
        for f, want in self.render(root).items():
            path = self.path(f, root)
            have, text = read(path) if path.exists() else "", rule_text.text_of(want)
            if have == text:
                continue
            lines = have.split("\n")
            for n, kind, _, _ in rule_text.compare(have, want):
                out("%s/%s:%d: %s%s" % (self.folder, f, n, kind, "" if kind == "missing" else ", it was: " + lines[n - 1]))
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)

    def main(self, doc, argv=None):
        """The command line of the layer; `doc` is its docstring."""
        sys.stdout.reconfigure(encoding="utf-8")
        ap = argparse.ArgumentParser(description=doc.split("\n")[0])
        ap.add_argument("--check", action="store_true", help="write nothing; exit 1 when a file differs from its sources")
        if ap.parse_args(argv).check:
            found = self.problems()
            print("\n".join(found) or "OK")
            return 1 if found else 0
        try:
            self.write()
        except (OSError, ValueError) as e:
            print(e)
            return 1
        print("OK")
        return 0
