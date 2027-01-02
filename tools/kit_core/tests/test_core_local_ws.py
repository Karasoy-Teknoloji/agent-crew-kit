"""kit_core/local_ws.py: its server side and its client side against each other over a real loopback connection, and the bytes of the standard.
Run: python3 -I -m unittest discover -s tools/kit_core/tests -p 'test_core_local_ws.py'"""
import asyncio
import base64
import os
import socket
import sys
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")))
from kit_core import local_ws as ws  # noqa: E402


class Sink:
    def __init__(self):
        self.data = b""

    def write(self, data):
        self.data += data


def read_all(data, masked_reply=False):
    """(the messages in `data`, what was answered) of the server side."""
    async def go():
        r, w, out = asyncio.StreamReader(), Sink(), []
        r.feed_data(data)
        r.feed_eof()
        try:
            async for m in ws.messages(r, w, masked_reply):
                out.append(m)
        except asyncio.IncompleteReadError:
            out.append("cut")
        return out, w.data
    return asyncio.run(go())


class Bytes(unittest.TestCase):
    def test_the_handshake_answer_of_the_standard(self):
        self.assertEqual(ws.accept_key("dGhlIHNhbXBsZSBub25jZQ=="), "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")   # RFC 6455, section 1.3

    def test_the_frames_of_the_standard(self):
        self.assertEqual(ws.frame(b"Hello"), b"\x81\x05Hello")   # RFC 6455, section 5.7
        self.assertEqual(ws.mask(b"Hello", b"\x37\xfa\x21\x3d"), b"\x7f\x9f\x4d\x51\x58")
        self.assertEqual(ws.mask(b"", b"\1\2\3\4"), b"")
        for n, head in ((125, b"\x7d"), (126, b"\x7e\0\x7e"), (65535, b"\x7e\xff\xff"), (65536, b"\x7f\0\0\0\0\0\1\0\0")):
            self.assertEqual(ws.frame(b"x" * n, ws.BINARY), b"\x82" + head + b"x" * n, n)
            f = ws.frame(b"x" * n, masked=True)
            k = 1 + len(head)
            self.assertEqual(f[:k], b"\x81" + bytes([head[0] | 0x80]) + head[1:], n)
            self.assertEqual(ws.mask(f[k + 4:], f[k:k + 4]), b"x" * n, n)
        self.assertNotEqual(ws.frame(b"", masked=True)[2:], ws.frame(b"", masked=True)[2:], "a new mask for each frame")

    def test_what_the_server_side_reads(self):
        ping = ws.frame(b"p", ws.PING, masked=True)
        self.assertEqual(read_all(ws.frame(b"a", masked=True) + ws.frame(b"b", ws.BINARY)), ([b"a", b"b", "cut"], b""))
        self.assertEqual(read_all(b"\x01\x01a" + ping + b"\x00\x01b" + b"\x80\x01c"), ([b"abc", "cut"], b"\x8a\x01p"), "a ping between two parts")
        self.assertEqual(read_all(ws.frame(b"p", ws.PONG) + ws.frame(b"x", 0x3) + ws.frame(b"m")), ([b"m", "cut"], b""), "no message")
        self.assertEqual(read_all(ws.frame(b"", ws.CLOSE) + ws.frame(b"late")), ([], b""))
        self.assertEqual(read_all(b"\x91\x01a"), ([b"a", "cut"], b""), "an extension bit is not part of the kind")
        out, answer = read_all(ping, masked_reply=True)
        self.assertEqual((out, answer[:2], ws.mask(answer[6:], answer[2:6])), (["cut"], b"\x8a\x81", b"p"))


class Pair(unittest.TestCase):
    def serve(self, talk, answer=None):
        """Runs `talk(reader, writer)` for one connection after the handshake (or sends `answer` instead of both); returns the port."""
        ready, port, self.head = threading.Event(), [], []

        async def handle(r, w):
            head = (await r.readuntil(b"\r\n\r\n")).decode()
            self.head.append(head)
            fields = dict(x.split(": ", 1) for x in head.split("\r\n")[1:] if x)
            if answer is not None:
                w.write(answer)
            else:
                w.write(("HTTP/1.1 101 Switching Protocols\r\nSec-WebSocket-Accept: %s\r\n\r\n" % ws.accept_key(fields["Sec-WebSocket-Key"])).encode())
                await talk(r, w)
            await w.drain()
            w.close()
            done.set()

        async def main():
            nonlocal done
            done = asyncio.Event()
            server = await asyncio.start_server(handle, "127.0.0.1", 0)
            port.append(server.sockets[0].getsockname()[1])
            ready.set()
            await done.wait()
            server.close()
        done = None
        t = threading.Thread(target=lambda: asyncio.run(main()), daemon=True)
        t.start()
        self.addCleanup(t.join, 10)
        self.assertTrue(ready.wait(10))
        return port[0]

    def client(self, *a, kind=ws.Client, headers=None):
        c = kind(self.serve(*a), "/way?a=1", headers or {}, 10)
        self.addCleanup(c.s.close)
        return c

    def test_messages_of_every_length_come_back_whole(self):
        async def echo(r, w):
            async for m in ws.messages(r, w, masked_reply=False):
                w.write(ws.frame(m))
        c = self.client(echo, headers={"X-Key": "k"})
        port = c.s.getpeername()[1]
        for n in (0, 1, 125, 126, 65535, 65536, 200000):
            text = ("\u015f1\u20ac" * (n // 3 + 1))[:n]
            c.send(text)
            self.assertEqual(c.recv(), text, n)
        c.close()
        lines = self.head[0].split("\r\n")
        self.assertEqual((lines[0], lines[1]), ("GET /way?a=1 HTTP/1.1", "Host: 127.0.0.1:%d" % port))
        for line in ("Upgrade: websocket", "Connection: Upgrade", "Sec-WebSocket-Version: 13", "X-Key: k"):
            self.assertIn(line, lines)
        key = next(x for x in lines if x.startswith("Sec-WebSocket-Key: ")).split(": ")[1]
        self.assertEqual(len(base64.b64decode(key)), 16)

    def test_fragments_are_joined_and_pings_are_answered_on_the_client_side(self):
        got = []

        async def talk(r, w):
            w.write(b"\x01\x02he" + ws.frame(b"are you there", ws.PING) + ws.frame(b"?", ws.PONG) + b"\x80\x01y")
            got.append(await r.readexactly(2))
            key = await r.readexactly(4)
            got.append(ws.mask(await r.readexactly(13), key))
        c = self.client(talk)
        self.assertEqual(c.recv(), "hey")
        with self.assertRaisesRegex(ConnectionResetError, "closed$"):
            c.recv()
        self.assertEqual(got, [b"\x8a\x8d", b"are you there"])

    def test_a_refused_and_a_lost_connection_raise_what_the_layer_says(self):
        class Mine(ws.Client):
            def refused(self):
                return KeyError("refused")

            def lost(self):
                return KeyError("lost")

        async def bye(r, w):
            w.write(ws.frame(b"", ws.CLOSE) + ws.frame(b"late"))
        for answer in (b"HTTP/1.1 403 Forbidden\r\n\r\n", b"HTTP/1.1 200 OK\r\nX: a 101 b\r\n\r\n", b"", b"HTTP/1.1 101 Switching Protocols\r\n"):
            with self.assertRaisesRegex(KeyError, "refused"):
                Mine(self.serve(None, answer), "/", {}, 10)
            with self.assertRaisesRegex(ConnectionRefusedError, "WebSocket$"):
                ws.Client(self.serve(None, answer), "/", {}, 10)
        with self.assertRaisesRegex(KeyError, "lost"):
            self.client(bye, kind=Mine).recv()

    def test_what_came_with_the_handshake_answer_is_not_lost(self):
        c = self.client(None, b"HTTP/1.1 101 Switching Protocols\r\n\r\n" + ws.frame(b"early\r\n\r\nx") + b"\x91\x01a")
        self.assertEqual((c.recv(), c.recv()), ("early\r\n\r\nx", "a"))

    def test_close_says_so_and_a_closed_connection_is_no_error(self):
        got = []

        async def hear(r, w):
            got.append((await r.readexactly(2))[0])
        c = self.client(hear)
        c.close()
        c.close()
        self.doCleanups()
        self.assertEqual(got, [0x80 | ws.CLOSE])

    def test_the_socket_is_closed_after_close_and_after_a_refusal(self):
        for answer, refused in ((b"HTTP/1.1 101 S\r\n\r\n", False), (b"HTTP/1.1 403 F\r\n\r\n", True)):
            s = mock.Mock(recv=mock.Mock(return_value=answer))
            with mock.patch.object(ws.socket, "create_connection", return_value=s) as connect:
                if refused:
                    self.assertRaises(ConnectionRefusedError, ws.Client, 5, "/", {}, 7)
                else:
                    ws.Client(5, "/", {}, 7).close()
            connect.assert_called_once_with(("127.0.0.1", 5), timeout=7)
            s.close.assert_called_once_with()

    def test_one_limit_is_not_extended_by_what_comes_in_between(self):
        for kind in (ws.PING, ws.TEXT):
            clock, c = [100.0], ws.Client.__new__(ws.Client)
            c.s, c.buffer = mock.Mock(gettimeout=mock.Mock(return_value=5)), b""

            def recv(n, clock=clock, kind=kind):
                clock[0] += 2
                return ws.frame(b"x", kind)
            c.s.recv.side_effect = recv
            with mock.patch.object(ws.time, "monotonic", lambda clock=clock: clock[0]), self.subTest(kind=kind):
                with self.assertRaises(TimeoutError), c.one_limit():
                    for _ in range(9):
                        c.recv()
                self.assertEqual(c.s.recv.call_count, 3)
                waits = [5, 3, 1, 5] if kind == ws.TEXT else [5, 3, 3, 1, 1, 5]   # a ping: one wait for it, one for its pong
                self.assertEqual([x.args[0] for x in c.s.settimeout.call_args_list], waits, "what is left each time, then the limit again")
                self.assertIsNone(c.end)
        c.s.gettimeout.return_value = None
        c.s.recv.side_effect = [ws.frame(b"late")]
        with c.one_limit():
            self.assertEqual(c.recv(), "late", "without a limit there is no end")

    def test_what_is_sent_counts_in_the_limit_too(self):
        clock, c = [100.0], ws.Client.__new__(ws.Client)
        c.s, c.buffer = mock.Mock(gettimeout=lambda: 5), b""
        c.s.sendall.side_effect = lambda data: clock.__setitem__(0, clock[0] + 3)
        with mock.patch.object(ws.time, "monotonic", lambda: clock[0]):
            with self.assertRaises(TimeoutError), c.one_limit():
                for _ in range(9):
                    c.send("x")
            self.assertEqual((c.s.sendall.call_count, [x.args[0] for x in c.s.settimeout.call_args_list]), (2, [5, 2, 5]))
            c.s.settimeout.reset_mock()
            c.send("x")
            c.s.settimeout.assert_not_called()

    def test_nothing_is_sent_to_another_process_than_the_named_one(self):
        here, s = [7], mock.Mock(recv=mock.Mock(return_value=b"HTTP/1.1 101 S\r\n\r\n"))

        def connect(*a, **k):
            here[0] = after   # the port changes hands while the connection is made
            return s
        with mock.patch.object(ws.socket, "create_connection", connect), mock.patch.object(ws.local_process, "listener_pid", side_effect=lambda port: here[0]) as asked:
            for after in (8, 0):
                s.reset_mock()
                with self.assertRaises(ConnectionRefusedError):
                    ws.Client(5, "/", {"X-Key": "k"}, 7, owner=7)
                s.sendall.assert_not_called()
                s.close.assert_called_once_with()
            for after in (7, None):
                s.reset_mock()
                ws.Client(5, "/", {"X-Key": "k"}, 7, owner=7)
                self.assertIn(b"X-Key: k", s.sendall.call_args.args[0])
                s.close.assert_not_called()
            asked.assert_called_with(5)
            asked.reset_mock()
            ws.Client(5, "/", {}, 7)
            asked.assert_not_called()

    def test_a_real_listener_that_is_not_the_named_process_gets_no_byte(self):
        with socket.create_server(("127.0.0.1", 0)) as server:
            port = server.getsockname()[1]
            if ws.local_process.listener_pid(port) is None:
                self.skipTest("this system cannot tell who listens")
            self.assertEqual(ws.local_process.listener_pid(port), os.getpid())
            with self.assertRaises(ConnectionRefusedError):
                ws.Client(port, "/", {"X-Key": "k"}, 5, owner=os.getpid() + 1)
            peer, _ = server.accept()
            with peer:
                peer.settimeout(5)
                self.assertEqual(peer.recv(100), b"")

    def test_a_limit_inside_another_one_leaves_the_outer_end(self):
        clock, limit, c = [100.0], [5], ws.Client.__new__(ws.Client)
        c.s, c.buffer = mock.Mock(gettimeout=lambda: limit[0], settimeout=lambda v: limit.__setitem__(0, v)), b""

        def recv(n):
            clock[0] += 2
            return ws.frame(b"x")
        c.s.recv.side_effect = recv
        with mock.patch.object(ws.time, "monotonic", lambda: clock[0]):
            with self.assertRaises(TimeoutError), c.one_limit():
                for _ in range(9):
                    with c.one_limit():
                        self.assertEqual(c.end, 105, "the outer end is the earlier one")
                        c.recv()
                    self.assertEqual(c.end, 105)
            self.assertEqual((c.s.recv.call_count, c.end, limit[0]), (3, None, 5))
            with c.one_limit():
                c.s.settimeout(1)
                with c.one_limit():
                    self.assertEqual(c.end, clock[0] + 1, "the inner end is the earlier one")
                self.assertEqual(c.end, clock[0] + 5)
            limit[0] = None
            with c.one_limit(), c.one_limit():
                self.assertIsNone(c.end)

    def test_the_socket_is_closed_when_a_call_fails(self):
        ok = b"HTTP/1.1 101 S\r\n\r\n"
        for recv, sendall in ((TimeoutError, None), ([b"HTTP/1.1 101", TimeoutError], None), ([ok], BrokenPipeError)):
            s = mock.Mock(recv=mock.Mock(side_effect=recv), sendall=mock.Mock(side_effect=sendall))
            with mock.patch.object(ws.socket, "create_connection", return_value=s):
                self.assertRaises(OSError, ws.Client, 5, "/", {}, 7)
            s.close.assert_called_once_with()
        s = mock.Mock(recv=mock.Mock(side_effect=[ok]), sendall=mock.Mock(side_effect=[None, BrokenPipeError]))
        with mock.patch.object(ws.socket, "create_connection", return_value=s):
            c = ws.Client(5, "/", {}, 7)
        s.close.assert_not_called()
        c.close()
        s.close.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
