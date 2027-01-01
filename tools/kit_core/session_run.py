"""One Claude Code session a job works with: a live session of the owner that gets a message, or a visible one the job starts itself (a detached
tmux session, or a Windows Terminal tab), how it is followed, and how it is ended.

What is ended is never found by a name or a number alone: a tmux session by its own name on the job's own server; a tab by the pid of its registry
entry after that entry was checked against the process (run_state.same_process), or by the session id, a fresh uuid4, on the command line.
A session of the owner is told to stop, never killed.

A layer subclasses the three classes and gives them `host`, an object with these functions, looked up at call time:
  now() log(text)                the clock and the log
  entries() valid(entry)         the registry: its entries, and whether the process of one is alive and wrote it
  transcript(cwd, sid)           the path of a transcript
  send(name, text, timeout)      the relay into a live session: one of `answers`
  wait()                         seconds a started session has to register
  runs()                         folder for the start script of a tab
  kill(pid) pids(sid)            end a process tree; the processes whose command line carries a session id
  open_tab(command)              start a command in a window the person sees
  answers                        its words for sent, missing, error, unknown (Answers)
Child processes are started by the function a layer passes (`run`), which hides the console window on Windows (kit_core/hidden.py).
"""
import collections
import os
import re
import shlex
import shutil
import subprocess
import time

from kit_core.run_state import local_time, number

Answers = collections.namedtuple("Answers", "sent missing error unknown")
CANDIDATES = 3      # live sessions tried per run


def alias(name):
    """A second name for an attribute, for a layer with names of its own."""
    return property(lambda self: getattr(self, name), lambda self, value: setattr(self, name, value))


# ------------------------------------------------------------------ the relay
def relay_answer(output, words, answers):
    """answers.sent | answers.missing | None: the LAST answer word (`words`: sent, missing) of the relay's output, with or without markdown."""
    m = re.findall(r"\b(%s|%s)\b" % words, output or "")
    return dict(zip(words, answers))[m[-1]] if m else None


def relay(name, text, claude, secs, words, tag, answers, home, env, run, log):
    """Hand `text` to the live session named `name`. A message between sessions can only be sent from inside a session, so a one-shot headless
    Haiku does it with ListAgents + SendMessage. words: the two words it answers with; tag: the name of the block around the text;
    home: the folder it runs in; env: variables set for it. Returns
      answers.sent     it says it was sent (a busy target shows it only at the end of its current turn)
      answers.missing  it says there is no such session, or it was not sent
      answers.error    it could not run, or exited with an error and no answer word: nothing is known to be sent
      answers.unknown  it timed out, or exited cleanly without an answer word: it MAY have sent, so nobody else may get the same text."""
    prompt = ("You are only a message relay. Call ListAgents and find the live session whose name is exactly '%s' (there must be exactly one). "
              "If it exists, call SendMessage to it with the text inside the <%s> block below, verbatim, and nothing else. Do nothing else. "
              "Finish with one single line: %s (sent) or %s (no such session or not sent).\n\n<%s>\n%s\n</%s>" % (name, tag, *words, tag, text, tag))
    command = [claude, "-p", "--model", "haiku", "--tools", "SendMessage,ListAgents", "--allowedTools", "SendMessage,ListAgents",
               "--strict-mcp-config", "--permission-mode", "bypassPermissions", "--no-session-persistence"]
    try:
        r = run(command, input=prompt, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=secs,
                cwd=home if os.path.isdir(home) else None, env=dict(os.environ, **env))
    except subprocess.TimeoutExpired:
        log("relay to '%s' timed out after %g s: it may have sent" % (name, secs))
        return answers.unknown
    except OSError as e:
        log("relay to '%s' could not run: %s" % (name, type(e).__name__))
        return answers.error
    result = relay_answer(r.stdout, words, answers)
    last = (r.stdout.strip().splitlines() or ["?"])[-1].strip()
    log("relay to '%s': %s%s -> %s" % (name, last[:80], "" if r.returncode == 0 else " (exit %s)" % r.returncode, result or "no answer word"))
    if result:
        return result
    return answers.error if r.returncode != 0 else answers.unknown


def hand_off(candidates, n, reset, time_left, send, follow, answers, log, reserve=None):
    """Relay the work to the best candidate; the next one ONLY on a clear `missing` or a relay `error` (nothing was sent). (session | None, word):
      answers.sent     this session has it, follow(candidate, size of its transcript before the message) makes the session to follow. It stays with
                       it even when the message does not show up yet (a busy session receives it at the end of its turn).
      answers.unknown  it may have been sent: no other session gets it this run.
      answers.missing  no candidate took it: the job may start its own session.
      'reset'          time_left() ended while candidates were tried: nothing more is handed out.
    reserve(candidate) is asked before anything is sent; False = another run of this machine already works in a live session: nothing is sent to any."""
    for o in candidates[:CANDIDATES]:
        if not time_left():
            log("reset is near (%s): no more candidates" % local_time(reset))
            return None, "reset"
        if reserve is not None and not reserve(o):
            log("another run of this machine works in a live session of the owner: no second assignment into a live session, this run "
                "starts its own session")
            return None, answers.missing
        offset = os.path.getsize(o[n.path]) if os.path.exists(o[n.path]) else 0
        result = send(o)
        if result == answers.sent:
            return follow(o, offset), result
        if result == answers.unknown:
            log("relay to '%s' gave no clear answer: it may have sent, so no other session gets the assignment this run" % o[n.name])
            return None, result
        log("assignment not sent to '%s' (%s); trying the next candidate" % (o[n.name], result))
    return None, answers.missing


# ------------------------------------------------------------------ child processes
def session_command(claude, prompt, name, sid, extra=(), model=None, more=None):
    """Interactive claude with `prompt` as the first prompt (it goes first so an option with an optional value in `more` cannot swallow it).
    more: further arguments as one line of text, as a setting holds them."""
    command = [claude, prompt, "--name", name, "--session-id", sid, "--permission-mode", "bypassPermissions", *extra]
    if model:
        command += ["--model", model]
    if more:
        command += shlex.split(more, posix=(os.name != "nt"))
    return command


def tmux(binary, server, args, timeout, run):
    """(exit code, output) of one tmux call on the job's own server (-L): a server started here lives in the cgroup of the job and ends with it, and
    the user's own sessions (default server) are never touched. No answer (timeout, no binary) is -1."""
    try:
        r = run([binary, "-L", server, *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                stdin=subprocess.DEVNULL)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except (OSError, subprocess.TimeoutExpired) as e:
        return -1, type(e).__name__


def taskkill(pid, run):
    """Windows: end a process and its children."""
    run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, timeout=30)


def sid_processes(sid, run):
    """Windows: pids of the processes whose command line carries our own session id (the claude of a tab that never registered).
    The id is a fresh uuid4 of this run, so this matches only our own claude; the PowerShell process itself is left out."""
    if not re.fullmatch(r"[0-9a-f-]{36}", sid or ""):
        return []
    ps = ("Get-CimInstance Win32_Process -Filter \"CommandLine like '%%%s%%'\" | Where-Object { $_.ProcessId -ne $PID } | "
          "ForEach-Object { $_.ProcessId }" % sid)
    try:
        r = run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=60, stdin=subprocess.DEVNULL)   # only digits are read: a localized error text never breaks the read
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [int(x) for x in (r.stdout or "").split() if x.isdigit()]


# ------------------------------------------------------------------ the sessions
class Session:
    """A session that is followed: a live session of the owner, or the base of one the job started."""
    host = None
    reason = None       # why a started session did not come up

    def __init__(self, name, sid, cwd, via):
        self.name, self.sid, self.cwd, self.via, self.pid = name, sid, cwd, via, None

    @property
    def path(self):
        return self.host.transcript(self.cwd, self.sid)

    def record(self):
        """Registry entry of this session, or None when it is gone. Found by sessionId, else (once its pid is known) by the same pid and name:
        `/clear` gives the same process a new sessionId and transcript, which the follower then reads (sid and cwd are updated)."""
        found = self.host.entries()
        for d in found:
            if d.get("sessionId") == self.sid and self.host.valid(d):
                self.pid = int(d["pid"])
                return d
        if self.pid:
            for d in found:
                if int(number(d.get("pid")) or 0) == self.pid and (d.get("name") or "") == self.name and d.get("sessionId") and self.host.valid(d):
                    self.host.log("'%s' (pid %d) has a new session id %s (was %s)" % (self.name, self.pid, d["sessionId"], self.sid))
                    self.sid = d["sessionId"]
                    self.cwd = d.get("cwd") or self.cwd
                    return d
        return None

    def live(self):
        return self.record() is not None

    def idle(self):
        d = self.record()
        return bool(d) and d.get("status") == "idle"

    def message(self, text, timeout=None):
        """One of host.answers."""
        return self.host.send(self.name, text, timeout)

    def stop(self):
        """A session of the owner is told to stop (message), never killed."""


class TmuxSession(Session):
    """A visible session in a detached tmux session of its own name. The layer gives it tmux(*args) -> (exit code, output) on the job's server."""
    def tmux(self, *args):
        raise NotImplementedError

    def pane_command(self, command, env):
        """The shell command of new-session. `env` is passed with env(1) so it also reaches a tmux server that runs already."""
        return "exec env " + " ".join("%s=%s" % (k, shlex.quote(v)) for k, v in env.items()) + " " + " ".join(shlex.quote(x) for x in command)

    def start(self, command, env):
        self.tmux("kill-session", "-t", "=" + self.name)             # a leftover of a crashed job under the same, own name
        rc, out = self.tmux("new-session", "-d", "-s", self.name, "-x", "220", "-y", "50", "-c", self.cwd, self.pane_command(command, env))
        if rc != 0:
            raise OSError("tmux new-session: " + out.strip()[:200])

    def live(self):
        return self.tmux("has-session", "-t", "=" + self.name)[0] == 0

    def screen(self):
        return self.tmux("capture-pane", "-p", "-t", "=" + self.name + ":")[1]

    def wait_record(self, secs=None):
        """Wait until the started claude registered itself (it is then up and working). Meanwhile the one dialog that is answered is the folder trust
        ("Yes, I trust this folder": a folder Claude Code has not seen interactively asks it, and the folder is the owner's own). Nothing else is
        ever pressed: the bypass-permissions warning is the owner's decision. Not registered in time: the pane goes to the log, the session is
        killed, self.reason says why and self.last_screen holds the last lines."""
        host, limit = self.host, secs or self.host.wait()
        end_at = host.now() + limit
        bypass_seen = trust_answered = False
        while True:
            if self.record():
                return True
            if not self.live():
                self.reason = "the session ended before it registered"
                break
            screen = self.screen()
            if "I trust this folder" in screen and not trust_answered:
                if re.search(r"[❯>]\s*(1\.\s*)?Yes, I trust", screen):
                    self.tmux("send-keys", "-t", "=" + self.name + ":", "Enter")
                    host.log("answered the folder-trust dialog of '%s' for %s" % (self.name, self.cwd))
                    trust_answered = True
                else:
                    self.tmux("send-keys", "-t", "=" + self.name + ":", "Down")
            elif "bypass" in screen.lower() and not bypass_seen:
                bypass_seen = True
                host.log("'%s' shows the bypass-permissions warning: not answered (accept it once in an interactive session)" % self.name)
            if host.now() >= end_at:
                self.reason = "not registered within %d s%s" % (limit, " (bypass-permissions warning on screen)" if bypass_seen else "")
                break
            time.sleep(1)
        lines = [s.rstrip() for s in self.screen().splitlines() if s.strip()][-25:]
        self.last_screen = "\n".join(lines)
        host.log("'%s' %s; its pane:" % (self.name, self.reason))
        for s in lines:
            host.log("  | " + s)
        self.tmux("kill-session", "-t", "=" + self.name)             # no keys: a dialog must never be answered by the cutoff either
        return False

    def message(self, text, timeout=None):
        self.tmux("send-keys", "-t", "=" + self.name + ":", "-l", text.replace("\n", " "))
        time.sleep(0.5)
        return self.host.answers.sent if self.tmux("send-keys", "-t", "=" + self.name + ":", "Enter")[0] == 0 else self.host.answers.error

    def stop(self):
        """The cutoff: interrupt the turn, `/exit`, then kill the session (this is our own session)."""
        if not self.live():
            return
        self.tmux("send-keys", "-t", "=" + self.name + ":", "Escape")
        time.sleep(1)
        self.tmux("send-keys", "-t", "=" + self.name + ":", "-l", "/exit")
        time.sleep(0.5)
        self.tmux("send-keys", "-t", "=" + self.name + ":", "Enter")
        for _ in range(20):
            if not self.live():
                return
            time.sleep(1)
        self.tmux("kill-session", "-t", "=" + self.name)


class TabSession(Session):
    """Windows: an interactive claude in a Windows Terminal tab. The tab is not our child (wt.exe returns at once), so it is followed through the
    session registry once it registered, and ended by pid."""
    stop_unregistered = False       # stop() also ends, by our session id, a claude that is not (or no longer) registered
    _stopped = False

    def start(self, command, env):
        os.makedirs(self.host.runs(), exist_ok=True)
        cmd = os.path.join(self.host.runs(), "%s.cmd" % self.name)
        with open(cmd, "w", encoding="utf-8", newline="\r\n") as f:
            f.write("@echo off\r\ncd /d \"%s\"\r\n" % self.cwd)
            for k, v in env.items():
                f.write("set \"%s=%s\"\r\n" % (k, v.replace("%", "%%")))
            f.write(subprocess.list2cmdline(command) + "\r\n")
        wt = shutil.which("wt.exe")
        self.host.open_tab([wt, "-w", "0", "new-tab", "--title", self.name, "cmd", "/c", cmd] if wt else ["cmd", "/c", "start", self.name, "cmd", "/c", cmd])

    def wait_record(self, secs=None):
        """The tab registers only after claude started in it: wait for it before following it, so the first look does not mistake a starting tab for a
        closed one. Not registered: stop its claude (found by our session id)."""
        host, limit = self.host, secs or self.host.wait()
        end_at = host.now() + limit
        while not self.record():
            if host.now() >= end_at:
                self.reason = "not registered within %d s" % limit
                pids = host.pids(self.sid)
                host.log("tab '%s' %s; stopping its claude: %s" % (self.name, self.reason, ", ".join(map(str, pids)) or "no process found"))
                for pid in pids:
                    host.kill(pid)
                return False
            time.sleep(2)
        return True

    def stop(self):
        if self._stopped:
            return
        pids = [self.pid] if self.record() and self.pid else self.host.pids(self.sid) if self.stop_unregistered else []
        for pid in pids:
            self._stopped = True                    # once: the registry entry may outlive the killed process for a moment
            self.host.kill(pid)
