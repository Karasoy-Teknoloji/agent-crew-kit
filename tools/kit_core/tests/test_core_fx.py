"""Tests for kit_core/fx.py (no network). Run: python -I -m unittest discover -s tools/kit_core/tests"""
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from kit_core import fx  # noqa: E402

KEYS = ("rate", "day", "got", "asked")
XML = ('<Tarih_Date Tarih="05.03.2027" Date="03/05/2027"><Currency Kod="EUR" CurrencyCode="EUR"><ForexSelling>70.5</ForexSelling></Currency>'
       '<Currency Kod="USD" CurrencyCode="USD"><ForexBuying>60.1</ForexBuying><ForexSelling>60.25</ForexSelling></Currency></Tarih_Date>')
NOON = 1_804_248_000        # 2027-03-05 12:00 UTC = 15:00 Istanbul
HOUR, DAY = 3600, 86400


class Parse(unittest.TestCase):
    def test_the_selling_rate_of_the_dollar_and_its_date(self):
        self.assertEqual(fx.parse(XML), (60.25, "2027-03-05"))
        self.assertEqual(fx.parse(XML.replace("60.25", "60,25").replace("Tarih=", "x=")), (60.25, ""))

    def test_anything_else_is_no_rate(self):
        for xml in ("", "<html>busy</html>", XML.replace("60.25", "0.5"), XML.replace("60.25", "1000.5"), XML.replace("60.25", ""), XML.replace('"USD"', '"GBP"')):
            self.assertIsNone(fx.parse(xml), xml[:60])


class Due(unittest.TestCase):
    def test_the_latest_release_is_1530_in_istanbul(self):
        self.assertEqual(fx.last_release(NOON), NOON + HOUR / 2 - DAY)
        self.assertEqual([fx.last_release(NOON + s) for s in (1800, HOUR)], [NOON + 1800] * 2)

    def test_due_when_older_than_the_release_and_not_tried_within_the_hour(self):
        def due(**d):
            return fx.required(d, NOON, KEYS)
        self.assertTrue(due())
        self.assertFalse(due(asked=NOON - HOUR + 1))
        self.assertTrue(due(asked=NOON - HOUR))
        self.assertFalse(due(rate=60.0, got=fx.last_release(NOON)))
        self.assertTrue(due(rate=60.0, got=fx.last_release(NOON) - 1))


class Refresh(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = os.path.join(d.name, "cache", "fx.json")
        self.calls = 0

    def refresh(self, now, answer=XML):
        def fetch():
            self.calls += 1
            if answer is None:
                raise OSError("offline")
            return answer
        return fx.refresh(self.path, KEYS, now, fetch)

    def test_the_cache_has_the_names_of_the_side(self):
        self.assertEqual(self.refresh(NOON), {"asked": NOON, "rate": 60.25, "day": "2027-03-05", "got": NOON})
        self.assertEqual(fx.read(self.path), {"asked": NOON, "rate": 60.25, "day": "2027-03-05", "got": NOON})
        self.assertEqual(os.listdir(os.path.dirname(self.path)), ["fx.json"])
        if os.name == "posix":
            self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)

    def test_a_fresh_rate_is_not_fetched_again_and_a_failure_keeps_it(self):
        self.refresh(NOON)
        self.refresh(NOON + 60)
        self.assertEqual(self.calls, 1)
        for now, answer, calls in ((NOON + 2 * HOUR, None, 2), (NOON + 2 * HOUR + 60, None, 2), (NOON + 4 * HOUR, "<html/>", 3)):
            got = self.refresh(now, answer)
            self.assertEqual((got["rate"], got["got"], self.calls), (60.25, NOON, calls))

    def test_a_broken_cache_counts_as_none(self):
        os.makedirs(os.path.dirname(self.path))
        for text in ("{", "[1]", ""):
            Path(self.path).write_text(text, encoding="utf-8")
            self.assertEqual(fx.read(self.path), {})

    def test_a_cache_that_cannot_be_written_does_not_raise(self):
        with mock.patch.object(fx, "write", side_effect=OSError("disk full")):
            self.assertEqual(self.refresh(NOON)["rate"], 60.25)

    def test_the_download_names_the_side(self):
        with mock.patch.object(fx.urllib.request, "urlopen", return_value=io.BytesIO(XML.encode("utf-8"))) as opened:
            self.assertEqual(fx.download("tool/2"), XML)
        request = opened.call_args[0][0]
        self.assertEqual((request.full_url, request.get_header("User-agent")), (fx.URL, "tool/2"))
        self.assertEqual(opened.call_args[1], {"timeout": fx.TIMEOUT})


if __name__ == "__main__":
    unittest.main()
