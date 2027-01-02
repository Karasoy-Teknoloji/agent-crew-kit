"""One scheduled job of the installing user on the three systems: a systemd unit (Linux), a launchd agent (macOS) or a task of the Task Scheduler
(Windows). Install, preview and removal, and the PowerShell text that registers a task.

A side passes its texts, names and times. Every function takes a Host; build it at the start of each step, so it holds the functions of the
side as they are at that moment.
"""
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Callable, NamedTuple


class Host(NamedTuple):
    """Where a step runs and how it reaches the system."""
    home: Path
    real: bool            # the home is the account's own (install_steps.is_real_home()): only then the scheduler is called
    preview: bool         # show what would be done
    tag: str              # put before the lines; not empty in a preview
    say: Callable         # say(line)
    write: Callable       # write(path, text, tag) -> changed
    delete: Callable      # delete(path, tag) -> there was one
    systemctl: Callable   # systemctl(args) -> ok
    launchctl: Callable   # launchctl(args, quiet) -> ok

    @property
    def live(self):
        return self.real and not self.preview


# ---- systemd (Linux)

def has_systemd():
    """True on a Linux with systemctl; without it there is no timer to set."""
    return sys.platform.startswith("linux") and bool(shutil.which("systemctl"))


def unit_with_command(text, command):
    """The unit `text` with `command` in the place of its ExecStart lines."""
    return re.sub(r"(?m)^ExecStart=.*$", lambda m: "ExecStart=" + command, text)


def write_units(host, units, write=None):
    """Write the units {path: text} with `write` (default: the one of the host). Returns True when one of them changed."""
    changed = False
    for path, text in units.items():
        changed = (write or host.write)(path, text, host.tag) or changed
    return changed


def start_units(host, unit, away, commands=None, more=""):
    """Load the written units and start `unit` now and at every login, or with `commands`. With another home one line says what a real install
    runs: `away`, the two calls and `more`. Returns True when every call worked."""
    if host.preview:
        return True
    if not host.real:
        host.say(f"{away}systemctl --user daemon-reload && systemctl --user enable --now {unit}{more}")
        return True
    ok = True
    for args in commands or (["daemon-reload"], ["enable", "--now", unit]):
        ok &= host.systemctl(args)
    return ok


def _delete_unit(host, path, own_links):
    if own_links and path.is_symlink() and not host.tag:
        path.unlink()
    else:
        host.delete(path, host.tag)


def remove_units(host, files, stop, links="", reload="found"):
    """Delete the unit `files`; when there is one, the calls `stop` run first. Returns True when there was one.
    `links`: "" a link counts when its target exists; "seen" it counts in any case; "own" the link itself is removed too, without a line.
    `reload`: load the units again when there was one ("found"), in any case ("always") or not at all ("")."""
    found = any(f.exists() or (links != "" and f.is_symlink()) for f in files)
    again = {"always": True, "found": found, "": False}[reload]
    if host.live and found:
        for args in stop:
            host.systemctl(args)
    for f in files:
        _delete_unit(host, f, links == "own")
    if host.live and again:
        host.systemctl(["daemon-reload"])
    return found


# ---- launchd (macOS)

def agent_file(host, label):
    return host.home / "Library" / "LaunchAgents" / f"{label}.plist"


def agent_domain():
    return f"gui/{os.getuid()}"


def remove_agent(host, label):
    """Unload and delete an agent. Returns True when there was one."""
    path = agent_file(host, label)
    found = path.exists()
    if host.live and found:
        host.launchctl(["bootout", f"{agent_domain()}/{label}"], True)
    host.delete(path, host.tag)
    return found


def reload_agent(host, label):
    """Drop a loaded copy of the agent (not loaded is normal), then load its file."""
    host.launchctl(["bootout", f"{agent_domain()}/{label}"], True)
    return host.launchctl(["bootstrap", agent_domain(), str(agent_file(host, label))])


def install_agent(host, label, text, away, load):
    """Write the plist `text` and load it with `load(changed)`. With another home one line says what a real install runs: `away` and the call."""
    path = agent_file(host, label)
    changed = host.write(path, text, host.tag)
    if host.preview:
        return True
    if not host.real:
        host.say(f"{away}launchctl bootstrap {agent_domain()} {path.as_posix()}")
        return True
    return load(changed)


# ---- Task Scheduler (Windows)

def set_task(host, act, away, preview, done, current=None, always=False, changed=None):
    """Register or remove a task with `act()`, or say why not. Returns its answer.
    `away`, `preview`, `done`: the line with another home, in a preview and after it worked (`always`: also after it failed).
    `current`: a function that is True when there is nothing to do. `changed`: called with the line `done`."""
    if not host.real or host.preview:
        host.say(host.tag + (preview if host.real else away))
        return True
    if current and current():
        return True
    ok = act()
    if ok or always:
        host.say(done)
        if changed:
            changed()
    return ok


class TaskNames(NamedTuple):
    """The names a side uses in its PowerShell texts."""
    helper: str      # variable: the script that holds the command `register`
    note: str        # the remark behind the line that loads it
    register: str    # the command that registers a task without a window
    name: str        # its parameter for the name of the task
    about: str       # its parameter for the description
    task: str        # variable: the name of the task
    exe: str         # variable: the program
    first: str       # variable: the first arguments of the program
    script: str      # variable: the script it runs


def every(step, start="(Get-Date).Date"):
    """A trigger that repeats every `step` ("-Minutes 5") for ten years from `start` on. Both are PowerShell."""
    return f"-Once -At {start} -RepetitionInterval (New-TimeSpan {step}) -RepetitionDuration (New-TimeSpan -Days 3650)"


def task_text(names, trigger, limit, about, arguments="", variable="", priority="", instances="IgnoreNew", remark=""):
    """The PowerShell text that registers a task of the current user. `limit`: the longest run ("-Hours 2"). `arguments`: what follows the script,
    then the content of `variable`. `priority`: "8" keeps it behind the work in the foreground. `instances`: what happens when a run is still
    going. `remark`: put behind the settings."""
    settings = (f"$s = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances {instances} "
                f"-ExecutionTimeLimit (New-TimeSpan {limit})")
    command = f"($env:{names.first} + ' \"' + $env:{names.script} + '\"{arguments}'" + (f" + $env:{variable})" if variable else ")")
    about = about.replace("'", "''")
    return "\n".join([
        "", "$ErrorActionPreference = 'Stop'",
        f". ([scriptblock]::Create((Get-Content -Raw -LiteralPath $env:{names.helper})))   # {names.note}",
        f"$t = New-ScheduledTaskTrigger {trigger}",
        settings + remark, *([f"$s.Priority = {priority}"] if priority else []),
        f"{names.register} -{names.name} $env:{names.task} -Exe $env:{names.exe} -Argument {command} -Trigger $t -Settings $s -{names.about} '{about}'", ""])
