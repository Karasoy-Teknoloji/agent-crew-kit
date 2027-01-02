"""kit_core/cdp_downloads.py: who hears what of a download, in which order, and which copy is made; made-up tabs, labels and clients.
Run: python3 -I -m unittest discover -s tools/kit_core/tests -p 'test_core_cdp_downloads.py'"""
import asyncio
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")))
from kit_core import cdp_downloads as cd  # noqa: E402

BEGIN, PROGRESS = "Page.downloadWillBegin", "Page.downloadProgress"


class Client:
    def __init__(self, label, **behavior):
        self.label, self.heard = label, []
        self.downloads = {"behavior": "default", "folder": None, "events": True, **behavior}

    def send(self, message):
        self.heard.append((message["method"].removeprefix("Browser.download"), message["params"]))

    def names(self):
        return [n if n == "WillBegin" else p["state"] for n, p in self.heard]


class Downloads(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tabs, self.all, self.lines = {"A1": ("a", "s1"), "A2": ("a", "s2"), "B1": ("b", None)}, [], []
        self.d = cd.Downloads(self.tabs.get, lambda label: [c for c in self.all if c.label == label], self.lines.append, keep=3, wait=0.05)
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.folder = d.name
        self.file = os.path.join(d.name, "saved", "report (1).pdf")
        os.mkdir(os.path.dirname(self.file))
        with open(self.file, "wb") as f:
            f.write(b"content")

    def client(self, label="a", **behavior):
        self.all.append(Client(label, **behavior))
        return self.all[-1]

    def begin(self, target="A1", guid="g-1", **more):
        self.d.page_event(target, BEGIN, {"guid": guid, "url": "u", "suggestedFilename": "report.pdf", "frameId": "F", **more})

    async def until(self, done):
        for _ in range(500):
            if done():
                return
            await asyncio.sleep(0.01)
        self.fail("it never came")

    async def test_a_download_from_its_beginning_to_the_saved_file(self):
        c, other = self.client(), self.client("b")
        self.begin()
        self.d.page_event("A1", PROGRESS, {"guid": "g-1", "receivedBytes": 3, "totalBytes": 7, "state": "inProgress"})
        self.d.page_event("A1", PROGRESS, {"guid": "g-1", "receivedBytes": 7, "totalBytes": 7, "state": "completed"})
        await asyncio.sleep(0)
        self.assertEqual(c.heard, [("WillBegin", {"frameId": "F", "guid": "g-1", "url": "u", "suggestedFilename": "report.pdf"}),
                                   ("Progress", {"guid": "g-1", "totalBytes": 0, "receivedBytes": 0, "state": "inProgress"}),
                                   ("Progress", {"guid": "g-1", "totalBytes": 7, "receivedBytes": 3, "state": "inProgress"})], "the end waits for the path")
        self.assertEqual(self.lines, [])
        self.d.saved(["A1"], "g-1", "completed", name="report (1).pdf", path=self.file)
        await self.until(lambda: len(c.heard) == 4)
        self.assertEqual(c.heard[3], ("Progress", {"guid": "g-1", "totalBytes": 7, "receivedBytes": 7, "state": "completed", "filePath": self.file}))
        self.d.saved(["A1"], "g-1", "completed", path=self.file)
        await asyncio.sleep(0.1)   # longer than `wait`: the end is not told again
        self.assertEqual((len(c.heard), other.heard, self.lines), (4, [], ["download finished: owner=a"]))
        r = self.d.records["g-1"]
        self.assertEqual([r[k] for k in ("label", "session", "frame", "guid", "url", "name", "path", "state", "received", "total")],
                         ["a", "s1", "F", "g-1", "u", "report (1).pdf", self.file, "completed", 7, 7])
        self.assertIsInstance(r["time"], int)

    async def test_whose_it_is(self):
        b = self.client("b")
        for targets, guid in ((["X"], "g"), ([None, "X"], "g"), ([], "g"), (["A1"], "a/b"), (["A1"], "../x"), (["A1"], ""), (["A1"], "g" * 81), (["A1"], None),
                              (["A1"], 5)):
            self.d.saved(targets, guid, "completed", path=self.file)
        self.d.page_event("X", BEGIN, {"guid": "g"})
        self.d.page_event("A1", BEGIN, {})
        self.assertEqual((self.d.records, self.lines), ({}, []))
        self.d.saved([None, "X", "B1", "A1"], "g" * 80, name="n")
        self.assertEqual([self.d.records["g" * 80][k] for k in ("label", "session", "frame")], ["b", None, "B1"], "the first tab a label holds")
        self.begin("A1", "g" * 80)
        self.assertEqual(self.d.records["g" * 80]["label"], "b", "a later report does not change it")
        self.tabs.clear()
        self.begin("B1", "g" * 80, url="v")
        self.assertEqual((self.d.records["g" * 80]["url"], b.names()), ("v", ["WillBegin"] + ["inProgress"] * 3), "also when the tab is gone")

    async def test_the_oldest_records_go(self):
        for n in range(5):
            self.begin(guid=f"g{n}")
        self.assertEqual(list(self.d.records), ["g2", "g3", "g4"])

    async def test_who_is_told(self):
        told = [self.client(behavior=b) for b in ("default", "allow", "allowAndName")]
        quiet = [self.client(behavior="deny"), self.client(events=False), self.client()]
        quiet[2].downloads = None
        self.begin()
        self.assertEqual([c.names() for c in told + quiet], [["WillBegin", "inProgress"]] * 3 + [[]] * 3)
        self.d.page_event("A1", PROGRESS, {"guid": "g-1", "state": "canceled"})
        late = self.client()
        self.d.saved(["A1"], "g-1")
        await self.until(lambda: late.names()[-1:] == ["canceled"])
        self.assertEqual([c.names() for c in told + [late]], [["WillBegin", "inProgress", "canceled"]] * 3 + [["WillBegin", "canceled"]])
        self.assertNotIn("filePath", late.heard[1][1])
        self.assertEqual(self.lines, [])

    async def test_a_path_that_never_comes(self):
        c = self.client(behavior="allow", folder=self.folder)
        self.begin()
        self.d.page_event("A1", PROGRESS, {"guid": "g-1", "state": "completed"})
        self.d.page_event("A1", PROGRESS, {"guid": "g-1", "state": "canceled"})
        await asyncio.sleep(0)
        self.assertEqual(c.names(), ["WillBegin", "inProgress"])
        await self.until(lambda: len(c.heard) == 3)
        self.assertEqual(c.heard[2], ("Progress", {"guid": "g-1", "totalBytes": 0, "receivedBytes": 0, "state": "completed"}), "the first end holds")
        self.d.saved(["A1"], "g-1", "completed")   # the helper reports the end and names no file
        self.assertEqual(self.lines, [], "nothing is known to be saved")

    async def test_the_path_is_waited_for_as_long_as_the_side_says(self):
        loop = asyncio.get_running_loop()
        real, ahead = loop.time, [0]
        loop.time = lambda: real() + ahead[0]   # the clock of the loop is moved forward by hand
        loop.slow_callback_duration = 3600   # or the debug mode takes such a move for a callback that hangs
        self.d.wait = 1000
        c = self.client()
        self.begin()
        self.d.page_event("A1", PROGRESS, {"guid": "g-1", "state": "completed"})
        for seconds in (0, 900):
            ahead[0] = seconds
            await asyncio.sleep(0.01)
            self.assertEqual(c.names(), ["WillBegin", "inProgress"], seconds)
        ahead[0] = 1001
        await self.until(lambda: len(c.heard) == 3)
        self.assertEqual(c.names()[2], "completed")

    async def test_a_canceled_download_names_no_file(self):
        c = self.client(behavior="allow", folder=os.path.join(self.folder, "new"))
        self.d.saved(["A1"], "g-1", "canceled", path=self.file)
        await self.until(lambda: len(c.heard) == 2)
        self.assertEqual(c.heard[1], ("Progress", {"guid": "g-1", "totalBytes": 0, "receivedBytes": 0, "state": "canceled"}))
        self.assertFalse(os.path.exists(os.path.join(self.folder, "new")), "and nothing is copied")

    async def test_the_copy_for_a_client(self):
        named, like, plain = (self.client(behavior=b, folder=os.path.join(self.folder, b, "new")) for b in ("allowAndName", "allow", "default"))
        nowhere = self.client(behavior="allow")
        self.d.saved(["A1"], "g-1", "completed", path=self.file)
        await self.until(lambda: all(len(c.heard) == 2 for c in self.all))
        paths = [c.heard[1][1]["filePath"] for c in (named, like, plain, nowhere)]
        self.assertEqual(paths, [os.path.join(self.folder, "allowAndName", "new", "g-1"), os.path.join(self.folder, "allow", "new", "report (1).pdf"),
                                 self.file, self.file])
        for p in paths:
            with open(p, "rb") as f:
                self.assertEqual(f.read(), b"content")
        self.assertFalse(os.path.exists(os.path.join(self.folder, "default")))

    async def test_a_copy_that_fails_leaves_the_path_of_the_browser(self):
        c = self.client(behavior="allow", folder=self.folder)
        with mock.patch.object(cd.shutil, "copyfile", side_effect=PermissionError("its text is not for the log")):
            self.d.saved(["A1"], "g-1", "completed", path=self.file)
            await self.until(lambda: len(c.heard) == 2)
        self.assertEqual(c.heard[1][1]["filePath"], self.file)
        self.assertEqual(self.lines, ["download finished: owner=a", "download copy failed: owner=a (PermissionError)"])

    async def test_what_a_report_changes(self):
        self.d.saved(["A1"], "g-1", "interrupted", url="u", name="n", path="p", received=5, total=9)
        r = self.d.records["g-1"]

        def now():
            return [r[k] for k in ("url", "name", "path", "received", "total", "state")]
        self.assertEqual(now(), ["u", "n", "p", 5, 9, "inProgress"])
        self.d.saved(["A1"], "g-1", None, url="", name=7, path=None, received=-1, total="9")
        self.assertEqual(now(), ["u", "n", "p", 5, 9, "inProgress"])
        self.d.saved(["A1"], "g-1", received=0, total=0)
        self.assertEqual(now(), ["u", "n", "p", 0, 0, "inProgress"])
        self.d.page_event("A1", BEGIN, {"guid": "g-1"})
        self.assertEqual((now(), r["frame"]), (["", "n", "p", 0, 0, "inProgress"], "A1"), "the page names no file: the name stays")
        self.d.saved(["A1"], "g-1", "canceled")
        self.assertEqual((r["state"], self.lines), ("canceled", []))

    def test_what_a_client_may_ask_for(self):
        here = os.path.abspath(self.folder)
        for kind in ("deny", "allow", "allowAndName", "default"):
            self.assertEqual(cd.behavior({"behavior": kind, "downloadPath": here, "eventsEnabled": 1}), {"behavior": kind, "folder": here, "events": True})
        self.assertEqual(cd.behavior({"behavior": "allow"}), {"behavior": "allow", "folder": None, "events": False})
        for p in ({}, {"behavior": "Allow"}, {"behavior": "allow", "downloadPath": "a/b"}, {"behavior": "allow", "downloadPath": ""},
                  {"behavior": "allow", "downloadPath": 5}):
            self.assertIsNone(cd.behavior(p), p)


if __name__ == "__main__":
    unittest.main()
