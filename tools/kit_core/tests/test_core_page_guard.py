"""kit_core/page_guard.py: the commands a page gets before it is left and while it draws in the background, over a made-up page.
Run: python3 -I -m unittest discover -s tools/kit_core/tests -p 'test_core_page_guard.py'"""
import asyncio
import os
import sys
import unittest

sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")))
from kit_core import page_guard as pg  # noqa: E402

SCRIPT = "/*mark*/window.onbeforeunload = null; addEventListener('beforeunload', e => e.stopImmediatePropagation(), true); 0"
EVALUATE, CALL = "Runtime.evaluate", "Runtime.callFunctionOn"


class NotThere(Exception):
    pass


class Page:
    """A page: what it was sent, and the listeners its window has. `answers`: method -> an answer, an exception, or "hangs"."""

    def __init__(self, *listeners):
        self.sent, self.listeners, self.answers, self.connects, self.used = [], list(listeners), {}, [], False

    async def connect(self, tab):
        self.connects.append(tab)
        if isinstance(self.answers.get("connect"), Exception):
            raise self.answers["connect"]
        return {"tab": tab}

    async def command(self, tab, method, params):
        self.sent.append((tab, method, params))
        await asyncio.sleep(0)
        a = self.answers.get(method)
        if a == "hangs":
            await asyncio.sleep(1000)
        if isinstance(a, Exception):
            raise a
        if a is not None:
            return a
        if method == EVALUATE:
            return {"result": {"objectId": "w"}} if "objectGroup" in params else {"result": {"value": 0}}
        return {"listeners": self.listeners} if method == "DOMDebugger.getEventListeners" else {}

    async def in_use(self, tab):
        return self.used

    def guard(self, limit=5):
        return pg.LeaveGuard(self.connect, self.command, self.in_use, NotThere, "mark", "the group", limit)


def removed(handler, capture):
    return (1, CALL, {"objectId": "w", "functionDeclaration": "function (h, c) { this.removeEventListener('beforeunload', h, c) }",
                      "arguments": [{"objectId": handler}, {"value": capture}]})


BEFORE = [(1, EVALUATE, {"expression": "window", "objectGroup": "the group"}), (1, "DOMDebugger.getEventListeners", {"objectId": "w"})]
AFTER = [(1, EVALUATE, {"expression": SCRIPT, "returnByValue": True}), (1, "Runtime.releaseObjectGroup", {"objectGroup": "the group"})]
PUT_IN = [(1, "Page.enable", {}), (1, "Page.addScriptToEvaluateOnNewDocument", {"source": SCRIPT})]


class LeaveGuard(unittest.IsolatedAsyncioTestCase):
    async def test_the_first_attachment_puts_the_guard_in_and_the_next_one_does_not(self):
        p = Page()
        g = p.guard()
        self.assertEqual(await g.attach(1), {"tab": 1})
        self.assertEqual((p.sent, g.guarded), (PUT_IN + BEFORE + AFTER, {1}))
        self.assertEqual(await g.attach(1), {"tab": 1})
        self.assertEqual((len(p.sent), p.connects), (6, [1, 1]), "the debugger is asked again, the page is not")
        g.forget(1)
        g.forget(7)
        await g.attach(1)
        self.assertEqual(len(p.sent), 12)

    async def test_the_handlers_of_the_document_go(self):
        p = Page({"type": "beforeunload", "useCapture": True, "handler": {"objectId": "h1"}}, {"type": "click", "handler": {"objectId": "h2"}},
                 {"type": "beforeunload", "useCapture": False, "handler": {"objectId": "h3"}, "originalHandler": {"objectId": "h4"}},
                 {"type": "beforeunload", "handler": {"objectId": "h5"}})
        g = p.guard()
        g.guarded.add(1)
        await g.silence(1)
        self.assertEqual(p.sent, BEFORE + [removed("h1", True), removed("h4", False), removed("h5", False)] + AFTER)
        self.assertEqual(p.connects, [1])

    async def test_a_page_the_person_uses_keeps_its_question(self):
        p = Page()
        p.used = True
        await p.guard().silence(1)
        self.assertEqual((p.sent, p.connects), ([], []))

    async def test_a_page_that_takes_no_guard_is_attached_and_asked_again_next_time(self):
        for refusal in (RuntimeError("no"), NotThere(), KeyError("result"), TypeError("no"), asyncio.TimeoutError()):
            for method in ("Page.enable", "Page.addScriptToEvaluateOnNewDocument", "DOMDebugger.getEventListeners", "Runtime.releaseObjectGroup"):
                with self.subTest(refusal=refusal, method=method):
                    p = Page()
                    p.answers[method] = refusal
                    g = p.guard()
                    self.assertEqual((await g.attach(1), g.guarded), ({"tab": 1}, set()))
                    await g.silence(1)
                    p.answers.clear()
                    await g.attach(1)
                    self.assertEqual(g.guarded, {1})

    async def test_other_faults_are_not_hidden(self):
        p = Page()
        p.answers["Page.enable"] = ZeroDivisionError()
        with self.assertRaises(ZeroDivisionError):
            await p.guard().attach(1)
        with self.assertRaises(ZeroDivisionError):
            await p.guard().silence(1)

    async def test_a_debugger_that_does_not_attach(self):
        for refusal in (RuntimeError("no"), NotThere()):
            p = Page()
            p.answers["connect"] = refusal
            g = p.guard()
            with self.assertRaises(type(refusal)):
                await g.attach(1)
            self.assertEqual((g.guarded, p.sent), (set(), []))
            await g.silence(1)   # the page is left anyway
            self.assertEqual(p.sent, [])

    async def test_a_page_that_hangs_gets_its_limit_and_no_more(self):
        clock = asyncio.get_running_loop().time
        for method, guarded, rounds in (("Page.enable", False, 1), (EVALUATE, False, 2), (EVALUATE, True, 1)):
            p = Page()
            p.answers[method] = "hangs"
            g = p.guard(limit=0.1)
            if guarded:
                g.guarded.add(1)
            start = clock()
            await asyncio.wait_for(g.silence(1) if rounds == 2 or guarded else g.attach(1), 60)
            self.assertGreaterEqual(clock() - start, 0.09 * rounds)
        self.assertEqual(Page().guard().limit, 5)
        self.assertEqual(pg.LeaveGuard(None, None, None, NotThere, "", "").limit, 5)

    async def test_two_at_once_put_it_in_once(self):
        p = Page()
        g = p.guard()
        await asyncio.gather(g.attach(1), g.attach(1))
        self.assertEqual(sum(m == "Page.enable" for _, m, _ in p.sent), 1)

    async def test_evaluate(self):
        p = Page()
        g = p.guard()
        for answer, want in (({"result": {"type": "number", "value": 3}}, 3), ({"result": {"type": "undefined"}}, None), ({"result": None}, None)):
            p.answers[EVALUATE] = answer
            self.assertEqual(await g.evaluate(1, "1 + 2"), want)
        self.assertEqual(p.sent[0], (1, EVALUATE, {"expression": "1 + 2", "returnByValue": True}))
        p.answers[EVALUATE] = {"result": {"value": 3}, "exceptionDetails": {"text": "x"}}
        with self.assertRaisesRegex(RuntimeError, "^evaluation failed$"):
            await g.evaluate(1, "throw 1")

    def test_commands_that_leave(self):
        self.assertEqual(pg.LEAVING, ("Page.reload", "Page.navigateToHistoryEntry", "Page.close"))


CAST = {"format": "jpeg", "quality": 1, "maxWidth": 64, "maxHeight": 64, "everyNthFrame": 30}
FOCUS, ENABLE, START, STOP = ("Emulation.setFocusEmulationEnabled", {"enabled": True}), ("Page.enable", {}), ("Page.startScreencast", CAST), ("Page.stopScreencast", {})


class Rendering(unittest.TestCase):
    def setUp(self):
        self.sent, self.seen = [], []
        self.r = pg.Rendering(self.send)

    def send(self, tab, method, params):
        self.sent.append((tab, (method, params)))
        self.seen.append(set(self.r.kept))

    def take(self):
        out, self.sent = self.sent, []
        return out

    def test_a_tab_is_kept_drawing(self):
        self.r.start(1)
        self.assertEqual(self.take(), [(1, FOCUS), (1, ENABLE), (1, START)])
        self.r.start(1)
        self.assertEqual(self.take(), [(1, FOCUS), (1, ENABLE), (1, START)])
        self.assertEqual(self.seen, [set(), set(), {1}, {1}, {1}, {1}])
        for method, tab, own in (("Page.screencastFrame", 1, True), ("Page.screencastVisibilityChanged", 1, True), ("Page.frameNavigated", 1, False),
                                 ("Page.screencastFrame", 2, False)):
            self.assertIs(self.r.own_event(tab, method), own, (method, tab))

    def test_a_client_records_a_tab_that_is_kept_drawing(self):
        self.r.start(1)
        self.take()
        self.r.client_starts(1)
        self.assertEqual(self.take(), [(1, STOP)])
        self.assertIs(self.r.own_event(1, "Page.screencastFrame"), False)
        self.r.client_starts(1)
        self.assertEqual(self.take(), [], "there is none of this side to stop")
        self.assertIs(self.r.client_stops(1), True)
        self.assertEqual(self.take(), [], "the client's command goes first")
        self.r.resume(1)
        self.assertEqual(self.take(), [(1, START)])
        self.assertIs(self.r.own_event(1, "Page.screencastFrame"), True)

    def test_a_client_that_recorded_first_keeps_its_screencast(self):
        self.r.client_starts(1)
        self.assertEqual((self.take(), self.r.clients), ([], {1}))
        self.r.start(1)
        self.assertEqual(self.take(), [(1, FOCUS), (1, ENABLE)])
        self.assertIs(self.r.client_stops(1), True, "drawing was asked for meanwhile")

    def test_a_tab_nobody_wanted_drawn(self):
        self.r.client_starts(1)
        self.assertIs(self.r.client_stops(1), False)
        self.assertIs(self.r.client_stops(2), False)
        self.assertEqual((self.take(), self.r.clients, self.r.kept), ([], set(), set()))

    def test_forget(self):
        for tab in (1, 2):
            self.r.start(tab)
            self.r.client_starts(tab)
        self.r.forget(1)
        self.r.forget(9)
        self.assertEqual((self.r.kept, self.r.clients), ({2}, {2}))


if __name__ == "__main__":
    unittest.main()
