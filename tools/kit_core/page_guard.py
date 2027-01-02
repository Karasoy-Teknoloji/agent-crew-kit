"""page_guard: two things a tool needs for the tabs it drives in a browser a person uses: a page is left without its "leave the site?" question, and a tab in
the background keeps drawing.

LeaveGuard. A page with unsaved input asks before it is left (beforeunload), and the browser shows that question to the person, also for a tab in the
background. A script for new documents, registered with the attachment, is the first listener on the window of each one and stops the event there, so the page has
nothing to ask when it leaves by itself. In a document that is loaded already it is not the first: there the page's handlers are named and removed
(DOMDebugger.getEventListeners). The script goes with the attachment.

Rendering. A tab in the background draws nothing, or one frame a second with focus emulation alone. Focus emulation together with a small screencast makes it
draw, and nothing is brought to the front. The frames are not acknowledged, so the browser stops sending them; the few that come are for nobody (own_event).
The browser runs one screencast per tab: a client's own one replaces this one and keeps the tab drawing. Both levers end with the attachment.

Nothing here knows a connection or a client: the functions a side passes send the commands."""
import asyncio
import contextlib

LEAVING = ("Page.reload", "Page.navigateToHistoryEntry", "Page.close")   # commands that leave a page, beside Page.navigate
REMOVE = "function (h, c) { this.removeEventListener('beforeunload', h, c) }"
SCREENCAST = {"format": "jpeg", "quality": 1, "maxWidth": 64, "maxHeight": 64, "everyNthFrame": 30}
RENDER = (("Emulation.setFocusEmulationEnabled", {"enabled": True}), ("Page.enable", {}), ("Page.startScreencast", SCREENCAST))


class LeaveGuard:
    """What a side passes:
      connect(tab)                     attaches the debugger to the tab (again) and gives what is known of it
      command(tab, method, params)     one command of the tab; gives its result, raises RuntimeError when the browser refuses it
      in_use(tab)                      is the person on the page, or did they type in it? Its question stays then (silence)
      lost                             the exception of both when the browser is not connected
      script_name, group               a word that marks the script, and the name of the objects it holds in the page while it works
      limit                            seconds the work in one page may take: a page that hangs or shows a dialog answers nothing
    `guarded`: the tabs whose present attachment carries the script."""

    def __init__(self, connect, command, in_use, lost, script_name, group, limit=5):
        self.connect, self.command, self.in_use, self.limit = connect, command, in_use, limit
        self.refused = (RuntimeError, asyncio.TimeoutError, lost, KeyError, TypeError)
        self.script = (f"/*{script_name}*/window.onbeforeunload = null; "
                       "addEventListener('beforeunload', e => e.stopImmediatePropagation(), true); 0")
        self.group = group
        self.guarded = set()

    async def attach(self, tab):
        """Attaches to a tab that will be used or left; the guard goes in with it. Gives what connect() gave, also when the page takes no guard: the
        next attach() tries again."""
        known = await self.connect(tab)
        if tab not in self.guarded:
            self.guarded.add(tab)
            try:
                await asyncio.wait_for(self._put_in(tab), self.limit)
            except self.refused:
                self.guarded.discard(tab)
        return known

    async def _put_in(self, tab):
        await self.command(tab, "Page.enable", {})   # without it no script runs in new documents
        await self.command(tab, "Page.addScriptToEvaluateOnNewDocument", {"source": self.script})
        await self._remove_handlers(tab)

    async def silence(self, tab):
        """Right before the page is left: it has nothing to ask any more, except when the person uses it."""
        if await self.in_use(tab):
            return
        with contextlib.suppress(*self.refused):
            await self.attach(tab)
            await asyncio.wait_for(self._remove_handlers(tab), self.limit)

    async def _remove_handlers(self, tab):
        """Removes every beforeunload handler of the tab's main document (not of its frames) and puts the guard back: it is one of them, and the document
        may stay (a download, a step inside the document)."""
        window = (await self.command(tab, "Runtime.evaluate", {"expression": "window", "objectGroup": self.group}))["result"]["objectId"]
        for d in (await self.command(tab, "DOMDebugger.getEventListeners", {"objectId": window}))["listeners"]:
            if d.get("type") == "beforeunload":
                handler = (d.get("originalHandler") or d["handler"])["objectId"]   # originalHandler: an object with handleEvent
                await self.command(tab, "Runtime.callFunctionOn", {"objectId": window, "functionDeclaration": REMOVE,
                                                                   "arguments": [{"objectId": handler}, {"value": bool(d.get("useCapture"))}]})
        await self.evaluate(tab, self.script)
        await self.command(tab, "Runtime.releaseObjectGroup", {"objectGroup": self.group})

    async def evaluate(self, tab, expression):
        """The value of an expression in the page; RuntimeError when it throws."""
        r = await self.command(tab, "Runtime.evaluate", {"expression": expression, "returnByValue": True})
        if r.get("exceptionDetails"):
            raise RuntimeError("evaluation failed")
        return (r.get("result") or {}).get("value")

    def forget(self, tab):
        """The attachment is gone, and the script with it."""
        self.guarded.discard(tab)


class Rendering:
    """send(tab, method, params) sends a command and does not wait for its answer, in the order of the calls: a page with an open dialog answers nothing, and
    the answer to that dialog comes behind these commands. One of them fails when the tab draws already.
    `kept`: the tabs kept drawing here. `clients`: the tabs on which a client runs a screencast of its own."""

    def __init__(self, send):
        self.send, self.kept, self.clients = send, set(), set()

    def start(self, tab):
        for method, params in RENDER:
            if method == "Page.startScreencast":
                self.kept.add(tab)   # before the command: its first events come before its answer
                if tab in self.clients:
                    continue
            self.send(tab, method, params)

    def client_starts(self, tab):
        """Before a client's Page.startScreencast is sent: the one of this side makes way."""
        if tab in self.kept and tab not in self.clients:
            self.send(tab, "Page.stopScreencast", {})
        self.clients.add(tab)

    def client_stops(self, tab):
        """A client's Page.stopScreencast. True: resume() has to follow it, the tab keeps drawing."""
        self.clients.discard(tab)
        return tab in self.kept

    def resume(self, tab):
        self.send(tab, "Page.startScreencast", SCREENCAST)

    def own_event(self, tab, method):
        """Is an event of the tab one of the screencast of this side? No client hears of it."""
        return method.startswith("Page.screencast") and tab in self.kept and tab not in self.clients

    def forget(self, tab):
        """The attachment is gone, and both levers with it."""
        self.kept.discard(tab)
        self.clients.discard(tab)
