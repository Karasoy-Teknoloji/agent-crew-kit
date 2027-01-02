"""kit_core/ws_entry.py: every way a connection gets through or does not, over made-up streams, and once over a real loopback connection.
Run: python3 -I -m unittest discover -s tools/kit_core/tests -p 'test_core_ws_entry.py'"""
import asyncio
import json
import os
import sys
import threading
import unittest

sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")))
from kit_core import local_ws, ws_entry as we  # noqa: E402

KEY = "a key both sides hold"
FORBIDDEN = b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
OTHER_WORDS = {"kind": "k", "hello": "h", "proof": "p", "accepted": "a", "ready": "r", "client": "left", "server": "right"}


class Writer:
    """What was written, and whether the connection was closed; `events` keeps the order."""

    def __init__(self, broken=False):
        self.data, self.closed, self.broken, self.events = b"", False, broken, []

    def write(self, data):
        if self.closed:
            raise AssertionError("written after the close")
        self.data += data
        self.events.append("write")

    async def drain(self):
        self.events.append("drain")
        if self.broken:
            raise ConnectionResetError("gone")

    def close(self):
        self.closed = True
        self.events.append("close")

    def messages(self):
        """The JSON messages in `data`."""
        async def go():
            r, out = asyncio.StreamReader(), []
            r.feed_data(self.data)
            r.feed_eof()
            try:
                async for m in local_ws.messages(r, None, False):
                    out.append(json.loads(m))
            except asyncio.IncompleteReadError:
                return out
        return asyncio.run(go())


def ask(head, eof=False, limit=10, size=2 ** 16, writer=None):
    """(what request() returns, the writer)."""
    async def go():
        r, w = asyncio.StreamReader(limit=size), writer or Writer()
        r.feed_data(head)
        if eof:
            r.feed_eof()
        return await we.request(r, w, limit), w
    return asyncio.run(go())


class Request(unittest.TestCase):
    def test_the_target_and_the_headers(self):
        got, w = ask(b"GET /a%20b?x=1&y=2 HTTP/1.1\r\nHost: 127.0.0.1:1\r\nSEC-WebSocket-KEY :  k==  \r\nX-A: 1\r\nno header\r\nx-a:2: 3\r\n\r\nrest")
        self.assertEqual(got, ("/a%20b?x=1&y=2", {"host": "127.0.0.1:1", "sec-websocket-key": "k==", "x-a": "2: 3"}))
        self.assertEqual((w.data, w.closed), (b"", False), "nothing is answered yet")

    def test_another_request_is_refused(self):
        for head in (b"GET / HTTP/1.1\r\n\r\n", b"GET / HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\n\r\n"):
            got, w = ask(head)
            self.assertEqual((got, w.data, w.events), (None, FORBIDDEN, ["write", "drain", "close"]))

    def test_what_is_no_request_is_closed_without_an_answer(self):
        k = b"Sec-WebSocket-Key: k\r\n\r\n"
        for name, head, more in (("first line", b"GET /\r\n" + k, {}), ("empty line", b"\r\n\r\n", {}), ("cut", b"GET / HTTP/1.1\r\n", {"eof": True}),
                                 ("slow", b"GET / HTTP/1.1\r\n", {"limit": 0.01}), ("long", b"GET / HTTP/1.1\r\nX: " + b"x" * 50 + b"\r\n" + k, {"size": 20})):
            got, w = ask(head, **more)
            self.assertEqual((got, w.data, w.events), (None, b"", ["close"]), name)

    def test_without_a_limit_the_head_has_ten_seconds(self):
        async def go():
            loop, w = asyncio.get_running_loop(), Writer()
            real, ahead, seen = loop.time, [0], []
            loop.time = lambda: real() + ahead[0]   # the clock of the loop is moved forward by hand
            waiting = asyncio.create_task(we.request(asyncio.StreamReader(), w))
            for seconds in (0, 9, 11):
                ahead[0] = seconds
                await asyncio.sleep(0.05)
                seen.append((waiting.done(), w.events[:]))
            return seen
        self.assertEqual(asyncio.run(go()), [(False, []), (False, []), (True, ["close"])])

    def test_a_connection_that_died_is_closed_too(self):
        got, w = ask(b"GET / HTTP/1.1\r\n\r\n", writer=Writer(broken=True))
        self.assertEqual((got, w.closed), (None, True))

    def test_the_answer_to_an_accepted_one(self):
        w = Writer()
        we.accept(w, ask(b"GET / HTTP/1.1\r\nSec-WebSocket-Key: k==\r\n\r\n")[0][1])
        self.assertEqual(w.data, b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                                 b"Sec-WebSocket-Accept: " + local_ws.accept_key("k==").encode() + b"\r\n\r\n")
        self.assertFalse(w.closed)


def handshake(*answers, words=None, limit=10, end=False):
    """(result, writer, how often wrong() was called). Each answer: bytes, or a function of the server's messages so far -> a message (dict) or bytes."""
    async def go():
        r, w, wrong = asyncio.StreamReader(), Writer(), []

        async def client():
            for n, a in enumerate(answers):
                while w.data.count(b'"') == 0 or len(w.events) <= n and not w.closed:
                    await asyncio.sleep(0)
                if w.closed:
                    return
                if callable(a):
                    a = a(json.loads(w.data[2:].split(b"\x81")[0]))
                r.feed_data(a if isinstance(a, bytes) else local_ws.frame(json.dumps(a).encode(), masked=True))
            if end:
                r.feed_eof()

        def refused():
            wrong.append(w.closed)
        more = {"words": words} if words else {}
        result, _ = await asyncio.gather(we.prove(r, w, KEY, wrong=refused, limit=limit, **more), client())
        return result, w, wrong
    return asyncio.run(go())


def good(**changes):
    return lambda hello: {"type": "proof", "proof": we.proof(KEY, "client", hello["nonce"]), "nonce": "n" * 32, "agent": "x/1", **changes}


READY = {"type": "ready"}


class Prove(unittest.TestCase):
    def test_the_proof_is_this_hmac(self):
        self.assertEqual(we.proof("key", "client", "The quick brown fox"), "f5b78f6fb04e16915f1819a2f1a0020e17d50a59fa870ad679d6c5f324a0d24e")
        self.assertNotEqual(we.proof(KEY, "client", "n"), we.proof(KEY, "server", "n"))

    def test_both_sides_show_the_key(self):
        result, w, wrong = handshake(good(), READY)
        hello, accepted = w.messages()
        self.assertEqual((sorted(hello), hello["type"], len(hello["nonce"])), (["nonce", "type"], "hello", 64))
        self.assertEqual(accepted, {"type": "accepted", "proof": we.proof(KEY, "server", "n" * 32)})
        self.assertEqual(result, good()(hello), "the client's own words about itself come with it")
        self.assertEqual((wrong, w.closed), ([], False))
        self.assertNotIn(KEY.encode(), w.data)
        self.assertNotEqual(handshake(good(), READY)[1].messages()[0]["nonce"], hello["nonce"], "a new nonce for each connection")

    def test_the_words_of_a_side(self):
        result, w, _ = handshake(lambda h: {"k": "p", "p": we.proof(KEY, "left", h["nonce"]), "nonce": "m" * 40}, {"k": "r"}, words=OTHER_WORDS)
        hello, accepted = w.messages()
        self.assertEqual((hello["k"], accepted), ("h", {"k": "a", "p": we.proof(KEY, "right", "m" * 40)}))
        self.assertEqual(result["nonce"], "m" * 40)

    def test_a_wrong_proof(self):
        for name, answer in (("another key", lambda h: dict(good()(h), proof=we.proof("other", "client", h["nonce"]))),
                             ("the other side's", lambda h: dict(good()(h), proof=we.proof(KEY, "server", h["nonce"]))),
                             ("another nonce", good(proof=we.proof(KEY, "client", "n" * 64))), ("empty", good(proof="")), ("none", good(proof=None)),
                             ("no field", {"type": "proof", "nonce": "n" * 32}), ("another kind", good(type="ready")), ("no kind", good(type=None)),
                             ("a short nonce", good(nonce="n" * 31)), ("no nonce", good(nonce=None)), ("a list of 32", good(nonce=["n"] * 32))):
            result, w, wrong = handshake(answer, READY)
            self.assertEqual((result, wrong, w.closed, len(w.messages())), (None, [False], True, 1), name)

    def test_an_answer_that_is_no_object(self):
        for value in ([], ["type"], 5, 1.5, "proof", True, None):
            message = local_ws.frame(json.dumps(value).encode(), masked=True)
            for before, want in (((), [False]), ((good(),), [])):
                with self.subTest(value=value, answer=len(before) + 1):
                    result, w, wrong = handshake(*before, message)
                    self.assertEqual((result, wrong, w.closed, len(w.messages())), (None, want, True, len(before) + 1))

    def test_a_client_that_leaves_or_says_nothing(self):
        bye = local_ws.frame(b"", local_ws.CLOSE, masked=True)
        for n, before in ((1, ()), (2, (good(),))):
            for name, answers, more in (("leaves", (bye,), {}), ("is cut off", (), {"end": True}), ("is silent", (), {"limit": 0.5}),
                                        ("sends no JSON", (local_ws.frame(b"{", masked=True),), {})):
                result, w, wrong = handshake(*before, *answers, **more)
                self.assertEqual((result, wrong, w.closed, len(w.messages())), (None, [], True, n), (name, n))

    def test_the_last_word_is_ready(self):
        for last in ({"type": "proof"}, {}):
            result, w, wrong = handshake(good(), last)
            self.assertEqual((result, wrong, w.closed), (None, [], True), last)

    def test_over_a_real_connection(self):
        got, ready, port = [], threading.Event(), []

        async def handle(r, w):
            target, headers = await we.request(r, w)
            we.accept(w, headers)
            got.append((target, await we.prove(r, w, KEY)))
            async for m in local_ws.messages(r, w, False):   # what comes after the handshake is still there
                got.append(m)
            w.close()
            done.set()

        async def serve():
            nonlocal done
            done = asyncio.Event()
            server = await asyncio.start_server(handle, "127.0.0.1", 0)
            port.append(server.sockets[0].getsockname()[1])
            ready.set()
            await asyncio.wait_for(done.wait(), 20)
            server.close()
        done = None
        t = threading.Thread(target=asyncio.run, args=(serve(),))
        t.start()
        self.assertTrue(ready.wait(10))
        c = local_ws.Client(port[0], "/door", {}, 10)
        mine = good()(json.loads(c.recv()))
        c.send(json.dumps(mine))
        self.assertEqual(json.loads(c.recv())["proof"], we.proof(KEY, "server", mine["nonce"]))
        c.send(json.dumps(READY))
        c.send("first")
        c.close()
        t.join(20)
        self.assertEqual(got, [("/door", mine), b"first"])


if __name__ == "__main__":
    unittest.main()
