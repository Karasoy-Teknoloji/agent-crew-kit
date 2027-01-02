"""The single steps of an installer that sets up scripts and scheduled jobs for one user: write or delete a file, make or remove a link, and the
calls to the scheduler of the system (systemd, launchd, Task Scheduler). Every step says what it does in one line.

Values a side passes:
- `say`: a function that shows one line.
- `words`: its words in those lines: "same", "backup", "write", "delete", "error", "scheduler" (what it calls the Task Scheduler) and "exit".
- `tag`: put before the lines about files. A tag that is not empty means a preview: the line is shown and nothing is written.
- `backup`: a function that gives the path of the backup of a file (backup_path() with the side's own mark).
- `run`: how a program is started, with the signature of subprocess.run (kit_core/hidden.py run, or the side's own).
"""
import datetime
import os
import shutil
from pathlib import Path

LAUNCHD_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"   # launchd's default PATH has no Homebrew


def _shown(path):
    return str(path).replace("\\", "/")


def _last_line(text):
    return "    " + text.strip().splitlines()[-1][:200]


# ---- files

def backup_path(path, mark):
    """The path with `mark` at its end; with the time too when that exists already, so the older backup stays."""
    first = path.with_name(path.name + mark)
    return path.with_name(f"{path.name}{mark}-{datetime.datetime.now():%H%M%S}") if first.exists() else first


def write_file(path, text, tag, say, words, backup, executable=False):
    """Write a generated file; a different existing file is kept as a backup first. Returns True when something changed."""
    data = text.encode("utf-8")
    if path.exists():
        if path.read_bytes() == data:
            say(f"{tag}{words['same']}: {_shown(path)}")
            return False
        kept = backup(path)
        say(f"{tag}{words['backup']}: {_shown(kept)}")
        if not tag:
            shutil.copy2(path, kept)
    say(f"{tag}{words['write']}: {_shown(path)}")
    if not tag:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        if executable:
            path.chmod(0o755)
    return True


def delete_file(path, tag, say, words):
    """Delete a file. Returns True when there was one."""
    if not path.exists():
        return False
    say(f"{tag}{words['delete']}: {_shown(path)}")
    if not tag:
        path.unlink()
    return True


# ---- links to a folder

def is_link(path):
    """True when `path` is a symlink or a Windows junction (dangling ones included); never follows it."""
    if Path(path).is_symlink():
        return True
    junction = getattr(os.path, "isjunction", None)   # Python 3.12+
    if junction is not None:
        return junction(path)
    try:
        import stat
        return getattr(os.lstat(path), "st_reparse_tag", 0) == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", -1)
    except OSError:
        return False


def delete_link(path):
    """Remove the link itself, never what it points at: a junction or a Windows directory symlink is a directory entry (rmdir, which
    removes only the reparse point), a POSIX symlink is a file entry (unlink)."""
    if os.name == "nt":
        try:
            os.rmdir(path)
            return
        except OSError:
            pass
    os.unlink(path)


def create_link(target, path):
    """Create `path` -> `target`, a folder: a junction on Windows (no admin or developer mode needed, unlike a symlink), a symlink elsewhere."""
    if os.name == "nt":
        try:
            import _winapi
            _winapi.CreateJunction(str(target), str(path))
            return
        except (ImportError, AttributeError):
            pass
    os.symlink(target, path, target_is_directory=True)


# ---- systemd (Linux)

def unit_word(value):
    """One word of an ExecStart line: '%' doubled, quoted when it holds a space."""
    value = str(value).replace("%", "%%")
    return f'"{value}"' if " " in value else value


def systemctl(args, run, say, words):
    """systemctl --user <args>; returns True on exit 0."""
    name = f"systemctl --user {' '.join(args)}"
    try:
        r = run(["systemctl", "--user", *args], capture_output=True, text=True, timeout=60)
    except Exception as e:
        say(f"  [{words['error']}] {name}: {e}")
        return False
    say(f"  [{'OK' if r.returncode == 0 else words['error']}] {name}")
    if r.returncode != 0 and r.stderr.strip():
        say(_last_line(r.stderr))
    return r.returncode == 0


# ---- launchd (macOS)

def agent_plist(label, command, env, log="/dev/null", **keys):
    """The plist of a user agent that runs `command` in the background. `env` is added to LAUNCHD_PATH, `keys` are more keys of the plist (when
    it runs, how nice it is) and win over the ones here. The same values give the same bytes, so a second install changes nothing."""
    import plistlib
    return plistlib.dumps({"Label": label, "ProgramArguments": list(command), "ProcessType": "Background",
                           "EnvironmentVariables": {"PATH": LAUNCHD_PATH, **env}, "StandardOutPath": log, "StandardErrorPath": log, **keys}).decode("utf-8")


def launchctl(args, run, say, words, quiet=False):
    """launchctl <args>; returns True on exit 0. `quiet`: a failure is normal (booting out an agent that is not loaded)."""
    name = f"launchctl {' '.join(args)}"
    try:
        r = run(["launchctl", *args], capture_output=True, text=True, timeout=60)
    except Exception as e:
        say(f"  [{words['error']}] {name}: {e}")
        return False
    if not quiet:
        say(f"  [{'OK' if r.returncode == 0 else words['error']}] {name}")
        if r.returncode != 0 and (r.stderr or r.stdout).strip():
            say(_last_line(r.stderr or r.stdout))
    return r.returncode == 0


# ---- Task Scheduler (Windows)

def run_snippet(shell, snippet, env, run, timeout):
    """Run a PowerShell text with `env` added to this process's environment; returns the finished process. Values go in through `env`, never into
    the text, so no path or name can be read as code."""
    return run([shell, "-NoProfile", "-NonInteractive", "-Command", snippet], capture_output=True, text=True, encoding="utf-8", errors="replace",
               env={**os.environ, **env}, timeout=timeout)


def run_task(shell, snippet, env, run, say, words):
    """Run a PowerShell text that changes a task of the CURRENT user (no admin, no UAC). A failure is shown; returns True on exit 0."""
    try:
        r = run_snippet(shell, snippet, env, run, 120)
    except Exception as e:
        say(f"  [{words['error']}] {words['scheduler']}: {e}")
        return False
    if r.returncode != 0:
        say(f"  [{words['error']}] {words['scheduler']} ({words['exit']} {r.returncode})")
        if (r.stderr or r.stdout).strip():
            say(_last_line(r.stderr or r.stdout))
    return r.returncode == 0
