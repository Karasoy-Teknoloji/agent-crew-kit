#!/usr/bin/env python3
"""cdp_client: one job in a browser that already runs, over the Chrome DevTools Protocol (CDP), through a local helper or the browser's own port.

  service()  port and key of the helper that wrote a connection file; starts it once when nothing answers there
  Client     one command and its answer, over an open WebSocket (local_ws.Client fits: send, recv, close, one_limit)
  page()     one Playwright page of that browser, given back at the end

Nothing here starts or ends a browser or makes a new browser context. What a side passes: paths, addresses, headers, time limits and, as functions,
what is its own (how the helper is started, how a tab is given back). What an error means to its users: subclass Client and override silent() and
failed(), which return the exception to raise; page() takes the exception for a browser without a context."""
import contextlib
import json
import socket
import time

from kit_core import local_process


def service(path, key, start=None, tries=2, pause=1.5, pid=None):
    """(port, value of the field `key`) from the JSON file `path`, whose field "port" a service on 127.0.0.1 answers on; None when none does.
    start() is called once, after the first try; without it there is one try. `pause`: seconds between two tries. `pid`: the field with the process
    of that service; a port on which another process listens is then no answer, where the system can tell, and the process is the third value of the
    answer: the connection that gets the key asks for it again (local_ws.Client, `owner`), because the port can change hands after this."""
    for n in range(tries):
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            if pid and local_process.listener_pid(int(d["port"])) not in (None, d[pid]):
                raise ConnectionRefusedError("another process listens there")
            socket.create_connection(("127.0.0.1", int(d["port"])), timeout=3).close()
            return (int(d["port"]), d[key], d[pid]) if pid else (int(d["port"]), d[key])
        except (OSError, ValueError, KeyError):
            if n == tries - 1 or start is None:
                break
            if not n:
                with contextlib.suppress(OSError):
                    start()
            time.sleep(pause)
    return None


class Client:
    """Commands over the WebSocket `ws`, one at a time; events and other answers in between are dropped. `i` is the id of the last command."""

    def __init__(self, ws):
        self.ws, self.i = ws, 0

    def send(self, text):
        self.ws.send(text)

    def recv(self):
        return self.ws.recv()

    def close(self):
        self.ws.close()

    def silent(self):
        return TimeoutError("the browser did not answer in time")

    def failed(self, message):
        return RuntimeError(message)

    def call(self, method, /, **params):   # positional-only: a command may have a parameter named "method"
        self.i += 1
        try:
            with self.ws.one_limit():   # the command and its answer; events in between do not extend it
                self.send(json.dumps({"id": self.i, "method": method, "params": params}))
                while (m := json.loads(self.recv())).get("id") != self.i:
                    pass
        except socket.timeout:
            raise self.silent()
        if "error" in m:
            raise self.failed(m["error"].get("message", "?"))
        return m.get("result", {})


@contextlib.contextmanager
def page(playwright, address, timeout, target=None, give_back=lambda target: None, kept=lambda target: None, no_context=None):
    """A page of the browser at address() -> (WebSocket URL, headers), over Playwright; `playwright` is its sync_playwright, `timeout` in seconds.
    target: the id of the tab opened for this job. The connection must show that tab alone; the page is yielded once it has loaded, and its
    close() gives the tab back. Without a target the page is a new one.
    give_back(target): the tab never became a page here, because something before that failed.
    kept(target): the page could not be closed, the connection was gone by then, or give_back failed: the other side may still hold the tab for
    this job."""
    try:
        url, headers = address()
        with playwright() as pw:
            browser = pw.chromium.connect_over_cdp(url, headers=headers, timeout=timeout * 1000)
            if not browser.contexts:
                raise no_context or RuntimeError("The browser has no default context; no new one is made.")
            context = browser.contexts[0]
            if target and len(context.pages) != 1:
                raise RuntimeError("The tab opened for this script was not found.")
            p = context.pages[0] if target else context.new_page()
            held, target = target, None   # from here on p.close() gives it back
            try:
                if held:
                    p.wait_for_load_state()
                yield p
            finally:
                closed = False
                with contextlib.suppress(Exception):
                    p.close()
                    closed = True
                # asked after close(): sync Playwright learns that the connection died only inside one of its calls
                if held and not (closed and browser.is_connected()):
                    kept(held)
    finally:
        if target:
            try:
                give_back(target)
            except Exception:   # the first error is the one to raise
                kept(target)
