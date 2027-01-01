"""General rules for agents, written once: a template of the core plus a side's own data gives the full text of a rule file.

A template (rule_text/*.md) is Markdown in which every line ends with its id, `<!-- id -->`; the id of a table or a code block stands on a line of
its own below it. Three kinds of slot:

  {name}   a value of the side. Every one must be given and must not be empty.
  {ref}    where the side's record of the decision goes, e.g. "(decision 12)". A line without a record renders without it.
  {more}   where the side's pointer to further text goes, e.g. "→ `releases`". Also optional.

The side's data for one template is a dict; every key is optional:

  values     {slot name: text}
  lines      {id: {"ref": text, "more": text}}
  replace    {id: text}       the side's own wording in place of the core's line
  leave_out  {id: reason}     a line of the core the side does not have
  add        [{"id": ..., "after": id, "text": text}]    the side's own lines; those with the same `after` keep their order

A text is a string or a list of lines, and is taken as it stands: slots are filled in lines of the core only. Data that nothing uses is an error,
so a mistyped or outdated id or name never passes in silence.
"""
import difflib
import re
from pathlib import Path

TEMPLATES = Path(__file__).resolve().parent / "rule_text"
ID = re.compile(r"^(.*?) ?<!-- ([a-z0-9-]+) -->$")
SLOT = re.compile(r"\{([a-z_]+)\}")
KEYS = {"values", "lines", "replace", "leave_out", "add"}
ADD_KEYS = {"id", "after", "text"}


class RuleTextError(ValueError):
    """The template and the side's data do not fit together; one problem per line."""


def entries(template):
    """[(id, [lines])] of a template; a blank line is (None, [""])."""
    out, block = [], []
    for n, line in enumerate(template.removesuffix("\n").split("\n"), 1):
        m = ID.match(line)
        if m and (not m.group(1) or not block):
            out.append((m.group(2), block if not m.group(1) else [m.group(1)]))
            block = []
        elif m or not line and block:
            raise RuleTextError("template line %d: the line above it has no id" % n)
        elif line:
            block.append(line)
        else:
            out.append((None, [""]))
    if block:
        raise RuleTextError("template: the last line has no id")
    return out


def render(template, side):
    """[(line, id, "core" | "side")] of the full text. RuleTextError names everything that is missing, unknown or unused."""
    core, out, used, bad = entries(template), [], set(), []
    values, lines, own = side.get("values", {}), side.get("lines", {}), side.get("add", [])
    for n, a in enumerate(own, 1):
        name = "add, entry %d (%s)" % (n, a.get("id", "no id"))
        bad += ["%s: no `%s`" % (name, k) for k in sorted(ADD_KEYS - set(a))]
        bad += ["%s: unknown key `%s`; a record or pointer is part of its text" % (name, k) for k in sorted(set(a) - ADD_KEYS)]
    if bad:
        raise RuleTextError("\n".join(bad))
    given = {("values", k) for k in values} | {("lines", i, k) for i, d in lines.items() for k in d}
    given |= {(key, i) for key in ("replace", "leave_out") for i in side.get(key, {})} | {("add", a["id"]) for a in own}
    ids = [i for i, _ in core if i] + [a["id"] for a in own]
    bad += ["id used twice: %s" % i for i in sorted({i for i in ids if ids.count(i) > 1})]
    bad += ["unknown key: %s" % k for k in sorted(set(side) - KEYS)]

    def put(text, rule, origin):
        text = text.split("\n") if isinstance(text, str) else text
        if not "".join(text).strip():
            bad.append("empty text: %s" % rule)
        out.extend((line, rule, origin) for line in text)

    def fill(rule, text):
        def slot(m):
            name = m.group(1)
            if name in ("ref", "more"):
                key, value = ("lines", rule, name), lines.get(rule, {}).get(name)
                if value is None:
                    return ""
            else:
                key, value = ("values", name), values.get(name)
            used.add(key)
            if not value or not value.strip():
                bad.append("no value for {%s} in %s" % (name, rule))
            return " " + value if key[0] == "lines" and value else value or ""
        return SLOT.sub(slot, text)

    def follow(rule):
        for a in own:
            if a["after"] == rule and ("add", a["id"]) not in used:
                used.add(("add", a["id"]))
                put(a["text"], a["id"], "side")
                follow(a["id"])

    for rule, text in core:
        if rule is None:
            out.append(("", None, "core"))
        elif rule in side.get("leave_out", {}):
            used.add(("leave_out", rule))
        elif rule in side.get("replace", {}):
            used.add(("replace", rule))
            put(side["replace"][rule], rule, "side")
        else:
            put([fill(rule, x) for x in text], rule, "core")
        if rule:
            follow(rule)
    bad += ["not used by the template: %s" % " ".join(x) for x in sorted(given - used)]
    if bad:
        raise RuleTextError("\n".join(dict.fromkeys(bad)))
    return out


def text_of(rendered):
    return "".join(line + "\n" for line, _, _ in rendered)


def compare(text, rendered):
    """[(line number in text, "changed" | "extra" | "missing", id, origin)] where a text differs from its rendering; `extra` names the line before it."""
    here, want, out = text.split("\n"), text_of(rendered).split("\n"), []
    source = [(rule, origin) for _, rule, origin in rendered] + [(None, "core")]
    for op, a, b, c, d in difflib.SequenceMatcher(None, here, want, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        both = min(b - a, d - c)
        out += [(a + k + 1, "changed", *source[c + k]) for k in range(both)]
        out += [(k + 1, "extra", *source[max(c + both - 1, 0)]) for k in range(a + both, b)]
        out += [(a + both + 1, "missing", *source[k]) for k in range(c + both, d)]
    return out
