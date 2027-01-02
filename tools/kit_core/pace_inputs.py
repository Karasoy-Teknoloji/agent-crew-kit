"""Reads and writes what a quota forecast is made from: the readings of the meter, the index of active 10-minute steps, the same index of a
second machine, the user's plan and the lock of a run. The arithmetic is pace_math.py.

  history    CSV with a header: ts, week_used, five_hour_used (empty = no 5-hour window reported), week_resets_at, five_hour_resets_at, host
  index      JSON {"files": {path: {"offset", "size", "mtime"}}, "bins": [step, ...], "weeks": {week_resets_at: final use in %}}: a transcript is
             read from "offset" on only when its size changed, so a run reads the new lines and nothing twice
  peer       the "bins" and "weeks" of the other machine, for one quota spent on two
  plan       JSON object; here only max_target_hours, target_hours and target_percent are read

A file that is missing or damaged reads as empty: a forecast with less data is better than none. Nothing here knows a folder, an environment
variable or a default of a side.

Values a side passes: every path, the length of a step in seconds (pace_math.TEN_MIN), the value of its override variable (None = not set), and
the defaults and limits of the targets.
"""
import errno
import json
import os
import tempfile
import time
from datetime import datetime, timezone

WEEK_SECONDS = 7 * 86400
ACTIVITY_WINDOW_DAYS = 56   # steps are kept this long, also after Claude Code deleted the transcripts they came from (30 days)
WEEKS_KEPT = 8              # final weekly totals kept for the next week's anchor
LOCK_MAX_AGE_S = 120        # the lock of a run that died is taken over after this


def as_float(v, default=None):
    try:
        if v is None:
            return default
        return float(v)
    except (TypeError, ValueError):
        return default


def parse_iso_utc(ts):
    """'2026-09-25T14:03:11.123Z' (or without the fraction) -> epoch; a time without a zone is UTC. None when it is no time."""
    if not ts:
        return None
    try:
        s = ts.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return None


# ---- files

def read_json_safe(path):
    """The parsed file, or None when it is missing or unreadable."""
    try:
        if not os.path.exists(path):
            return None
        with open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return None


def atomic_write_json(path, obj):
    d = os.path.dirname(path) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-pace-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f)
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass


def _hold(fd):
    """Lock the open file for this process until it is closed; OSError when another one has it."""
    try:
        import fcntl
    except ImportError:   # Windows
        import msvcrt
        os.lseek(fd, 1 << 20, os.SEEK_SET)   # a byte behind the text, which stays readable
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        os.lseek(fd, 0, os.SEEK_SET)
    else:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _take_over(path, old):
    """Make the left-behind lock file this run's own, in place: nothing is deleted, so of two runs that saw the same old file one gets it and the other
    finds it held or young. `old(mtime)`: is it still left behind. OSError when it is gone, held or cannot be written. In a folder without file locks
    (some network drives) only the age counts."""
    fd = os.open(path, os.O_RDWR)
    try:
        try:
            _hold(fd)
        except OSError as e:
            if e.errno in (errno.EACCES, errno.EAGAIN):   # another run has it
                raise
            os.lseek(fd, 0, os.SEEK_SET)
        if not old(os.fstat(fd).st_mtime):
            return False
        pid = str(os.getpid()).encode("ascii")
        os.write(fd, pid)
        os.ftruncate(fd, len(pid))
        os.utime(path)
        return os.fstat(fd).st_ino == os.stat(path).st_ino   # not when its run gave it back in this moment
    finally:
        os.close(fd)


def acquire_lock(path, max_age=LOCK_MAX_AGE_S, now=None):
    """Create the lock file: its path, or None while another run holds it; one older than `max_age` seconds is taken over. What a failed run does with
    its lock is the side's decision."""
    def old(mtime):
        return (time.time() if now is None else now) - mtime > max_age

    def try_create():
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except OSError:
            return False
        try:
            os.write(fd, str(os.getpid()).encode("ascii"))
        except OSError:   # the disk is full: no run has this lock, so it must not stop the next ones
            os.close(fd)
            release_lock(path)
            return False
        os.close(fd)
        return True

    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
    except OSError:
        pass

    if try_create():
        return path
    try:
        if not old(os.path.getmtime(path)):
            return None
        return path if _take_over(path, old) else None
    except FileNotFoundError:   # given back in this moment: nothing to take over
        return path if try_create() else None
    except OSError:   # another run takes it over in this moment, or it cannot be written
        return None


def release_lock(lock_path):
    if lock_path:
        try:
            os.remove(lock_path)
        except OSError:
            pass


# ---- the readings and the plan

def read_history(path):
    """The readings, oldest first; rows that cannot be read are left out."""
    rows = []
    if not os.path.exists(path):
        return rows
    import csv   # here, not above: a hook that only asks for a setting does not pay for it
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                try:
                    fhr = row.get("five_hour_resets_at")
                    rows.append({
                        "ts": int(float(row["ts"])),
                        "week_used": float(row["week_used"]),
                        "five_hour_used": as_float(row.get("five_hour_used") or None),
                        "week_resets_at": int(float(row["week_resets_at"])),
                        "five_hour_resets_at": int(float(fhr)) if fhr else None,
                        "host": row.get("host", ""),
                    })
                except (KeyError, ValueError, TypeError):
                    continue
    except Exception:
        return rows
    rows.sort(key=lambda x: x["ts"])
    return rows


def read_plan(path):
    d = read_json_safe(path)
    return d if isinstance(d, dict) else {}


def max_target_hours(plan, default, ceiling):
    """The cap of the target hours: "max_target_hours" of the plan, else `default`; never above `ceiling`."""
    v = as_float(plan.get("max_target_hours"), None)
    if v is None:
        v = default
    return min(max(v, 0.0), ceiling)


def target_hours(plan, override, default, most):
    """Hours before the weekly reset at which the quota should be used up: `override`, else "target_hours" of the plan, else `default`; 0..`most`."""
    v = as_float(override, None)
    if v is None:
        v = as_float(plan.get("target_hours"), None)
    if v is None:
        v = default
    return min(max(v, 0.0), most)


def target_percent(plan, override, default, least, most):
    """(percent, explicit): the weekly % to be at the target: `override`, else "target_percent" of the plan, clamped to `least`..`most`, else
    `default`. explicit = the user set it."""
    v = as_float(override, None)
    if v is None:
        v = as_float(plan.get("target_percent"), None)
    if v is None:
        return default, False
    return min(max(v, least), most), True


# ---- the index of active steps

def oldest_step(now, step):
    """Steps before this one are no longer kept."""
    return int((now - ACTIVITY_WINDOW_DAYS * 86400) // step)


def iter_jsonl_files(root):
    for dirpath, _dirnames, filenames in os.walk(root):
        for fn in filenames:
            if fn.endswith(".jsonl"):
                yield os.path.join(dirpath, fn)


def scan_jsonl_tail(path, offset, step):
    """Read the new lines from offset: (new offset, set of steps with an API response). An incomplete last line is left for the next run."""
    bins = set()
    with open(path, "rb") as f:
        f.seek(offset)
        data = f.read()
    if not data:
        return offset, bins
    if data.endswith(b"\n"):
        chunk = data
    else:
        last_nl = data.rfind(b"\n")
        if last_nl == -1:
            return offset, bins
        chunk = data[: last_nl + 1]
    new_offset = offset + len(chunk)
    for raw in chunk.split(b"\n"):
        if not raw or b'"usage"' not in raw or b'"assistant"' not in raw:
            continue
        try:
            d = json.loads(raw.decode("utf-8"))
        except Exception:
            continue
        if d.get("type") != "assistant":
            continue
        msg = d.get("message")
        if not isinstance(msg, dict) or "usage" not in msg:
            continue
        epoch = parse_iso_utc(d.get("timestamp"))
        if epoch is None:
            continue
        bins.add(int(epoch) // step)
    return new_offset, bins


def history_rise_bins(history, step):
    """The steps in which a meter rose: activity that left no transcript on this machine."""
    bins = set()
    rows = sorted(history, key=lambda x: x["ts"])
    for i in range(1, len(rows)):
        prev, cur = rows[i - 1], rows[i]
        if prev["week_resets_at"] == cur["week_resets_at"] and cur["week_used"] > prev["week_used"]:
            bins.add(cur["ts"] // step)
        pf, cf = prev.get("five_hour_resets_at"), cur.get("five_hour_resets_at")
        if (pf and cf and pf == cf and cur["five_hour_used"] is not None and prev["five_hour_used"] is not None
                and cur["five_hour_used"] > prev["five_hour_used"]):
            bins.add(cur["ts"] // step)
    return bins


def update_activity_index(path, projects, now, history, step):
    """Bring the index file at `path` up to date with the transcripts below `projects` and the history: (set of steps, weeks)."""
    idx = read_json_safe(path) or {}
    files_idx = idx.get("files") if isinstance(idx.get("files"), dict) else {}
    bins = set(idx.get("bins") or [])

    cutoff_bin = oldest_step(now, step)
    bins = {b for b in bins if b >= cutoff_bin}

    seen = set()
    if os.path.isdir(projects):
        for file in iter_jsonl_files(projects):
            seen.add(file)
            try:
                st = os.stat(file)
            except OSError:
                continue
            size, mtime = st.st_size, st.st_mtime
            prev = files_idx.get(file)
            if prev is not None and prev.get("size") == size:
                continue  # unchanged since the last run
            offset = prev.get("offset", 0) if (prev is not None and size >= prev.get("size", 0)) else 0
            try:
                new_offset, file_bins = scan_jsonl_tail(file, offset, step)
            except OSError:
                continue
            bins |= {b for b in file_bins if b >= cutoff_bin}
            files_idx[file] = {"offset": new_offset, "size": size, "mtime": mtime}

    for p in list(files_idx.keys()):
        if p not in seen:
            del files_idx[p]

    bins |= {b for b in history_rise_bins(history, step) if b >= cutoff_bin}

    # final weekly use per week (key: resets_at), the anchor for the next week; shared with the peer
    weeks = {k: v for k, v in (idx.get("weeks") or {}).items() if as_float(v) is not None}
    for row in history:
        k = str(row["week_resets_at"])
        weeks[k] = max(as_float(weeks.get(k), 0.0), row["week_used"])
    weeks = {k: v for k, v in weeks.items() if int(float(k)) >= now - WEEKS_KEPT * WEEK_SECONDS}

    try:
        atomic_write_json(path, {"files": files_idx, "bins": sorted(bins), "weeks": weeks})
    except Exception:
        pass
    return bins, weeks


# ---- the index of the other machine

def read_peer_bins(path, cutoff_bin):
    d = read_json_safe(path) or {}
    return {b for b in (d.get("bins") or []) if isinstance(b, int) and b >= cutoff_bin}


def merged_weeks(path, local_weeks):
    """The weekly totals of both machines: the higher one of each week."""
    d = read_json_safe(path) or {}
    weeks = {k: as_float(v, 0.0) for k, v in local_weeks.items()}
    for k, v in (d.get("weeks") or {}).items():
        if as_float(v) is not None:
            weeks[k] = max(weeks.get(k, 0.0), as_float(v))
    return weeks


def last_week_total(weeks, week_resets_at):
    """Final use of the week before the current one (reset times may drift by a few minutes)."""
    prev_reset = week_resets_at - WEEK_SECONDS
    near = [(abs(int(float(k)) - prev_reset), v) for k, v in weeks.items() if abs(int(float(k)) - prev_reset) <= 3600]
    return min(near)[1] if near else None
