r"""The signature under a text that a session wrote for a person: one place that writes it and one that recognises it.

A tool that takes a person's own words as an instruction must tell them from what that person's session wrote from the same account. So
recognition errs to one side: a text counts as signed in any letter case, with or without accents, with a curly or a straight
apostrophe, across a line break, with invisible characters or the marks of bold and italic in it, and when something was added before
the closing bracket. Whoever quotes a signature in a text of their own is asked once more; an unrecognised one would turn a session's
text into an instruction.

What differs between users comes in as a parameter:

  SIGNATURE = Signature("({owner} AI assistant)", earlier=[r"\[bot(?: [0-9a-f]{7})?\]"], owner=english_genitive)
  SIGNATURE.write("Ada")     "(Ada's AI assistant)"
  SIGNATURE.found(text)      somewhere in the text
  SIGNATURE.ends(text)       as its last words

`earlier`: patterns of the tags used before, still recognised in old records; they are matched on the folded text (kit_core/text.py: lower case, no
accents) without the marks of bold, italic and code. `owner`: a function that puts the name into the form the text needs. To change a signature, first let every machine recognise the new one, then write it.
"""
import re
import unicodedata

from kit_core.text import fold

OWNER_MAX = 60      # characters a name may have to be recognised
APOSTROPHES = re.compile("[\u2018\u2019\u201b\u02bc\u02b9\u00b4\u2032\uff07]")   # replaced before fold(), which takes U+00B4 apart
MARKS = str.maketrans("", "", "*_~`")   # bold, italic, struck out and code


def english_genitive(name):
    return name + "'s"


def turkish_genitive(name):
    """Can'ın, Ali'nin, Umut'un, Banu'nun, Gül'ün: the suffix follows the last vowel, a name that ends in a vowel takes an n before it."""
    vowels = [c for c in name.replace("I", "\u0131").replace("\u0130", "i").lower() if c in "a\u0131ou\u00e2\u00fbei\u00f6\u00fc\u00ee"]
    last = vowels[-1] if vowels else "e"
    suffix = {"a": "\u0131n", "\u0131": "\u0131n", "\u00e2": "\u0131n", "o": "un", "u": "un", "\u00fb": "un", "\u00f6": "\u00fcn", "\u00fc": "\u00fcn"}.get(last, "in")
    ends_in_vowel = vowels and name.replace("I", "\u0131").replace("\u0130", "i").lower()[-1] == last
    return name + "'" + ("n" if ends_in_vowel else "") + suffix


class Signature:
    def __init__(self, text, earlier=(), owner=str):
        if text.count("{owner}") != 1:
            raise ValueError("a signature text holds {owner} once")
        self.text, self.owner = text, owner
        before, after = (r"\s+".join(re.escape(w) for w in part.split(" ")) for part in map(self._plain, text.split("{owner}")))
        after = re.sub(r"(?:\\?[^\w\s\\])+\Z", "", after)   # the closing bracket is not asked for: "... assistant.)" is a signature too
        new = before + r"[^()\[\]]{1,%d}?" % OWNER_MAX + after + r"(?!\w)"
        self._any = re.compile("|".join("(?:%s)" % x for x in (new, *earlier)))
        self._end = re.compile(r"(?:%s)[^\w(\[]*\Z" % self._any.pattern)

    @staticmethod
    def _plain(text):
        text = "".join(c for c in text if unicodedata.category(c) != "Cf")
        return fold(APOSTROPHES.sub("'", text)).translate(MARKS)

    def write(self, name):
        return self.text.replace("{owner}", self.owner(name))

    def found(self, text):
        return bool(self._any.search(self._plain(str(text or ""))))

    def ends(self, text):
        return bool(self._end.search(self._plain(str(text or ""))))
