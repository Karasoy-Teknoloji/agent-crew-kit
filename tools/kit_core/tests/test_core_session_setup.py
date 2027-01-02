"""kit_core/session_setup.py: what a session set up is remembered, moved to another tab and set up again, over a made-up browser.
Run: python3 -I -m unittest discover -s tools/kit_core/tests -p 'test_core_session_setup.py'"""
import asyncio
import os
import sys
import unittest

sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")))
from kit_core import session_setup as ss  # noqa: E402

ADD, REMOVE, FETCH = "Page.addScriptToEvaluateOnNewDocument", "Page.removeScriptToEvaluateOnNewDocument", "Fetch.enable"
CREATED, GONE = "Runtime.executionContextCreated", "Target.detachedFromTarget"


class Base(unittest.IsolatedAsyncioTestCase):
    """Tab 1 has the sessions a (client A) and b (client B), tab 2 none."""

    def setUp(self):
        self.sessions, self.children, self.owners = {"a": 1, "b": 1}, {}, {"a": "A", "b": "B", "a2": "A"}
        self.did, self.answers, self.recorded, self.number = [], {}, set(), 0
        self.s = ss.SessionSetup(self.sessions, self.children, self.owners.get, self.attach, self.command, self.event, self.recorded.__contains__, self.carry)

    async def attach(self, tab):
        self.did.append(("attach", tab))
        if "attach" in self.answers:
            self.answers["attach"]()

    async def command(self, tab, method, params):
        self.did.append((tab, method, params))
        a = self.answers.get(method, {})
        if isinstance(a, Exception):
            raise a
        return a(tab) if callable(a) else a

    async def event(self, method, params, session):
        self.did.append((session, method, params))

    def carry(self, old, new):
        self.did.append(("carry", old, new))

    def send(self, session, method, params=None, tab=1, script=None):
        """A command of a session as the connection handles it; script: the id the browser gives the script."""
        self.number += 1
        m = {"id": 70, "sessionId": session, "method": method, **({} if params is None else {"params": params})}
        out = self.s.client_command(m, session, tab, self.number)
        if script:
            self.s.answered(session, self.number, {"identifier": script})
        return out if out is not m else None

    def keys(self, session="a"):
        return [(v[0], v[1]) for v in self.s.records.get(session, {}).values()]

    def take(self):
        out = self.did[:]
        self.did.clear()
        return out


class Remembered(Base):
    def test_what_is_set_up_again(self):
        yes = ("Page.enable", "DOM.enable", "Network.setExtraHTTPHeaders", "Network.emulateNetworkConditions", "Network.overrideNetworkState", "Emulation.setDeviceMetricsOverride",
               "Runtime.addBinding", "Target.setAutoAttach", "Security.setIgnoreCertificateErrors", "Log.setX", "Page.setBypassCSP", "Tracing.start")
        no = ("Page.setDocumentContent", "Page.navigate", "DOM.setNodeValue", "Runtime.evaluate", "Page.enableX", "Page.reset", "", "Fetch.enable", "Fetch.disable", "Page.set", "XPage.setY")
        for method in yes + no:
            self.assertIsNone(self.send("a", method, {"x": 1}), method)
        self.assertEqual(self.keys(), [(m, {"x": 1}) for m in yes])
        self.assertEqual(self.keys("b"), [])

    def test_a_command_without_method_or_parameters(self):
        m = {"id": 1}
        self.assertIs(self.s.client_command(m, "a", 1, 1), m)
        self.send("a", "Page.enable")
        self.send("a", FETCH)
        self.assertEqual((self.keys(), self.s.fetch), ([("Page.enable", {})], {1: {}}))

    def test_the_last_one_counts_and_goes_to_the_end(self):
        for method, params in (("Emulation.setX", {"n": 1}), ("Page.enable", {}), ("Emulation.setX", {"n": 2})):
            self.send("a", method, params)
        self.assertEqual(self.keys(), [("Page.enable", {}), ("Emulation.setX", {"n": 2})])

    def test_several_that_add_stand_side_by_side(self):
        for name in ("x", "y", "x"):
            self.send("a", "Runtime.addBinding", {"name": name})
        self.assertEqual([p["name"] for _, p in self.keys()], ["x", "y", "x"])

    def test_what_takes_it_back(self):
        for on, off in (("Network.enable", "Network.disable"), ("Emulation.setGeolocationOverride", "Emulation.clearGeolocationOverride")):
            self.send("a", off)   # nothing there yet
            self.send("a", on)
            self.send("b", on)
            self.assertIs(self.s.has("a", on), True)
            self.assertIsNone(self.send("a", off))
            self.assertEqual((self.s.has("a", on), self.s.has("b", on)), (False, True), on)
        self.assertIs(self.s.has("nobody", "Page.enable"), False)

    def test_a_script_that_is_removed(self):
        self.send("a", ADD, {"source": "1"}, script="s1")
        self.send("a", ADD, {"source": "2"}, script="s2")
        self.send("a", ADD, {"source": "3"})   # no answer yet
        self.assertIsNone(self.send("a", REMOVE, {"identifier": "s9"}))
        self.assertIsNone(self.send("a", REMOVE))
        self.assertIsNone(self.send("b", REMOVE, {"identifier": "s1"}), "another session's script")
        self.assertEqual(self.send("a", REMOVE, {"identifier": "s1", "more": 1}), {"id": 70, "sessionId": "a", "method": REMOVE, "params": {"identifier": "s1", "more": 1}})
        self.assertEqual([p["source"] for _, p in self.keys()], ["2", "3"])
        self.s.answered("a", 99, {"identifier": "x"})
        self.s.answered("nobody", 1, {"identifier": "x"})

    def test_fetch_belongs_to_the_tab(self):
        params = {"patterns": []}
        self.send("a", FETCH, params)
        self.assertEqual(self.s.fetch, {1: params})
        self.assertIsNot(self.s.fetch[1], params)
        self.send("b", "Fetch.disable", {})
        self.assertEqual(self.s.fetch, {1: None})

    def test_forget_and_take_over(self):
        self.sessions.update(c=2, d=2)
        for s, t in (("a", 1), ("c", 2), ("x", 1)):   # x: a session that has ended
            self.send(s, "Runtime.enable", tab=t)
            self.send(s, FETCH, {"s": s}, tab=t)
        other = ss.SessionSetup({}, {}, None, None, None, None, None, None)
        other.take_over(self.s)
        self.assertEqual((list(other.records), list(other.fetch), other.contexts), (["a", "c", "x"], [1, 2], {}))
        self.s.forget(1)
        self.assertEqual((list(self.s.records), self.s.fetch, self.s.contexts), (["c"], {2: {"s": "c"}}, {2: {}}))
        self.s.forget(5)
        self.assertEqual(list(self.s.records), ["c"])


class Contexts(Base):
    def created(self, n, tab=1):
        self.s.page_event(tab, CREATED, {"context": {"id": n}})

    async def test_a_second_session_is_told_of_the_contexts(self):
        self.send("a", "Runtime.enable")
        self.assertEqual(self.s.contexts, {1: {}})
        for n in (1, 2, 3):
            self.created(n)
        self.created(8, tab=2)
        self.s.page_event(1, "Runtime.executionContextDestroyed", {"executionContextId": 2})
        self.s.page_event(1, "Runtime.executionContextDestroyed", {"executionContextId": 7})
        self.s.page_event(4, "Runtime.executionContextDestroyed", {"executionContextId": 7})
        self.s.page_event(1, "Page.loadEventFired", {})
        await self.s.tell_contexts("a")
        self.assertEqual(self.take(), [], "the browser tells the first one")
        self.send("b", "Runtime.enable")
        await self.s.tell_contexts("b")
        self.assertEqual(self.take(), [("b", CREATED, {"context": {"id": 1}}), ("b", CREATED, {"context": {"id": 3}})])
        await self.s.tell_contexts("b")
        self.send("b", "Runtime.enable")
        await self.s.tell_contexts("b")
        self.assertEqual(self.take(), [], "once")

    async def test_contexts_that_are_gone(self):
        self.send("a", "Runtime.enable")
        self.created(1)
        self.s.page_event(1, "Runtime.executionContextsCleared", {})
        self.assertEqual(self.s.contexts, {1: {}})
        self.created(2)
        self.send("b", "Runtime.enable")
        self.s.detached(1)
        self.s.detached(9)
        await self.s.tell_contexts("b")
        self.assertEqual((self.take(), self.s.contexts), ([], {}))
        self.created(3)
        self.send("a", "Runtime.disable")
        self.assertEqual(self.s.contexts, {})
        self.send("a", "Runtime.disable")   # once more, with nothing there
        self.assertEqual(self.s.contexts, {})

    async def test_an_event_without_a_context(self):
        self.s.page_event(1, CREATED, {})
        self.assertEqual(self.s.contexts, {1: {None: {}}})


class Move(Base):
    def setUp(self):
        super().setUp()
        del self.sessions["b"]
        self.sessions["a2"] = 1

    def test_movable(self):
        self.assertIs(self.s.movable("A", 1), True)
        self.assertIs(self.s.movable("B", 1), False)
        self.assertIs(self.s.movable("A", 2), False, "no session on it")
        self.recorded.add(1)
        self.assertIs(self.s.movable("A", 1), False)
        self.recorded.clear()
        self.send("a2", "Tracing.start")
        self.assertIs(self.s.movable("A", 1), False)
        self.send("a2", "Tracing.end")
        self.assertIs(self.s.movable("A", 1), False, "a session that recorded once stays")
        self.s.records.clear()
        self.assertIs(self.s.movable("A", 1), True)
        self.sessions["b"] = 1
        self.assertIs(self.s.movable("A", 1), False)

    async def test_the_setup_goes_first_and_the_sessions_after_it(self):
        self.send("a", "Page.enable")
        self.send("a", ADD, {"source": "1"}, script="s1")
        self.send("a", "Emulation.setX", {"n": 1})
        self.send("a2", "Runtime.enable")
        self.send("a", FETCH, {"p": 1})
        self.children.update(k1=1, k2=2, k3=1)
        self.answers.update({ADD: {"identifier": "new"}, "Emulation.setX": RuntimeError("refused")})
        await self.s.move("A", 1, 2)
        self.assertEqual(self.take(), [("attach", 2), (2, "Page.enable", {}), (2, ADD, {"source": "1"}), (2, "Emulation.setX", {"n": 1}), (2, "Runtime.enable", {}),
                                       (2, FETCH, {"p": 1}), ("carry", 1, 2), ("a", GONE, {"sessionId": "k1"}), ("a", GONE, {"sessionId": "k3"})])
        self.assertEqual((self.sessions, self.children, self.s.fetch[2]), ({"a": 2, "a2": 2}, {"k2": 2}, {"p": 1}))
        self.assertEqual(self.send("a", REMOVE, {"identifier": "s1"}, tab=2)["params"], {"identifier": "new"}, "the client knows the first id")

    async def test_a_script_the_new_tab_gives_no_id(self):
        self.send("a", ADD, {"source": "1"}, script="s1")
        self.answers[ADD] = None
        await self.s.move("A", 1, 2)
        self.assertEqual(self.send("a", REMOVE, {"identifier": "s1"}, tab=2)["params"], {"identifier": None})

    async def test_nothing_is_set_up_when_no_navigation_follows(self):
        self.send("a", "Page.enable")
        self.send("a", FETCH, {})
        await self.s.move("A", 1, 2, set_up=False)
        self.assertEqual((self.take(), self.sessions), ([("attach", 2)], {"a": 2, "a2": 2}))

    async def test_fetch_that_was_disabled_is_not_enabled(self):
        self.send("a", "Fetch.disable")
        await self.s.move("A", 1, 2)
        self.assertEqual((self.take(), self.s.fetch), ([("attach", 2), ("carry", 1, 2)], {1: None}))

    async def test_what_changed_meanwhile_stops_the_move(self):
        def joins():
            self.sessions["b"] = 1

        def a_second_one():
            self.sessions["a3"], self.owners["a3"] = 1, "A"

        def ends():
            self.sessions.clear()

        def records():
            self.recorded.add(1)
        for change in (joins, a_second_one, ends, records):
            with self.subTest(change=change.__name__):
                self.sessions.clear()
                self.sessions.update(a=1, a2=1)
                self.send("a", FETCH, {})

                def enabled(tab, change=change):
                    change()
                    return {}
                self.answers[FETCH] = enabled
                with self.assertRaisesRegex(RuntimeError, "somebody else attached"):
                    await self.s.move("A", 1, 2)
                self.assertNotIn(2, self.s.fetch)
                self.assertNotIn(2, self.sessions.values())

    async def test_a_tab_that_is_not_attached_or_refuses_fetch(self):
        def refuse():
            raise RuntimeError("no")
        self.answers["attach"] = refuse
        self.send("a", "Page.enable")
        with self.assertRaisesRegex(RuntimeError, "^no$"):
            await self.s.move("A", 1, 2)
        self.assertEqual(self.take(), [("attach", 2)])
        del self.answers["attach"]
        self.send("a", FETCH, {})
        self.answers[FETCH] = RuntimeError("no fetch")
        with self.assertRaisesRegex(RuntimeError, "no fetch"):
            await self.s.move("A", 1, 2)
        self.assertEqual((self.sessions, 2 in self.s.fetch), ({"a": 1, "a2": 1}, False))


class SetUpAgain(Base):
    TREE = {"frameTree": {"frame": {"id": "F", "url": "https://example.com/a", "urlFragment": "#x"}, "childFrames": [
        {"frame": {"id": "F1", "url": "u1"}, "childFrames": [{"frame": {"id": "F11", "url": "u11"}}]}, {"frame": {"id": "F2", "url": "u2"}}]}}

    async def test_the_clients_hear_of_the_document_and_get_their_setup(self):
        self.answers["Page.getFrameTree"] = self.TREE
        self.send("a", "Page.enable")
        self.send("a", ADD, {"source": "1", "worldName": "w"}, script="s1")
        self.send("b", "Runtime.enable")
        self.send("b", ADD, {"source": "2"}, script="s2")
        self.send("b", ADD, {"source": "3", "worldName": "w"}, script="s3")
        self.send("b", "Runtime.addBinding", {"worldName": "not a script"})
        self.send("b", FETCH, {"p": 1})
        self.children.update(k=1, other=2)
        self.assertEqual(await self.s.set_up_again(1), "https://example.com/a#x")
        frames = {f["id"]: f for f in ({"id": "F", "url": "https://example.com/a", "urlFragment": "#x"}, {"id": "F1", "url": "u1"}, {"id": "F2", "url": "u2"}, {"id": "F11", "url": "u11"})}
        navigated = [("a", "Page.frameNavigated", {"frame": f, "type": "Navigation"}) for f in frames.values()]
        attached = [("a", "Page.frameAttached", {"frameId": f, "parentFrameId": p}) for f, p in (("F1", "F"), ("F2", "F"), ("F11", "F1"))]
        want = [("attach", 1), (1, "Page.getFrameTree", {}), ("a", GONE, {"sessionId": "k"}), navigated[0], attached[0], navigated[1], attached[1], navigated[2], attached[2], navigated[3],
                ("b", "Runtime.executionContextsCleared", {}), (1, "Page.enable", {}), (1, ADD, {"source": "1", "worldName": "w"}), (1, "Runtime.enable", {}), (1, ADD, {"source": "2"}),
                (1, ADD, {"source": "3", "worldName": "w"}), (1, "Runtime.addBinding", {"worldName": "not a script"}), (1, FETCH, {"p": 1}), ("carry", 1, 1)]
        want += [(1, "Page.createIsolatedWorld", {"frameId": f, "worldName": "w", "grantUniveralAccess": True}) for f in frames]
        self.assertEqual(self.take(), want)
        self.assertEqual(self.children, {"other": 2})

    async def test_the_setup_comes_from_the_tab_the_sessions_left(self):
        self.answers["Page.getFrameTree"] = {"frameTree": {"frame": {"id": "F"}}}
        self.send("a", FETCH, {"p": 1})
        self.sessions.update(a=2, b=2)
        self.assertEqual(await self.s.set_up_again(2, 1), "")
        self.assertEqual(self.take(), [("attach", 2), (2, "Page.getFrameTree", {}), (2, FETCH, {"p": 1}), ("carry", 1, 2)])

    async def test_a_tab_without_sessions_or_frames(self):
        self.sessions.clear()
        self.children["k"] = 1
        for answer in ({}, {"frameTree": None}, {"frameTree": {}}):
            self.answers["Page.getFrameTree"] = answer
            self.assertEqual(await self.s.set_up_again(1), "")
        self.assertEqual([x for x in self.take() if x[0] is None], [(None, GONE, {"sessionId": "k"})])

    async def test_a_world_the_browser_refuses(self):
        self.answers.update({"Page.getFrameTree": self.TREE, "Page.createIsolatedWorld": RuntimeError("no")})
        self.send("a", ADD, {"source": "1", "worldName": "w"})
        await self.s.set_up_again(1)
        self.assertEqual(sum(x[1] == "Page.createIsolatedWorld" for x in self.take()), 4)

    async def test_a_page_that_does_not_answer(self):
        self.answers["Page.getFrameTree"] = asyncio.TimeoutError()
        self.children["k"] = 1
        with self.assertRaises(asyncio.TimeoutError):
            await self.s.set_up_again(1)
        self.assertEqual(self.children, {"k": 1})


if __name__ == "__main__":
    unittest.main()
