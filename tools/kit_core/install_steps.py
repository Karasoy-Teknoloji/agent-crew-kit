"""The single steps of an installer that sets up scripts and scheduled jobs for one user: write or delete a file, make or remove a link, and the
calls to the scheduler of the system (systemd, launchd, Task Scheduler). Every step says what it does in one line.

Values a side passes:
- `say`: a function that shows one line.
- `words`: its words in those lines: "same", "backup", "write", "delete", "error", "scheduler" (what it calls the Task Scheduler) and "exit".
- `tag`: put before the lines about files. A tag that is not empty means a preview: the line is shown and nothing is written.
- `backup`: a function that gives the path of the backup of a file (backup_path() with the side's own mark).
- `run`: how a program is started, with the signature of subprocess.run (kit_core/hidden.py run, or the side's own).
- `real`: True when the home folder of this run is the account's own (is_real_home()); a run with another home must not reach the scheduler.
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


# ---- the home folder

def _profile_folder():
    """Windows: the profile folder from the shell API; None when it gives none."""
    import ctypes

    class GUID(ctypes.Structure):   # FOLDERID_Profile {5E6C858F-0E22-4760-9AFE-EA3317B67173}
        _fields_ = [("a", ctypes.c_uint32), ("b", ctypes.c_uint16), ("c", ctypes.c_uint16), ("d", ctypes.c_uint8 * 8)]
    guid = GUID(0x5E6C858F, 0x0E22, 0x4760, (ctypes.c_uint8 * 8)(0x9A, 0xFE, 0xEA, 0x33, 0x17, 0xB6, 0x71, 0x73))
    found = ctypes.c_wchar_p()
    if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(found)) != 0:
        return None
    path = Path(found.value)
    ctypes.windll.ole32.CoTaskMemFree(found)
    return path


def real_home():
    """The account's own home folder from the user database (Windows: from the shell API, not from USERPROFILE, so a scratch USERPROFILE is never
    taken for it); None when it cannot be determined."""
    try:
        import pwd
        return Path(pwd.getpwuid(os.getuid()).pw_dir)
    except Exception:
        pass
    if os.name == "nt":
        try:
            return _profile_folder()
        except Exception:
            pass
    return None


def is_real_home(home, real):
    """True when `home` is the folder `real` (real_home(), which may be None)."""
    return real is not None and home.resolve() == real.resolve()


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


def env_lines(names):
    """`Environment=` lines of a unit for those variables in `names` that the installing shell has set."""
    return "".join('Environment="%s=%s"\n' % (k, os.environ[k].replace("%", "%%").replace('"', '\\"')) for k in names if os.environ.get(k))


def unit_folder(home, real):
    """The folder of the user's units. XDG_CONFIG_HOME counts only for the real home: a run with another home stays inside that one."""
    base = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") if real else home / ".config"
    return base / "systemd" / "user"


def write_unit(path, text, tag, write):
    """Write a unit with `write` (path, text, tag); a symlink left by `systemctl link` is replaced, never written through."""
    if path.is_symlink() and not tag:
        path.unlink()
    return write(path, text, tag)


def _clean_dropins(folder, is_old, note, tag, say, words, backup):
    """Back up and remove every *.conf in `folder` whose lines `is_old` recognises, with one line each. Returns True when there was one."""
    found = False
    for conf in sorted(folder.glob("*.conf")) if folder.is_dir() else []:
        try:
            lines = conf.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        if not is_old(lines):
            continue
        kept = backup(conf)
        say(f"{tag}{note}: {_shown(conf)} -> {words['backup']} {_shown(kept)}")
        if not tag:
            shutil.copy2(conf, kept)
            conf.unlink()
        found = True
    return found


def clean_script_dropins(folder, scripts, home, note, tag, say, words, backup):
    """The drop-ins of a service whose ExecStart runs something under the folder `scripts`: they break when those copies go away. The others are
    left alone. Returns True when one was found (then the caller reloads the units)."""
    top = os.path.normpath(str(scripts)) + os.sep

    def full(word):
        if word.startswith(("~", "%h", "$")):
            word = word.replace("%h", str(home)).replace("${HOME}", str(home)).replace("$HOME", str(home)).replace("~", str(home), 1)
        return os.path.normpath(word)

    def is_old(lines):
        words_ = [w.strip("\"'") for line in lines if line.strip().startswith("ExecStart") and "=" in line for w in line.split("=", 1)[1].split()]
        return any(full(w).startswith(top) for w in words_)
    return _clean_dropins(folder, is_old, note, tag, say, words, backup)


def clean_calendar_dropins(folder, note, tag, say, words, backup):
    """The drop-ins of a timer that set OnCalendar= and nothing else: they win over the times of the timer itself. One with anything else in it is
    left alone. Returns True when one was found."""
    def is_old(lines):
        lines = [line.strip() for line in lines]
        lines = [line for line in lines if line and line != "[Timer]" and not line.startswith(("#", ";"))]
        return bool(lines) and all(line.startswith("OnCalendar") for line in lines)
    return _clean_dropins(folder, is_old, note, tag, say, words, backup)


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
