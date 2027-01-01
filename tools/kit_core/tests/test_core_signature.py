"""Tests for kit_core/signature.py and kit_core/text.py. Run: python -I -m unittest discover -s tools/kit_core/tests"""
import sys
import unicodedata
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from kit_core.signature import Signature, english_genitive, turkish_genitive  # noqa: E402
from kit_core.text import fold  # noqa: E402

TAG = r"\[bot(?:\s+[0-9a-f]{4,40})?\]"
EN = Signature("({owner} AI assistant)", earlier=[TAG], owner=english_genitive)
TR = Signature("({owner} yapay zek\u00e2 yard\u0131mc\u0131s\u0131)", earlier=[TAG], owner=turkish_genitive)


class Recognised(unittest.TestCase):
    def signed(self, sig, text):
        self.assertTrue(sig.found(text), text)
        self.assertTrue(sig.ends(text), text)

    def test_what_write_gives_is_recognised_for_any_name(self):
        for name in ("Ada", "Ali R\u0131za", "\u0130pek", "\u00d6m\u00fcr", "O'Neil", "X", "J. Smith-Jones"):
            self.signed(EN, "done. " + EN.write(name))
            self.signed(TR, "bitti.\n\n" + TR.write(name))

    def test_the_forms_people_and_programs_make_of_it(self):
        text = TR.write("\u015eule")
        for x in (text.upper(), text.replace("\u00e2", "a"), text.replace("'", "\u2019"), text.replace("'", "\u00b4"), text.replace(" ", "\n"), text.replace(" ", "  "),
                  text.replace(" ", "\u00a0"), unicodedata.normalize("NFD", text), fold(text), text[:3] + "\u200b" + text[3:], "_%s_" % text, "**%s**\n" % text,
                  text.replace("(", "(**").replace(")", "**)"), text.replace("\u015eule'nin", "*\u015eule'nin*"), text.replace(")", ".)"), text + ".", "> " + text):
            self.signed(TR, "ok " + x)

    def test_something_added_inside_the_bracket_is_still_a_signature(self):
        for x in (" :robot_face:)", ", second session)", " 2)"):
            self.assertTrue(TR.found("ok " + TR.write("\u015eule")[:-1] + x), x)

    def test_earlier_tags_stay_recognised(self):
        for x in ("[bot]", "[bot a1b2c3d]", "[BOT A1B2C3D]", "[bot  a1b2]", "[bot `a1b2c3d`]", "**[bot]**"):
            self.signed(EN, "old text " + x)

    def test_inside_a_text_it_is_found_but_does_not_end_it(self):
        for x in ("(Ada's AI assistant)", "[bot a1b2c3d]"):
            self.assertTrue(EN.found(x + "\n\n> the quoted mail"))
            self.assertFalse(EN.ends(x + "\n\n> the quoted mail"))


class NotRecognised(unittest.TestCase):
    def test_a_persons_own_words(self):
        for x in ("", None, "the AI assistant did it", "(AI assistant)", "(see Ada) AI assistant)", "Ada's AI assistant", "(Ada's AI assistants)", "[bot", "[bot please]", "robot]",
                  "(%s AI assistant)" % ("a" * 80)):
            self.assertFalse(EN.found(x), x)
            self.assertFalse(EN.ends(x), x)

    def test_a_long_text_without_a_signature_is_read_in_linear_time(self):
        self.assertFalse(EN.found("(" * 20000 + "a" * 20000 + " AI " * 5000))


class Written(unittest.TestCase):
    def test_turkish_genitive(self):
        for want in ("Can'\u0131n", "Ali'nin", "Umut'un", "Banu'nun", "G\u00fcl'\u00fcn", "\u00d6yk\u00fc'n\u00fcn", "Ay\u015fe'nin", "I\u015f\u0131k'\u0131n", "\u0130pek'in", "Yal\u0131'n\u0131n",
                     "ALI'n\u0131n", "AL\u0130'nin", "Ayla'n\u0131n", "Brr'in"):
            self.assertEqual(turkish_genitive(want.split("'")[0]), want)

    def test_a_text_without_exactly_one_owner_is_refused(self):
        for x in ("(AI assistant)", "({owner} of {owner})"):
            self.assertRaises(ValueError, Signature, x)


if __name__ == "__main__":
    unittest.main()
