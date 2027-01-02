"""kit_core/page_address.py: the origin of an address, and two addresses of one page.
Run: python3 -I -m unittest discover -s tools/kit_core/tests -p 'test_core_page_address.py'"""
import os
import sys
import unittest

sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")))
from kit_core import page_address as pa  # noqa: E402


class Address(unittest.TestCase):
    def test_origin(self):
        for url, want in (("https://example.com/a?b#c", "https://example.com"), ("HTTPS://Example.COM", "https://example.com"),
                          ("http://example.com:80/", "http://example.com"), ("https://example.com:443", "https://example.com"),
                          ("http://example.com:443/", "http://example.com:443"), ("https://example.com:80", "https://example.com:80"),
                          ("https://example.com:8443/x", "https://example.com:8443"), ("https://example.com:0/", "https://example.com"),
                          ("https://user:word@example.com/", "https://example.com"), ("https://bücher.example/", "https://xn--bcher-kva.example"),
                          ("http://[::1]:8080/", "http://[::1]:8080"), ("http://127.0.0.1/", "http://127.0.0.1"),
                          ("https://a..example/", "https://a..example"), ("https://" + "a" * 64 + ".example/", "https://" + "a" * 64 + ".example")):
            self.assertEqual(pa.origin(url), want, url)

    def test_no_origin(self):
        for url in (None, "", "about:blank", "file:///etc/x", "ftp://example.com/", "chrome://settings", "data:text/html,x", "example.com", "//example.com/a",
                    "https://", "https:///x", "http://[bad", "https://example.com:99999/", "https://example.com:x/", 5, ["https://example.com"]):
            self.assertIsNone(pa.origin(url), url)

    def test_same_page(self):
        same = (("https://example.com", "HTTPS://EXAMPLE.com:443/"), ("https://example.com?q=1", "https://example.com/?q=1"),
                ("https://bücher.example/a", "https://xn--bcher-kva.example/a"), ("https://example.com/a?b#c", "https://example.com/a?b#c"))
        for a, b in same:
            self.assertIs(pa.same_page(a, b), True, (a, b))
            self.assertIs(pa.same_page(b, a), True, (b, a))

    def test_another_page(self):
        page = "https://example.com/a?b=1#c"
        for other in ("https://example.com/A?b=1#c", "https://example.com/a?b=2#c", "https://example.com/a?b=1#d", "https://example.com/a?b=1", "http://example.com/a?b=1#c",
                      "https://example.org/a?b=1#c", "https://example.com:444/a?b=1#c", "https://example.com/a/?b=1#c", "about:blank", "", None):
            self.assertIs(pa.same_page(page, other), False, other)
            self.assertIs(pa.same_page(other, page), False, other)

    def test_two_without_an_origin_are_not_one_page(self):
        for url in ("about:blank", "", None, "file:///x"):
            self.assertIs(pa.same_page(url, url), False, url)


if __name__ == "__main__":
    unittest.main()
