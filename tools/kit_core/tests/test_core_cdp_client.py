"""kit_core/cdp_client.py against made-up files, sockets, answers and a made-up Playwright; no browser and no waiting.
Run: python3 -I -m unittest discover -s tools/kit_core/tests -p 'test_core_cdp_client.py'"""
import contextlib
import json
import os
import socket
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")))
from kit_core import cdp_client as cdp  # noqa: E402


class Service(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path, self.sockets, self.waits, self.starts = os.path.join(d.name, "helper.json"), [], [], []
        self.refuse = 0   # so many connections fail first
        for name, new in (("socket.create_connection", self.connect), ("time.sleep", self.waits.append)):
            p = mock.patch.object(cdp.socket if name.startswith("socket") else cdp.time, name.split(".")[1], new)
            p.start()
            self.addCleanup(p.stop)

    def connect(self, *a, **k):
        s = mock.Mock(asked=(a, k))
        self.sockets.append(s)
        if len(self.sockets) <= self.refuse:
            raise ConnectionRefusedError("nobody")
        return s

    def write(self, text):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(text if isinstance(text, str) else json.dumps(text, ensure_ascii=False))   # the letters themselves, as another writer may leave them

    def test_a_service_that_answers_is_asked_once_and_not_started(self):
        self.write({"port": "4711", "token": "\u015f"})
        self.assertEqual(cdp.service(self.path, "token", lambda: self.starts.append(1)), (4711, "\u015f"))
        self.assertEqual((self.starts, self.waits, len(self.sockets)), ([], [], 1))
        self.assertEqual(self.sockets[0].asked, ((("127.0.0.1", 4711),), {"timeout": 3}))
        self.sockets[0].close.assert_called_once_with()

    def test_what_is_no_answer(self):
        self.assertIsNone(cdp.service(self.path, "token"), "no file")
        for text in ("{", {"token": "t"}, {"port": "x", "token": "t"}, {"port": 1}):
            self.write(text)
            self.assertIsNone(cdp.service(self.path, "token"), text)
        self.write({"port": 1, "token": "t"})
        self.refuse = 99
        self.assertIsNone(cdp.service(self.path, "token"), "nothing listens")
        self.assertEqual(self.waits, [], "without start there is one try")

    def test_a_port_of_another_process_is_no_answer(self):
        self.write({"port": "4711", "token": "t", "pid": 7})
        for listener, answer in ((7, (4711, "t", 7)), (None, (4711, "t", 7)), (8, None), (0, None)):
            self.starts.clear()
            self.sockets.clear()
            with mock.patch.object(cdp.local_process, "listener_pid", return_value=listener) as asked:
                self.assertEqual(cdp.service(self.path, "token", lambda: self.starts.append(1), pid="pid"), answer, listener)
                asked.assert_called_with(4711)
                self.assertEqual((self.starts, len(self.sockets)), (([], 1) if answer else ([1], 0)), "nobody else is asked")
                asked.reset_mock()
                self.assertEqual(cdp.service(self.path, "token"), (4711, "t"))
                asked.assert_not_called()
        self.write({"port": 1, "token": "t"})
        self.assertIsNone(cdp.service(self.path, "token", pid="pid"), "the file does not name its process")

    def test_it_is_started_once_and_asked_again_until_it_answers(self):
        self.write({"port": 1, "token": "t"})
        self.refuse = 3
        self.assertEqual(cdp.service(self.path, "token", lambda: self.starts.append(len(self.sockets)), tries=9, pause=0.25), (1, "t"))
        self.assertEqual((self.starts, self.waits, len(self.sockets)), ([1], [0.25] * 3, 4))

    def test_it_gives_up_after_the_last_try_without_another_wait(self):
        self.write({"port": 1, "token": "t"})
        self.refuse = 99
        self.assertIsNone(cdp.service(self.path, "token", lambda: self.starts.append(1)))
        self.assertEqual((self.starts, self.waits, len(self.sockets)), ([1], [1.5], 2), "the defaults: two tries")
        self.assertIsNone(cdp.service(self.path, "token", lambda: self.starts.append(1), tries=1))
        self.assertEqual((self.starts, self.waits, len(self.sockets)), ([1], [1.5], 3), "one try: no start that nobody waits for")

    def test_a_start_that_is_not_possible_is_no_error_but_any_other_failure_is(self):
        self.assertIsNone(cdp.service(self.path, "token", mock.Mock(side_effect=FileNotFoundError("no such program"))))
        self.assertEqual(self.waits, [1.5])
        with self.assertRaises(ZeroDivisionError):
            cdp.service(self.path, "token", lambda: 1 / 0)


class Wire:
    def __init__(self, *answers):
        self.answers, self.sent, self.closed, self.limits, self.slow = list(answers), [], 0, [], False

    def send(self, text):
        self.sent.append(json.loads(text))
        self.limits.append("sent")
        if self.slow:
            raise socket.timeout("timed out")

    @contextlib.contextmanager
    def one_limit(self):
        self.limits.append(len(self.answers))
        try:
            yield
        finally:
            self.limits.append(len(self.answers))

    def recv(self):
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return json.dumps(a)

    def close(self):
        self.closed += 1


class Commands(unittest.TestCase):
    def test_each_command_gets_the_answer_with_its_own_id(self):
        w = Wire({"method": "Target.targetCreated", "params": {}}, {"id": 7, "result": {"late": 1}}, {"id": 1, "result": {"a": 1}}, {"id": 1, "result": {"old": 1}}, {"id": 2})
        c = cdp.Client(w)
        self.assertEqual(c.call("Target.createTarget", url="about:blank", method="GET"), {"a": 1})
        self.assertEqual(c.call("Browser.getVersion"), {})
        self.assertEqual(w.sent, [{"id": 1, "method": "Target.createTarget", "params": {"url": "about:blank", "method": "GET"}},
                                  {"id": 2, "method": "Browser.getVersion", "params": {}}])
        self.assertEqual((c.i, w.answers, w.closed), (2, [], 0))
        self.assertEqual(w.limits, [5, "sent", 2, 2, "sent", 0], "one limit for each call, the command is sent inside it")
        c.close()
        self.assertEqual(w.closed, 1)

    def test_an_error_and_a_silence_raise_what_the_layer_says(self):
        class Mine(cdp.Client):
            def silent(self):
                return KeyError("silent")

            def failed(self, message):
                return KeyError(message)

        for kind, silent, failed in ((Mine, KeyError, KeyError), (cdp.Client, TimeoutError, RuntimeError)):
            with self.assertRaisesRegex(silent, "silent|did not answer in time$"):
                kind(Wire(socket.timeout("timed out"))).call("A.b")
            w = Wire()
            w.slow = True
            with self.assertRaisesRegex(silent, "silent|did not answer in time$"):
                kind(w).call("A.b")
            with self.assertRaisesRegex(failed, "no such tab"):
                kind(Wire({"id": 1, "error": {"message": "no such tab"}})).call("A.b")
            with self.assertRaisesRegex(failed, r"\?"):
                kind(Wire({"id": 1, "error": {}})).call("A.b")
        with self.assertRaises(ConnectionResetError):
            cdp.Client(Wire(ConnectionResetError("gone"))).call("A.b")


class Page(unittest.TestCase):
    def setUp(self):
        self.log = []
        self.tab, self.new = mock.Mock(), mock.Mock()
        self.context = mock.Mock(pages=[self.tab])
        self.context.new_page.return_value = self.new
        self.browser = mock.Mock(contexts=[self.context, mock.Mock()])
        self.browser.is_connected.return_value = True
        self.chromium = mock.Mock()
        self.chromium.connect_over_cdp.return_value = self.browser
        for name, p in (("tab", self.tab), ("new", self.new)):
            p.close.side_effect = lambda name=name: self.log.append("close " + name)
            p.wait_for_load_state.side_effect = lambda name=name: self.log.append("load " + name)

    @contextlib.contextmanager
    def playwright(self):
        self.log.append("start")
        try:
            yield mock.Mock(chromium=self.chromium)
        finally:
            self.log.append("end")

    def address(self):
        self.log.append("address")
        return "ws://127.0.0.1:1/", {"X-Key": "k"}

    def page(self, target=None, **k):
        return cdp.page(self.playwright, self.address, 7, target, give_back=lambda t: self.log.append("back %s" % t),
                        kept=lambda t: self.log.append("kept %s" % t), **k)

    def test_the_tab_of_the_job_is_loaded_yielded_and_closed(self):
        with self.page("T1") as p:
            self.assertIs(p, self.tab)
            self.log.append("work")
        self.assertEqual(self.log, ["address", "start", "load tab", "work", "close tab", "end"])
        self.chromium.connect_over_cdp.assert_called_once_with("ws://127.0.0.1:1/", headers={"X-Key": "k"}, timeout=7000)
        self.context.new_page.assert_not_called()

    def test_without_a_target_a_new_page_is_opened_whatever_else_is_open(self):
        self.context.pages = [mock.Mock(), mock.Mock()]
        self.browser.is_connected.return_value = False
        with self.page() as p:
            self.assertIs(p, self.new)
        self.assertEqual(self.log, ["address", "start", "close new", "end"], "no tab of a job: nothing is waited for, kept or given back")

    def test_an_error_of_the_job_comes_through_and_the_page_is_closed(self):
        with self.assertRaises(ZeroDivisionError), self.page("T1"):
            1 / 0
        self.assertEqual(self.log[-2:], ["close tab", "end"])
        self.tab.wait_for_load_state.side_effect = KeyError("load")
        with self.assertRaises(KeyError), self.page("T1"):
            self.fail("not loaded")
        self.assertEqual(self.log[-3:], ["start", "close tab", "end"], "closed, so not given back a second time")

    def test_a_tab_the_other_side_may_still_hold_is_reported(self):
        self.browser.is_connected.return_value = False
        with self.page("T1"):
            pass
        self.assertEqual(self.log[-3:], ["close tab", "kept T1", "end"])
        self.browser.is_connected.return_value = True
        self.tab.close.side_effect = KeyError("close")
        with self.page("T2"):
            pass
        self.assertEqual(self.log[-3:], ["load tab", "kept T2", "end"])
        with cdp.page(self.playwright, self.address, 7, "T3"):
            pass
        self.assertEqual(self.log[-2:], ["load tab", "end"], "nobody asked to hear of it")

    def test_whether_the_connection_lives_is_asked_after_the_close(self):
        self.tab.close.side_effect = lambda: setattr(self.browser.is_connected, "return_value", False)
        with self.page("T1"):
            pass
        self.assertEqual(self.log[-2:], ["kept T1", "end"])

    def test_a_tab_that_never_became_a_page_is_given_back_once(self):
        def refuse(**k):
            with self.assertRaises(Exception) as e, self.page("T1", **k):
                self.fail("no page")
            self.assertEqual(self.log[-1], "back T1")
            self.assertEqual(self.log.count("back T1"), 1)
            self.log.clear()
            return e.exception
        for pages in ([], [self.tab, self.new]):
            self.context.pages = pages
            self.assertRegex(str(refuse()), "^The tab opened for this script was not found")
        self.browser.contexts = []
        e = refuse()
        self.assertIsInstance(e, RuntimeError)
        self.assertRegex(str(e), "no default context")
        mine = KeyError("mine")
        self.assertIs(refuse(no_context=mine), mine)
        self.chromium.connect_over_cdp.side_effect = KeyError("connect")
        self.assertIsInstance(refuse(), KeyError)
        with mock.patch.object(self, "address", side_effect=ValueError("gone")):
            self.assertIsInstance(refuse(), ValueError)

    def test_a_failure_while_giving_back_does_not_hide_the_first_one(self):
        self.browser.contexts = []
        kept = []
        for k in ({"give_back": mock.Mock(side_effect=KeyError("back")), "kept": kept.append}, {"kept": kept.append}, {}):
            with self.assertRaisesRegex(RuntimeError, "no default context"), cdp.page(self.playwright, self.address, 7, "T1", **k):
                self.fail("no page")
        self.assertEqual(kept, ["T1"], "only the tab that could not be given back")
        with self.assertRaisesRegex(RuntimeError, "no default context"), self.page():
            self.fail("no page")
        self.assertNotIn("back", " ".join(self.log), "no target: nothing to give back")


if __name__ == "__main__":
    unittest.main()
