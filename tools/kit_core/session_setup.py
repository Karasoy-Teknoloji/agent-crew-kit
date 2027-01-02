"""session_setup: what the clients of a shared browser set up on a page (enabled domains, scripts for new documents, emulation, interception of requests),
remembered so that it can be set up again: in another tab the client's sessions move to, or in the same one after the debugger was off it.

A client keeps its session over both. It is told of the document that is there then (its frames, its script contexts) as the browser would tell it, and the ids it
knows go on working: a script set up again has another id in the browser, which is put in where the client names it.

The debugger is ONE client of a tab for all sessions on it. The browser tells of the script contexts at the first Runtime.enable only; a session that enables
it later hears of them here (tell_contexts)."""
import contextlib
import re

ADD_SCRIPT, REMOVE_SCRIPT = "Page.addScriptToEvaluateOnNewDocument", "Page.removeScriptToEvaluateOnNewDocument"
# the commands that are set up again; Fetch has a record of its own, one for each tab
SETUP = re.compile(r"(?!Fetch\.|Page\.setDocumentContent)(\w+\.enable|(Page|Runtime|Network|Emulation|Target|Security|Log)\.(set|add|emulate|override)\w+)")


def _frames(tree):
    """[(frame, id of its parent or None)] of a Page.getFrameTree answer, parents first."""
    found, queue = [], [(tree, None)]
    while queue:
        node, parent = queue.pop(0)
        if node.get("frame"):
            found.append((node["frame"], parent))
            queue += [(child, node["frame"]["id"]) for child in node.get("childFrames") or ()]
    return found


class SessionSetup:
    """What a side passes:
      sessions, children               its own {session: tab} and {session of a frame or worker: tab}; move() and set_up_again() change them in place
      owner(session)                   the client a session belongs to
      attach(tab)                      attaches the debugger to the tab
      command(tab, method, params)     one command of the tab; gives its result, raises RuntimeError when the browser refuses it
      event(method, params, session)   tells the client of a session; session None: the client itself
      recording(tab)                   does a client record the tab? Its sessions stay there then
      carry(old, new)                  what else goes along to the tab `new`, called when the setup is done there
    `records`: session -> {key: [method, params, script id the client knows, its id in the browser]}, in the order of the commands.
    `contexts`: tab -> {id: parameters of Runtime.executionContextCreated} of a tab whose Runtime is enabled. `owed`: sessions that enabled it after another
    one and have not been told yet. `fetch`: tab -> parameters of the last Fetch.enable, None when it was disabled."""

    def __init__(self, sessions, children, owner, attach, command, event, recording, carry):
        self.sessions, self.children, self.owner, self.recording = sessions, children, owner, recording
        self.attach, self.command, self.event, self.carry = attach, command, event, carry
        self.records, self.contexts, self.owed, self.fetch = {}, {}, set(), {}

    def on(self, tab):
        return [s for s, t in self.sessions.items() if t == tab]

    def has(self, session, method):
        """Is the command part of what the session has set up now?"""
        return method in self.records.get(session, {})

    # what is remembered
    def client_command(self, message, session, tab, number):
        """A command of a page session, before it is sent under `number`. Returns the message to send."""
        method = message.get("method", "")
        if method in ("Fetch.enable", "Fetch.disable"):
            self.fetch[tab] = dict(message.get("params") or {}) if method == "Fetch.enable" else None
        elif method == "Runtime.disable":
            self.contexts.pop(tab, None)
        elif method == "Runtime.enable" and not self.has(session, method):
            if tab in self.contexts:
                self.owed.add(session)
            self.contexts.setdefault(tab, {})
        return self._record(message, session, number)

    def _record(self, message, session, number):
        """A disable, a clear or the removal of a script takes back what was set up."""
        method, params = message.get("method", ""), message.get("params") or {}
        r = self.records.setdefault(session, {})
        if method == REMOVE_SCRIPT:
            key = next((k for k, v in r.items() if v[2] is not None and v[2] == params.get("identifier")), None)
            return dict(message, params=dict(params, identifier=r.pop(key)[3])) if key else message
        if method == "Tracing.start":
            r[method] = [method, params, None, None]   # kept until the session ends: one that recorded does not move (movable)
        elif method.endswith(".disable"):
            r.pop(method[:-len("disable")] + "enable", None)
        elif method.startswith("Emulation.clear"):
            r.pop(method.replace(".clear", ".set"), None)
        elif SETUP.fullmatch(method):
            key = f"{method}:{number}" if ".add" in method else method   # several scripts or bindings stand side by side
            r.pop(key, None)
            r[key] = [method, params, None, None]
        return message

    def answered(self, session, number, result):
        """The browser's answer to the command sent under `number`: the id of a script."""
        script = self.records.get(session, {}).get(f"{ADD_SCRIPT}:{number}")
        if script:
            script[2] = script[3] = result.get("identifier")

    def page_event(self, tab, method, params):
        """An event of the page itself, before the clients hear of it."""
        if method == "Runtime.executionContextCreated":
            self.contexts.setdefault(tab, {})[(params.get("context") or {}).get("id")] = params
        elif method == "Runtime.executionContextDestroyed":
            self.contexts.get(tab, {}).pop(params.get("executionContextId"), None)
        elif method == "Runtime.executionContextsCleared":
            self.contexts[tab] = {}

    async def tell_contexts(self, session):
        """Right before the answer to a session's Runtime.enable, as the browser does: a client may not listen earlier. Told are all contexts that are there
        now; one the client knows already only replaces itself."""
        if session in self.owed:
            self.owed.discard(session)
            for c in list(self.contexts.get(self.sessions.get(session), {}).values()):
                await self.event("Runtime.executionContextCreated", c, session)

    def detached(self, tab):
        """The debugger is off the tab and will come back: the sessions stay, the contexts do not."""
        self.contexts.pop(tab, None)

    def forget(self, tab):
        """The attachment is gone for good: nothing is left of the tab's sessions, nor of those that have no tab any more."""
        self.fetch.pop(tab, None)
        self.contexts.pop(tab, None)
        self.records = {s: r for s, r in self.records.items() if self.sessions.get(s, tab) != tab}

    def take_over(self, other):
        """The sessions of `other`, another connection to the same browser, go on here."""
        self.records.update(other.records)
        self.fetch.update(other.fetch)

    # setting it up again
    def movable(self, client, tab):
        """May the client's sessions leave the tab for another one? Not while another client has a session on it or records it, nor when one of them recorded
        a trace."""
        sessions = self.on(tab)
        return bool(sessions) and not self.recording(tab) and all(self.owner(s) is client and not self.has(s, "Tracing.start") for s in sessions)

    async def move(self, client, old, new, set_up=True):
        """The client's sessions leave the tab `old` and go on in `new`: what they had set up is set up there first, then they change over at once. A
        navigation that follows gives the client its new document. set_up False when none follows: set_up_again() does it after the change. Raises when `new`
        cannot be attached or the sessions may not leave any more."""
        await self.attach(new)
        sessions = self.on(old)
        if set_up:
            await self._give(sessions, old, new)
        if not self.movable(client, old) or set(self.on(old)) != set(sessions):   # asked again: no await from here to the change
            self.fetch.pop(new, None)
            raise RuntimeError("the page was closed, or somebody else attached to it, meanwhile")
        for s in sessions:
            self.sessions[s] = new
        await self._children_gone(old, sessions[0])

    async def set_up_again(self, tab, old=None):
        """The debugger goes back on the tab, under the sessions that are on it. They are told of the document that is there now, whose events they missed, and
        get their setup again. old: the tab they came from (move with set_up=False). Returns the address of the page."""
        await self.attach(tab)
        frames = _frames((await self.command(tab, "Page.getFrameTree", {})).get("frameTree") or {})
        sessions = self.on(tab)
        await self._children_gone(tab, sessions[0] if sessions else None)
        for s in sessions:
            await self._tell_document(s, frames)
        await self._give(sessions, old or tab, tab)
        await self._make_worlds(tab, sessions, frames)
        return frames[0][0].get("url", "") + frames[0][0].get("urlFragment", "") if frames else ""

    async def _children_gone(self, tab, session):
        """The frames and workers of a page that was left."""
        for c in [c for c, t in self.children.items() if t == tab]:
            self.children.pop(c, None)
            await self.event("Target.detachedFromTarget", {"sessionId": c}, session)

    async def _tell_document(self, session, frames):
        r = self.records.get(session, {})
        if "Runtime.enable" in r:
            await self.event("Runtime.executionContextsCleared", {}, session)
        for frame, parent in frames if "Page.enable" in r else ():
            if parent:
                await self.event("Page.frameAttached", {"frameId": frame["id"], "parentFrameId": parent}, session)
            await self.event("Page.frameNavigated", {"frame": frame, "type": "Navigation"}, session)

    async def _give(self, sessions, old, new):
        for s in sessions:
            for v in list(self.records.get(s, {}).values()):
                with contextlib.suppress(RuntimeError):   # what the browser refused before it refuses here too
                    result = await self.command(new, v[0], v[1])
                    if v[0] == ADD_SCRIPT:
                        v[3] = (result or {}).get("identifier")
        fetch = self.fetch.get(old)
        if fetch is not None:
            await self.command(new, "Fetch.enable", fetch)
            self.fetch[new] = fetch
        self.carry(old, new)

    async def _make_worlds(self, tab, sessions, frames):
        """A script world registered for new documents is not in the one that is there already."""
        scripts = [v for s in sessions for v in self.records.get(s, {}).values() if v[0] == ADD_SCRIPT]
        for name in {v[1]["worldName"] for v in scripts if v[1].get("worldName")}:
            for frame, _ in frames:
                with contextlib.suppress(RuntimeError):
                    await self.command(tab, "Page.createIsolatedWorld", {"frameId": frame["id"], "worldName": name, "grantUniveralAccess": True})
