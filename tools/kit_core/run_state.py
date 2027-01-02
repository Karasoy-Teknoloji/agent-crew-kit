"""The state files of a scheduled job and the processes that own them: JSON files several processes read and write, lock files, a small rolling
log, the journal a session writes its results to, and whether a recorded process is still the one that wrote the record.

What a side passes: its paths, how often a locked file is tried again, the age at which a lock counts as left over. Its functions are passed at call
time, so a layer that replaces one of its own names (a test does) changes what runs here. The names of the fields "pid" and "t" of a lock and
"pid" and "procStart" of a session's registry entry are fixed: every version of a job on a machine reads the same files.
"""
import datetime
import json
import os
import re
import signal
import time

CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
LOG_BYTES = 200_000     # a log above this is cut ...
LOG_LINES = 300         # ... to its last lines
SIGNALS = ("SIGTERM", "SIGINT", "SIGHUP")
JOURNAL = re.compile(r"^- \[\d\d:\d\d\] (DONE|WIP|SKIP|NOTE)(?: (.*))?$")
ITEM_URL = re.compile(r"^https://github\.com/([^/\s]+)/([^/\s]+)/(issues|pull)/(\d+)")


# ------------------------------------------------------------------ numbers, times, short texts
def number(v):
    """float(v), or None when it is not one (an integer too large for a float included)."""
    try:
        return float(v)
    except (TypeError, ValueError, OverflowError):
        return None


def iso_epoch(s):
    try:
        return datetime.datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def local_time(t, seconds=False):
    return time.strftime("%Y-%m-%d %H:%M:%S" if seconds else "%Y-%m-%d %H:%M", time.localtime(t))


def duration_text(secs):
    secs = max(int(secs), 0)
    return "%dd%02dh" % (secs // 86400, secs % 86400 // 3600) if secs >= 86400 else "%dh%02dm" % (secs // 3600, secs % 3600 // 60)


def cell(s):
    """A text for one cell of a Markdown table."""
    return " ".join(str(s).replace("|", "/").split())


def short_ref(url):
    """`<repo>#<number>` of an issue or pull request address, else None."""
    m = ITEM_URL.match(url or "")
    return "%s#%s" % (m.group(2), m.group(4)) if m else None


# ------------------------------------------------------------------ files
def log_line(path, message, now):
    """One line in the log `path`, cut to its last LOG_LINES lines above LOG_BYTES. Never raises: a log must not stop the job."""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        try:
            if os.path.getsize(path) > LOG_BYTES:
                with open(path, encoding="utf-8", errors="replace") as f:
                    last = f.readlines()[-LOG_LINES:]
                with open(path, "w", encoding="utf-8") as f:
                    f.writelines(last)
        except OSError:
            pass
        with open(path, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (local_time(now, True), CONTROL.sub(" ", str(message))[:600]))
    except Exception:
        pass


def read_json(path, attempts=1, pause=0.0):
    """(the dict in the JSON file, True when the file exists but stayed locked through all attempts). A missing, empty or broken file is {} (not
    locked). Windows opens files without delete sharing, so a read can meet another process's os.replace (write_json) of the same file."""
    for n in range(attempts):
        try:
            with open(path, encoding="utf-8-sig") as f:
                v = json.load(f)
            return (v if isinstance(v, dict) else {}), False
        except PermissionError:
            if n + 1 < attempts:
                time.sleep(pause)
        except (OSError, ValueError):
            return {}, False
    return {}, True


def write_json(path, obj, attempts=1, pause=0.0):
    """Write the file whole (a temp file, then os.replace), so a reader never sees half a file. On Windows the replace fails while another process
    has the file open: tried `attempts` times, `pause` seconds apart, then the temp file goes and the error is raised."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temp = "%s.%d.tmp" % (path, os.getpid())
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    for n in range(attempts):
        try:
            os.replace(temp, path)
            return
        except PermissionError:
            if n + 1 >= attempts:
                try:
                    os.remove(temp)
                except OSError:
                    pass
                raise
            time.sleep(pause)


# ------------------------------------------------------------------ locks
def take_lock(path, held, record=None):
    """Create the lock file `path` (O_EXCL) with the JSON `record`, or empty without one: the path, or None when it is held. held() is asked only
    when the file exists; a lock that is not held is a left-over one: removed, then tried once more."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if held():
                return None
            try:
                os.remove(path)
            except OSError:
                return None
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            if record is not None:
                json.dump(record, f)
        return path
    return None


def younger_than(path, secs, now):
    """True while the file is younger than `secs`, and when its age cannot be read: for a lock without a record, held that long."""
    try:
        return now - os.path.getmtime(path) < secs
    except OSError:
        return True


def record_live(k, now, max_age, pid_live):
    """True for the lock record {pid, t} of a live run: its pid is alive and it is younger than `max_age` (a pid number is used again)."""
    return bool(k) and pid_live(int(number(k.get("pid")) or 0)) and now - (number(k.get("t")) or 0) < max_age


def update_own(path, fields, read, write):
    """Add fields to the lock record at `path` when it is this process's own."""
    k = read(path)
    if k.get("pid") == os.getpid():
        k.update(fields)
        write(path, k)


def release_own(path, read):
    """Remove the lock at `path` when it is this process's own."""
    try:
        if read(path).get("pid") == os.getpid():
            os.remove(path)
    except OSError:
        pass


# ------------------------------------------------------------------ processes
def pid_live(pid):
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            k = ctypes.windll.kernel32
            h = k.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return False
            code = ctypes.c_ulong()
            ok = k.GetExitCodeProcess(h, ctypes.byref(code))
            k.CloseHandle(h)
            return bool(ok) and code.value == 259    # STILL_ACTIVE
        except Exception:
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def process_begin(pid):
    """Start time of process `pid` as Claude Code writes it into the registry's `procStart` (Linux: field 22 of /proc/<pid>/stat, clock ticks
    since boot), or None where it cannot be read (other systems)."""
    try:
        with open("/proc/%d/stat" % pid, encoding="ascii", errors="replace") as f:
            st = f.read()
        return st[st.rfind(")") + 2:].split()[19]
    except (OSError, IndexError, ValueError):
        return None


def same_process(d, pid_live, process_begin):
    """True when the process of a registry entry is alive AND is the one that wrote it: a left-over file of a dead session whose pid number was used
    again has a different procStart (compared only where both are known)."""
    pid = int(number(d.get("pid")) or 0)
    if not pid or not pid_live(pid):
        return False
    written, current = d.get("procStart"), process_begin(pid)
    return written in (None, "") or current is None or str(written) == current


def on_signals(handler):
    """SIGTERM, SIGINT and SIGHUP (where the system has them) call `handler`."""
    for sig in SIGNALS:
        if hasattr(signal, sig):
            signal.signal(getattr(signal, sig), handler)


def without_signals(step, log):
    """Run a cleanup step with SIGTERM/SIGINT/SIGHUP ignored, so a second signal cannot cut it short. An error is logged, not raised."""
    old = {}
    for name in SIGNALS:
        if hasattr(signal, name):
            try:
                old[name] = signal.signal(getattr(signal, name), signal.SIG_IGN)
            except (ValueError, OSError):      # not the main thread
                pass
    try:
        step()
    except Exception as e:
        log("cleanup failed: %s: %s" % (type(e).__name__, e))
    finally:
        for name, f in old.items():
            try:
                signal.signal(getattr(signal, name), f)
            except (ValueError, OSError, TypeError):
                pass


# ------------------------------------------------------------------ journal
def day_journal(folder, t):
    return os.path.join(folder, time.strftime("%Y-%m-%d", time.localtime(t)) + ".md")


def append(path, text):
    """Append to a journal. str: text mode (the platform's newline). bytes: exactly as given, for lines that carry their own line ends."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if isinstance(text, bytes):
        with open(path, "ab") as f:
            f.write(text)
        return
    with open(path, "a", encoding="utf-8") as f:
        f.write(text)


def journal_items(path, offset=0):
    """[(kind, ref, text)] of the DONE/WIP/SKIP/NOTE lines written after byte `offset`."""
    try:
        with open(path, "rb") as f:
            f.seek(offset)
            data = f.read().decode("utf-8", errors="replace")
    except OSError:
        return []
    out = []
    for line in data.splitlines():
        m = JOURNAL.match(line.strip())
        if not m:
            continue
        kind, rest = m.group(1), (m.group(2) or "").strip()
        if kind == "NOTE":
            out.append((kind, "", rest))
        else:
            ref, _, text = rest.partition(" | ")
            out.append((kind, ref.strip(), text.strip()))
    return out
