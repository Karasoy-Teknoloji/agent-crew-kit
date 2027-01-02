"""ws_entry: who gets through to a WebSocket server on 127.0.0.1 (asyncio; the frames are those of local_ws).

  request()  the head of the HTTP request a connection begins with
  refuse()   403 and the end of the connection
  accept()   101: from here on both sides talk in frames
  prove()    two sides that hold the same key show it to each other; the key itself is not sent

What a side passes: its key, its words of the proof, and what it does about a wrong one. Which path, label or origin gets through is its own decision,
between request() and accept()."""
import asyncio
import contextlib
import hashlib
import hmac
import json
import secrets

from kit_core import local_ws

# The words of prove(), by what they mean: the field with the kind of a message, the four kinds (`proof` is also the field with it), and the two sides.
WORDS = {"kind": "type", "hello": "hello", "proof": "proof", "accepted": "accepted", "ready": "ready", "client": "client", "server": "server"}
SHORTEST_NONCE = 32


async def request(reader, writer, limit=10):
    """(target, {header name in lower case: value}) of a request for a WebSocket. None: no whole head came within `limit` seconds, or the request
    is for something else (that one gets a 403); the connection is closed."""
    try:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), limit)
        first, *lines = head.decode("latin-1").split("\r\n")
        _, target, _ = first.split(" ", 2)
    except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, OSError, ValueError):
        writer.close()
        return None
    headers = {name.strip().lower(): value.strip() for name, colon, value in (line.partition(":") for line in lines) if colon}
    if "sec-websocket-key" not in headers:
        return await refuse(writer)
    return target, headers


async def refuse(writer):
    writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
    with contextlib.suppress(Exception):
        await writer.drain()
    writer.close()


def accept(writer, headers):
    """`headers`: those of request()."""
    writer.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                  f"Sec-WebSocket-Accept: {local_ws.accept_key(headers['sec-websocket-key'])}\r\n\r\n").encode())


def proof(key, side, nonce):
    """What `side` shows for the other side's `nonce`. The name of the side is in it, so one side's proof is never the other's."""
    return hmac.new(key.encode(), f"{side}:{nonce}".encode(), hashlib.sha256).hexdigest()


async def prove(reader, writer, key, words=WORDS, wrong=lambda: None, limit=10):
    """On an accepted connection: first the client shows that it holds `key`, then the server does, each for a nonce of the other.
        server: {kind: hello, "nonce"}             client: {kind: proof, proof, "nonce"} and what it says of itself
        server: {kind: accepted, proof}            client: {kind: ready}
    Returns the client's message with the proof as it came. None: it gave no proof or a wrong one (wrong() is called), did not answer within `limit` seconds
    each time, or left; the connection is closed. Nothing else is sent or taken before both are done."""
    def send(message):
        writer.write(local_ws.frame(json.dumps(message).encode()))

    kind, nonce = words["kind"], secrets.token_hex(32)
    send({kind: words["hello"], "nonce": nonce})
    messages = local_ws.messages(reader, writer, False)
    try:
        m = json.loads(await asyncio.wait_for(messages.__anext__(), limit))
        if not isinstance(m, dict) or m.get(kind) != words["proof"] or not isinstance(m.get("nonce"), str) or len(m["nonce"]) < SHORTEST_NONCE \
                or not hmac.compare_digest(str(m.get(words["proof"], "")), proof(key, words["client"], nonce)):
            wrong()
            writer.close()
            return None
        send({kind: words["accepted"], words["proof"]: proof(key, words["server"], m["nonce"])})
        last = json.loads(await asyncio.wait_for(messages.__anext__(), limit))
        if not isinstance(last, dict) or last.get(kind) != words["ready"]:
            writer.close()
            return None
    except (asyncio.TimeoutError, StopAsyncIteration, asyncio.IncompleteReadError, OSError, ValueError, ConnectionError):
        writer.close()
        return None
    await messages.aclose()
    return m
