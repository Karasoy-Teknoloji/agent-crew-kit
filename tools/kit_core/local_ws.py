#!/usr/bin/env python3
"""local_ws: the small part of WebSocket (RFC 6455) that a helper on 127.0.0.1 needs, with the standard library alone.

Server side (asyncio): frame() builds a frame, messages() yields the text messages of a connection, accept_key() answers the handshake.
Client side (blocking): Client. It can insist on the process it talks to, before it sends anything. What a user of the module says when the
connection is refused or lost is its own: subclass Client and override refused() and lost(), which return the exception to raise."""
import base64
import contextlib
import hashlib
import os
import socket
import struct
import time

from kit_core import local_process

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"   # RFC 6455, section 1.3
CONTINUED, TEXT, BINARY, CLOSE, PING, PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA


def accept_key(key):
    """The Sec-WebSocket-Accept value for a client's Sec-WebSocket-Key."""
    return base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()


def mask(data, key):
    n = len(data)
    if not n:
        return data
    m = (key * (n // 4 + 1))[:n]
    return (int.from_bytes(data, "big") ^ int.from_bytes(m, "big")).to_bytes(n, "big")


def frame(data, op=TEXT, masked=False):
    """One whole frame. A client masks what it sends, a server does not."""
    n, bit = len(data), 0x80 if masked else 0
    if n < 126:
        head = bytes([0x80 | op, bit | n])
    elif n < 65536:
        head = bytes([0x80 | op, bit | 126]) + struct.pack(">H", n)
    else:
        head = bytes([0x80 | op, bit | 127]) + struct.pack(">Q", n)
    if not masked:
        return head + data
    key = os.urandom(4)
    return head + key + mask(data, key)


async def messages(reader, writer, masked_reply):
    """The messages of a connection as bytes (fragmented ones are joined), until the other side closes it; a ping gets its pong."""
    chunk = b""
    while True:
        b1, b2 = await reader.readexactly(2)
        op, n = b1 & 0x0F, b2 & 0x7F
        if n == 126:
            n = struct.unpack(">H", await reader.readexactly(2))[0]
        elif n == 127:
            n = struct.unpack(">Q", await reader.readexactly(8))[0]
        key = await reader.readexactly(4) if b2 & 0x80 else None
        data = await reader.readexactly(n)
        if key:
            data = mask(data, key)
        if op == CLOSE:
            return
        if op == PING:
            writer.write(frame(data, PONG, masked=masked_reply))
        elif op in (CONTINUED, TEXT, BINARY):
            chunk += data
            if b1 & 0x80:
                whole, chunk = chunk, b""
                yield whole


class Client:
    """A blocking connection to a WebSocket server on 127.0.0.1. `s` is the socket; its time limit holds for each wait (settimeout for a longer
    one), inside one_limit() for all of them together. `owner`: the pid that must listen on the port, where the system can tell; asked when the
    connection is open and before a header is sent, so a key never goes to a program that took the port in between."""
    end = None

    def __init__(self, port, path, headers, timeout, owner=None):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=timeout)
        with contextlib.ExitStack() as unfinished:   # refused, broken off or timed out: nobody else holds the socket, so it is closed
            unfinished.callback(self.s.close)
            if owner is not None and local_process.listener_pid(port) not in (None, owner):
                raise self.refused()
            extra = "".join(f"{k}: {v}\r\n" for k, v in headers.items())
            self.s.sendall((f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\n"
                            f"Connection: Upgrade\r\nSec-WebSocket-Key: {base64.b64encode(os.urandom(16)).decode()}\r\n"
                            f"Sec-WebSocket-Version: 13\r\n{extra}\r\n").encode())
            reply = b""
            while b"\r\n\r\n" not in reply:
                p = self.s.recv(4096)
                if not p:
                    break
                reply += p
            head, end, self.buffer = reply.partition(b"\r\n\r\n")
            if not end or b" 101 " not in head.split(b"\r\n", 1)[0]:
                raise self.refused()
            unfinished.pop_all()

    def refused(self):
        return ConnectionRefusedError("the server did not accept the WebSocket")

    def lost(self):
        return ConnectionResetError("the WebSocket was closed")

    def _next_wait(self):
        """Inside one_limit() the socket waits no longer than what is left of it."""
        if self.end is not None:
            left = self.end - time.monotonic()
            if left <= 0:
                raise TimeoutError("the time limit has passed")
            self.s.settimeout(left)

    def read(self, n):
        while len(self.buffer) < n:
            self._next_wait()
            p = self.s.recv(65536)
            if not p:
                raise self.lost()
            self.buffer += p
        v, self.buffer = self.buffer[:n], self.buffer[n:]
        return v

    @contextlib.contextmanager
    def one_limit(self):
        """What is sent and received inside ends at the socket's time limit, counted once: messages and pings in between do not extend it. One inside another:
        the earlier end holds, and the outer one is there again afterwards. TimeoutError."""
        limit, outer = self.s.gettimeout(), self.end
        self.end = min((x for x in (outer, None if limit is None else time.monotonic() + limit) if x is not None), default=None)
        try:
            yield
        finally:
            self.end = outer
            self.s.settimeout(limit)

    def _send(self, data, op=TEXT):
        self._next_wait()
        self.s.sendall(frame(data, op, masked=True))

    def send(self, text):
        self._send(text.encode())

    def recv(self):
        """The next text message; a ping in between gets its pong."""
        chunk = b""
        while True:
            b1, b2 = self.read(2)
            op, n = b1 & 0x0F, b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self.read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self.read(8))[0]
            data = self.read(n)
            if op == CLOSE:
                raise self.lost()
            if op == PING:
                self._send(data, PONG)
            elif op in (CONTINUED, TEXT, BINARY):
                chunk += data
                if b1 & 0x80:
                    return chunk.decode()

    def close(self):
        with contextlib.closing(self.s), contextlib.suppress(OSError):
            self.s.sendall(frame(b"", CLOSE, masked=True))
