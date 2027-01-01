"""Tests for kit_core/rule_text.py and its templates. Run: python -I -m unittest discover -s tools/kit_core/tests"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from kit_core import rule_text as R  # noqa: E402

TEMPLATE = """# {team} rules <!-- title -->

## Fruit <!-- fruit -->
- Wash every apple{ref}. Use {tool}.{more} <!-- wash -->
- Eat no stone{ref}.{more} <!-- stone -->

| A |
|---|
| {tool} |
<!-- table -->
"""
VALUES = {"team": "Orchard", "tool": "a brush"}


def text(**side):
    return R.text_of(R.render(TEMPLATE, {"values": VALUES, **side}))


class Render(unittest.TestCase):
    def refused(self, *words, template=TEMPLATE, **side):
        with self.assertRaises(R.RuleTextError) as e:
            R.render(template, {"values": VALUES, **side})
        for w in words:
            self.assertIn(w, str(e.exception))

    def test_values_records_and_pointers_are_filled_in(self):
        self.assertEqual(text(lines={"wash": {"ref": "(vote 3)", "more": "→ `washing`"}}),
                         "# Orchard rules\n\n## Fruit\n- Wash every apple (vote 3). Use a brush. → `washing`\n- Eat no stone.\n\n| A |\n|---|\n| a brush |\n")

    def test_a_side_replaces_leaves_out_and_adds(self):
        got = text(replace={"wash": "- Peel it {so}."}, leave_out={"stone": "we sell them"},
                   add=[{"id": "b", "after": "stone", "text": "- B"}, {"id": "c", "after": "b", "text": ["", "C"]}, {"id": "d", "after": "stone", "text": "- D"}])
        self.assertIn("## Fruit\n- Peel it {so}.\n- B\n\nC\n- D\n\n| A |", got)

    def test_a_missing_or_empty_value_is_an_error(self):
        self.refused("{tool}", "wash", values={"team": "Orchard"})
        self.refused("{tool}", values={"team": "Orchard", "tool": " "})
        self.refused("{ref}", lines={"wash": {"ref": ""}})
        self.refused("empty text", replace={"wash": ""})

    def test_data_that_nothing_uses_is_an_error(self):
        self.refused("values colour", values={**VALUES, "colour": "red"})
        self.refused("lines wsah ref", lines={"wsah": {"ref": "(vote 3)"}})
        self.refused("lines wash note", lines={"wash": {"note": "x"}})
        self.refused("lines title ref", lines={"title": {"ref": "(vote 3)"}})
        self.refused("leave_out x", leave_out={"x": "gone"})
        self.refused("lines stone ref", leave_out={"stone": "gone"}, lines={"stone": {"ref": "(vote 3)"}})
        self.refused("add b", add=[{"id": "b", "after": "x", "text": "- B"}])
        self.refused("unknown key: ad", ad=[])

    def test_an_added_line_has_its_three_keys_and_no_other(self):
        self.refused("entry 1 (b): unknown key `ref`", add=[{"id": "b", "after": "stone", "text": "- B", "ref": "(vote 3)"}])
        self.refused("entry 1 (b): no `after`", "entry 1 (b): no `text`", "entry 2 (no id): no `id`", add=[{"id": "b"}, {"after": "b", "text": "- C"}])

    def test_an_id_is_there_once(self):
        self.refused("id used twice: wash", add=[{"id": "wash", "after": "stone", "text": "- B"}])
        self.refused("line 2", template="- no id\n- b <!-- b -->\n")
        self.refused("line 2", template="- no id\n\n- b <!-- b -->\n")
        self.refused("last line", template="- b <!-- b -->\n- no id\n")


class Compare(unittest.TestCase):
    def setUp(self):
        self.want = R.render(TEMPLATE, {"values": VALUES, "add": [{"id": "own", "after": "wash", "text": "- Own"}]})
        self.text = R.text_of(self.want)

    def test_the_same_text_has_no_difference(self):
        self.assertEqual(R.compare(self.text, self.want), [])

    def test_a_difference_names_its_line_and_where_the_line_comes_from(self):
        self.assertEqual(R.compare(self.text.replace("no stone", "a stone"), self.want), [(6, "changed", "stone", "core")])
        self.assertEqual(R.compare(self.text.replace("- Own", "- Mine"), self.want), [(5, "changed", "own", "side")])
        self.assertEqual(R.compare(self.text.replace("- Own\n", "- Own\n- More\n"), self.want), [(6, "extra", "own", "side")])
        self.assertEqual(R.compare(self.text.replace("- Own\n", ""), self.want), [(5, "missing", "own", "side")])
        self.assertEqual(R.compare(self.text[:-1], self.want), [(11, "missing", None, "core")])


class Templates(unittest.TestCase):
    def test_every_template_renders_and_every_rule_takes_a_record_and_a_pointer(self):
        found = sorted(R.TEMPLATES.glob("*.md"))
        self.assertGreater(len(found), 2)
        for path in found:
            with self.subTest(path.name):
                template = path.read_text(encoding="utf-8")
                rules = [i for i, block in R.entries(template) if i and block[0].startswith("- ")]
                side = {"values": {n: "<%s>" % n for n in set(R.SLOT.findall(template)) - {"ref", "more"}},
                        "lines": {i: {"ref": "(r)", "more": "(m)"} for i in rules}}
                got = R.text_of(R.render(template, side))
                self.assertGreater(len(rules), 2)
                self.assertNotRegex(got, r"\{|<!--")
                self.assertTrue(all(x.endswith(" (m)") and x.count(" (r)") == 1 for x in got.splitlines() if x.startswith("- ")))


if __name__ == "__main__":
    unittest.main()
