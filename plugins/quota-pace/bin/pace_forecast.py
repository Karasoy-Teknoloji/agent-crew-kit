#!/usr/bin/env python3
"""pace_forecast.py -- forecasts where the weekly Claude Code quota will land
at its reset. Python standard library only. Runs on Windows (python, 3.12)
and Linux (python3).

Inputs (under the base dir, default ~/.claude):
  pace.json, pace-history.csv, pace-plan.json (optional), projects/**/*.jsonl

Outputs (under the base dir):
  pace-forecast.json, pace-activity.json, pace-forecast.log, pace-forecast.lock

Model: projection = week_used + sum over the remaining days of (rate x day factor x active hours).
Active hours come from pace-plan.json, else from a finished day of the same weekday or of any day;
the rate is % per active hour (last 24 h blended with the whole week), and the day factor is the
measured day-to-day swing of that rate. 4000 trials give the P10/P50/P90 range; the mode has hysteresis.
That arithmetic is tools/kit_core/pace_math.py; this file reads, writes and holds the names and values of this plugin.

CLI:
  (no args)   normal run, writes pace-forecast.json, prints nothing
  --print     normal run, then print the forecast JSON
  --selftest  run built-in checks against synthetic data, print PASS/FAIL
  --rebuild   delete pace-activity.json first, then run
"""

import argparse
import csv
import json
import os
import platform
import sys
import tempfile
import time
import traceback
from datetime import date, datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "..", "tools"))  # repo layout: tools/hidden.py (a --copy install ships it next to this file)
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from hidden_loader import hidden  # noqa: E402  (one hidden-launch helper)
from kit_core import pace_math  # noqa: E402  (a --copy install has kit_core next to this file)
from kit_core.pace_math import TEN_MIN, WEEK_SECONDS, active_hours_between, daily_rate_ratios, runout_time  # noqa: E402

WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]   # the keys of pace-plan.json
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]   # fixed names, never the locale's %a
IDLE_UNITS = ("h", "m")
MODES = ("PLENTY", "NORMAL", "TIGHT")   # stored in pace.json and read by other scripts
ACTIVITY_WINDOW_DAYS = 56  # kept even after Claude Code deletes transcripts older than 30 days
WEEKS_KEPT = 8  # final weekly totals kept for the next week's anchor
P90_DAYS = 2  # the P90 thresholds count only this close to the reset; before that the median decides
LOCK_MAX_AGE_S = 120
PEER_SYNC_S = 1800  # swap activity bins with the other machine at most every 30 minutes
LOG_MAX_BYTES = 100 * 1024
DEFAULT_TARGET = 90.0
DEFAULT_RATE = 2.0
DEFAULT_TARGET_HOURS = 5.0  # forecast and mode are measured this many hours before the weekly reset (0 = at the reset)
DEFAULT_MAX_TARGET_HOURS = 72.0  # default cap of the target hours; "max_target_hours" in pace-plan.json moves it (within the ceiling)
ABS_MAX_TARGET_HOURS = 96.0      # hard ceiling nobody can configure past (4 days before the reset)
DEFAULT_TARGET_PERCENT = 100.0   # the weekly % to be at the target (the modes and the forecast aim at it); 100 = the old behavior
MIN_TARGET_PERCENT = 50.0        # a goal below this is a typo, not a plan


# --------------------------------------------------------------------------
# small utilities
# --------------------------------------------------------------------------

def as_float(v, default=None):
    try:
        if v is None:
            return default
        return float(v)
    except (TypeError, ValueError):
        return default


def r(x, n):
    return None if x is None else round(x, n)


def read_json_safe(path):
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


def log_error(base_dir, msg):
    try:
        path = os.path.join(base_dir, "pace-forecast.log")
        if os.path.exists(path) and os.path.getsize(path) > LOG_MAX_BYTES:
            os.remove(path)
        with open(path, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (datetime.now().isoformat(), msg))
    except Exception:
        pass


def parse_iso_utc(ts):
    """Parse '2026-09-25T14:03:11.123Z' (or without fractional seconds) to epoch."""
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


def to_local(epoch):
    return datetime.fromtimestamp(epoch, tz=timezone.utc).astimezone()


# --------------------------------------------------------------------------
# lock
# --------------------------------------------------------------------------

def acquire_lock(base_dir):
    path = os.path.join(base_dir, "pace-forecast.lock")

    def try_create():
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode("ascii", errors="ignore"))
            os.close(fd)
            return True
        except OSError:
            return False

    try:
        os.makedirs(base_dir, exist_ok=True)
    except OSError:
        pass

    if try_create():
        return path
    try:
        age = time.time() - os.path.getmtime(path)
    except OSError:
        age = LOCK_MAX_AGE_S + 1
    if age > LOCK_MAX_AGE_S:
        try:
            os.remove(path)
        except OSError:
            pass
        if try_create():
            return path
    return None


def release_lock(lock_path):
    if lock_path:
        try:
            os.remove(lock_path)
        except OSError:
            pass


# --------------------------------------------------------------------------
# input readers
# --------------------------------------------------------------------------

def read_pace(base_dir):
    return read_json_safe(os.path.join(base_dir, "pace.json"))


def read_history(base_dir):
    path = os.path.join(base_dir, "pace-history.csv")
    rows = []
    if not os.path.exists(path):
        return rows
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                try:
                    fhr = row.get("five_hour_resets_at")
                    rows.append({
                        "ts": int(float(row["ts"])),
                        "week_used": float(row["week_used"]),
                        # empty = Claude Code did not report a 5-hour window in that row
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


def max_target_hours_setting(plan):
    """Cap of the target hours: "max_target_hours" in pace-plan.json, else DEFAULT_MAX_TARGET_HOURS; never above ABS_MAX_TARGET_HOURS."""
    v = as_float(plan.get("max_target_hours"), None)
    if v is None:
        v = DEFAULT_MAX_TARGET_HOURS
    return min(max(v, 0.0), ABS_MAX_TARGET_HOURS)


def target_hours_setting(plan):
    """Hours before the weekly reset at which the quota should be used up (the forecast target).
    PACE_TARGET_HOURS env var, else "target_hours" in pace-plan.json, else DEFAULT_TARGET_HOURS. 0 = old behavior.
    Capped by max_target_hours_setting (default 72, ceiling 96): 60 = Friday 09:00 for a Sunday 21:00 reset."""
    v = as_float(os.environ.get("PACE_TARGET_HOURS"), None)
    if v is None:
        v = as_float(plan.get("target_hours"), None)
    if v is None:
        v = DEFAULT_TARGET_HOURS
    return min(max(v, 0.0), max_target_hours_setting(plan))


def target_percent_setting(plan):
    """(percent, explicit): the weekly % to be at the target. PACE_TARGET_PERCENT env var, else "target_percent" in pace-plan.json, else
    DEFAULT_TARGET_PERCENT; clamped to MIN_TARGET_PERCENT..100. `explicit` tells whether the user set it (the legacy "target" key,
    which only fed need_rate, is then superseded)."""
    v = as_float(os.environ.get("PACE_TARGET_PERCENT"), None)
    if v is None:
        v = as_float(plan.get("target_percent"), None)
    if v is None:
        return DEFAULT_TARGET_PERCENT, False
    return min(max(v, MIN_TARGET_PERCENT), 100.0), True


def read_plan(base_dir):
    d = read_json_safe(os.path.join(base_dir, "pace-plan.json"))
    return d if isinstance(d, dict) else {}


# --------------------------------------------------------------------------
# activity index (10-minute bins over the last ACTIVITY_WINDOW_DAYS days)
# --------------------------------------------------------------------------

def iter_jsonl_files(root):
    for dirpath, _dirnames, filenames in os.walk(root):
        for fn in filenames:
            if fn.endswith(".jsonl"):
                yield os.path.join(dirpath, fn)


def scan_jsonl_tail(path, offset):
    """Read new lines from offset. Returns (new_offset, set_of_bins).
    Never advances past an incomplete trailing line."""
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
        bins.add(int(epoch) // TEN_MIN)
    return new_offset, bins


def history_rise_bins(history):
    bins = set()
    rows = sorted(history, key=lambda x: x["ts"])
    for i in range(1, len(rows)):
        prev, cur = rows[i - 1], rows[i]
        if prev["week_resets_at"] == cur["week_resets_at"] and cur["week_used"] > prev["week_used"]:
            bins.add(cur["ts"] // TEN_MIN)
        pf, cf = prev.get("five_hour_resets_at"), cur.get("five_hour_resets_at")
        if (pf and cf and pf == cf and cur["five_hour_used"] is not None and prev["five_hour_used"] is not None
                and cur["five_hour_used"] > prev["five_hour_used"]):
            bins.add(cur["ts"] // TEN_MIN)
    return bins


def update_activity_index(base_dir, now, history):
    idx_path = os.path.join(base_dir, "pace-activity.json")
    idx = read_json_safe(idx_path) or {}
    files_idx = idx.get("files") if isinstance(idx.get("files"), dict) else {}
    bins = set(idx.get("bins") or [])

    cutoff_bin = int((now - ACTIVITY_WINDOW_DAYS * 86400) // TEN_MIN)
    bins = {b for b in bins if b >= cutoff_bin}

    projects_root = os.path.join(base_dir, "projects")
    seen = set()
    if os.path.isdir(projects_root):
        for path in iter_jsonl_files(projects_root):
            seen.add(path)
            try:
                st = os.stat(path)
            except OSError:
                continue
            size, mtime = st.st_size, st.st_mtime
            prev = files_idx.get(path)
            if prev is not None and prev.get("size") == size:
                continue  # unchanged since last run
            offset = prev.get("offset", 0) if (prev is not None and size >= prev.get("size", 0)) else 0
            try:
                new_offset, file_bins = scan_jsonl_tail(path, offset)
            except OSError:
                continue
            bins |= {b for b in file_bins if b >= cutoff_bin}
            files_idx[path] = {"offset": new_offset, "size": size, "mtime": mtime}

    for p in list(files_idx.keys()):
        if p not in seen:
            del files_idx[p]

    bins |= {b for b in history_rise_bins(history) if b >= cutoff_bin}

    # final weekly use per week (key: resets_at), the anchor for the next week; shared with the peer
    weeks = {k: v for k, v in (idx.get("weeks") or {}).items() if as_float(v) is not None}
    for row in history:
        k = str(row["week_resets_at"])
        weeks[k] = max(as_float(weeks.get(k), 0.0), row["week_used"])
    weeks = {k: v for k, v in weeks.items() if int(float(k)) >= now - WEEKS_KEPT * WEEK_SECONDS}

    try:
        atomic_write_json(idx_path, {"files": files_idx, "bins": sorted(bins), "weeks": weeks})
    except Exception:
        pass
    return bins, weeks


def read_peer_bins(base_dir, cutoff_bin):
    d = read_json_safe(os.path.join(base_dir, "pace-activity-peer.json")) or {}
    return {b for b in (d.get("bins") or []) if isinstance(b, int) and b >= cutoff_bin}


def merged_weeks(base_dir, local_weeks):
    d = read_json_safe(os.path.join(base_dir, "pace-activity-peer.json")) or {}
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


def sync_peer(base_dir, now, cfg, local_bins, local_weeks):
    """Both machines spend the same quota, so the rate and the daily hours need the activity of both.
    The machine with pace-peer.json ({"ssh_host": ..., "ssh_exe": ...}) pulls the other machine's bins
    into its pace-activity-peer.json and pushes its own bins into the other machine's."""
    state_path = os.path.join(base_dir, "pace-peer-sync.json")
    state = read_json_safe(state_path) or {}
    if now - as_float(state.get("at"), 0.0) < PEER_SYNC_S:
        return
    atomic_write_json(state_path, {"at": int(now)})
    ssh = [cfg.get("ssh_exe") or "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", cfg["ssh_host"]]
    r = hidden.run(ssh + ["cat ~/.claude/pace-activity.json"], capture_output=True, timeout=30)
    if r.returncode != 0:
        raise RuntimeError("pull failed: " + r.stderr.decode("utf-8", "replace").strip()[:200])
    peer = json.loads(r.stdout.decode("utf-8-sig"))
    atomic_write_json(os.path.join(base_dir, "pace-activity-peer.json"),
                      {"bins": peer.get("bins") or [], "weeks": peer.get("weeks") or {},
                       "host": cfg["ssh_host"], "updated": int(now)})
    payload = json.dumps({"bins": sorted(local_bins), "weeks": local_weeks, "host": platform.node(),
                          "updated": int(now)}).encode("utf-8")
    remote = "cat > ~/.claude/pace-activity-peer.json.tmp && mv ~/.claude/pace-activity-peer.json.tmp ~/.claude/pace-activity-peer.json"
    r = hidden.run(ssh + [remote], input=payload, capture_output=True, timeout=30)
    if r.returncode != 0:
        raise RuntimeError("push failed: " + r.stderr.decode("utf-8", "replace").strip()[:200])


# --------------------------------------------------------------------------
# the forecast with the names and values of this plugin
# --------------------------------------------------------------------------

def plan_hours(plan):
    """What pace-plan.json says about the hours, as pace_math.project takes it (weekdays as 0 = Monday ... 6 = Sunday)."""
    def table(key):
        return plan[key] if isinstance(plan.get(key), dict) else {}

    def weekdays(key, default):
        return {i: as_float(table(key)[name], default) for i, name in enumerate(WEEKDAYS) if name in table(key)}
    return {"dates": {d: as_float(h, pace_math.DAY_HOURS) for d, h in table("dates").items()},
            "weekday_hours": weekdays("hours_per_weekday", pace_math.DAY_HOURS), "weekday_prior": weekdays("weekday_prior", 1.0)}


def runout_fields(runout, reset, now_local):
    return pace_math.runout_fields(runout, reset, now_local, to_local, DAYS, IDLE_UNITS)


def decide_mode(prev_mode, p50, p90, use_p90=True, goal=DEFAULT_TARGET_PERCENT):
    """The mode comes from the WEEKLY forecast only (rules/WORKING-RULES.md); the 5-hour window is shown separately and never enters it
    (a full 5-hour window only pauses work until it resets).
    use_p90=False (more than P90_DAYS before the reset): only the median decides; a tail that far out
    can still be corrected, since the forecast is redone every 10 minutes.
    goal = the weekly % to be at the target (target_percent, 100 = the old thresholds): every percent threshold of the forecast
    (80/85/95/100/105/110) is scaled by goal/100, so a 90% goal shifts PLENTY/NORMAL/TIGHT to 72/76.5/85.5/90/94.5/99."""
    return pace_math.decide_mode(MODES, prev_mode, p50, p90, use_p90, goal)


# --------------------------------------------------------------------------
# main computation
# --------------------------------------------------------------------------

def compute_forecast(base_dir, now=None):
    if now is None:
        now = time.time()

    pace = read_pace(base_dir)
    if pace is None:
        return None

    week_used = as_float(pace.get("week_used"), 0.0)
    five_hour_used = as_float(pace.get("five_hour_used"))  # None = Claude Code reports no 5-hour window; shown only, never part of the mode
    week_resets_at = int(as_float(pace.get("week_resets_at"), 0.0) or 0)

    plan = read_plan(base_dir)
    plan_used = os.path.exists(os.path.join(base_dir, "pace-plan.json"))
    target = as_float(plan.get("target"), DEFAULT_TARGET)  # legacy: the weekly % need_rate aims at (nothing else read it)
    goal, goal_set = target_percent_setting(plan)           # the weekly % to be at the target: modes, forecast and need_rate aim at it
    if goal_set:
        target = goal
    default_rate = as_float(plan.get("default_rate"), DEFAULT_RATE)
    target_hours = target_hours_setting(plan)
    target_at = int(week_resets_at - round(target_hours * 3600))  # forecast moment (reset - N hours)

    history = read_history(base_dir)
    prev_forecast = read_json_safe(os.path.join(base_dir, "pace-forecast.json")) or {}
    prev_mode = prev_forecast.get("mode")
    prev_mode_since = prev_forecast.get("mode_since")
    if prev_forecast.get("week_resets_at") != week_resets_at:
        prev_mode = prev_mode_since = None  # a new week decides afresh, no carry-over from the last one
    prev_prior_rate = prev_forecast.get("prior_rate")

    bins, local_weeks = update_activity_index(base_dir, now, history)
    peer_cfg = read_json_safe(os.path.join(base_dir, "pace-peer.json"))
    if isinstance(peer_cfg, dict) and peer_cfg.get("ssh_host"):
        try:
            sync_peer(base_dir, now, peer_cfg, bins, local_weeks)
        except Exception as e:
            log_error(base_dir, "peer sync: %r" % (e,))
    local_bin_count = len(bins)
    bins = bins | read_peer_bins(base_dir, int((now - ACTIVITY_WINDOW_DAYS * 86400) // TEN_MIN))
    activity_days = len({to_local(b * TEN_MIN).date() for b in bins})

    # last week: its final use anchors this week's forecast, its average rate is the rate prior
    last_total = last_week_total(merged_weeks(base_dir, local_weeks), week_resets_at)
    prev_reset = week_resets_at - WEEK_SECONDS
    last_hours = active_hours_between(bins, prev_reset - WEEK_SECONDS, prev_reset)
    last_rate = last_total / last_hours if (last_total and last_hours >= 10.0) else None

    # ---- rates (needed in both branches) ----
    week_start = week_resets_at - WEEK_SECONDS
    rates = pace_math.choose_rate(history, week_resets_at, week_used, week_start, now, bins, last_week=last_rate,
                                  prior=None if prev_prior_rate is None else as_float(prev_prior_rate, default_rate), default=default_rate)
    rate, rate_source, rate_recent, rate_week = rates["rate"], rates["source"], rates["recent"], rates["week"]

    prior_rate_out = rate if rate_source in ("blend", "recent", "week", "last_week") else prev_prior_rate

    data_section = {
        "history_rows": len(history),
        "activity_days": activity_days,
        "peer_only_bins": len(bins) - local_bin_count,
        "plan_used": plan_used,
    }

    if week_resets_at <= now:
        wu1 = r(week_used, 1)
        mode = "NORMAL"
        mode_since = now if prev_mode != "NORMAL" else (prev_mode_since or now)
        return {
            "updated": int(now),
            "week_used": week_used,
            "five_hour_used": five_hour_used,
            "week_resets_at": week_resets_at,
            "target_at": target_at, "target_hours": target_hours,
            "p10": wu1, "p50": wu1, "p90": wu1,
            "rate": r(rate, 4), "rate_recent": r(rate_recent, 4), "rate_week": r(rate_week, 4),
            "rate_source": rate_source,
            "active_hours_left": 0.0,
            "need_rate": None,
            "target": target, "target_percent": goal,
            "mode": mode, "mode_since": int(mode_since), "mode_reason": "week reset, waiting for new data",
            "prior_rate": r(prior_rate_out, 4),
            "data": data_section,
        }

    if target_at <= now:
        # Past the target (the last N hours before the reset): what is left would be lost, so spend it (PLENTY);
        wu1 = r(week_used, 1)
        mode, reason = "PLENTY", "past the target (reset -%gh): unused quota is lost" % target_hours
        mode_since = prev_mode_since if (mode == prev_mode and prev_mode_since is not None) else now
        return {
            "updated": int(now),
            "week_used": week_used,
            "five_hour_used": five_hour_used,
            "week_resets_at": week_resets_at,
            "target_at": target_at, "target_hours": target_hours,
            "p10": wu1, "p50": wu1, "p90": wu1,
            "rate": r(rate, 4), "rate_recent": r(rate_recent, 4), "rate_week": r(rate_week, 4),
            "rate_source": rate_source,
            "active_hours_left": 0.0,
            "need_rate": None,
            "target": target, "target_percent": goal,
            "mode": mode, "mode_since": int(mode_since), "mode_reason": reason,
            "prior_rate": r(prior_rate_out, 4),
            "data": data_section,
        }

    f = pace_math.project(now, target_at, week_resets_at, week_used, rate, rate_source, history, bins, to_local,
                          last_week=(last_total, last_hours) if last_total else None, **plan_hours(plan))
    p10, p50, p90, active_hours_left = f["p10"], f["p50"], f["p90"], f["active_hours_left"]
    if last_total:
        data_section["last_week_used"] = r(last_total, 1)
        data_section["anchor_weight"] = round(f["anchor_weight"], 2)
    data_section["pool_days"] = f["pool_days"]
    data_section["rate_days"] = f["rate_days"]
    data_section["persist_weight"] = round(f["persist_weight"], 2)
    data_section["persist_frac"] = round(f["persist_frac"], 2)
    data_section["today_worked_h"] = round(f["today_worked_h"], 1)

    need_rate = (target - week_used) / active_hours_left if active_hours_left >= 0.25 else None

    mode, reason = decide_mode(prev_mode, p50, p90,
                               use_p90=(target_at - now) <= P90_DAYS * 86400, goal=goal)
    mode_since = prev_mode_since if (mode == prev_mode and prev_mode_since is not None) else now

    return {
        "updated": int(now),
        "week_used": week_used,
        "five_hour_used": five_hour_used,
        "week_resets_at": week_resets_at,
        "target_at": target_at, "target_hours": target_hours,
        "p10": p10, "p50": p50, "p90": p90,
        "rate": r(rate, 4), "rate_recent": r(rate_recent, 4), "rate_week": r(rate_week, 4),
        "rate_source": rate_source,
        "active_hours_left": r(active_hours_left, 2),
        "need_rate": r(need_rate, 3),
        "target": target, "target_percent": goal,
        "mode": mode, "mode_since": int(mode_since), "mode_reason": reason,
        "prior_rate": r(prior_rate_out, 4),
        **runout_fields(f["runout"], week_resets_at, to_local(now)),   # past 100%: when the limit runs out and how long it stays empty
        "data": data_section,
    }


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def parse_args(argv):
    p = argparse.ArgumentParser()
    p.add_argument("--print", action="store_true", dest="do_print")
    p.add_argument("--selftest", action="store_true")
    p.add_argument("--rebuild", action="store_true")
    return p.parse_args(argv)


def main(argv=None):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    args = parse_args(argv if argv is not None else sys.argv[1:])

    if args.selftest:
        ok = run_selftest()
        sys.exit(0 if ok else 1)

    base_dir = os.path.expanduser("~/.claude")
    lock = acquire_lock(base_dir)
    if lock is None:
        sys.exit(0)

    result = None
    try:
        if args.rebuild:
            try:
                os.remove(os.path.join(base_dir, "pace-activity.json"))
            except OSError:
                pass
        result = compute_forecast(base_dir, now=time.time())
        if result is not None:
            atomic_write_json(os.path.join(base_dir, "pace-forecast.json"), result)
    except Exception:
        log_error(base_dir, "ERROR:\n" + traceback.format_exc())
    finally:
        release_lock(lock)

    if args.do_print:
        try:
            if result is not None:
                print(json.dumps(result))
            else:
                p = os.path.join(base_dir, "pace-forecast.json")
                if os.path.exists(p):
                    with open(p, encoding="utf-8-sig") as f:
                        print(f.read())
        except Exception:
            pass

    sys.exit(0)


# --------------------------------------------------------------------------
# selftest
# --------------------------------------------------------------------------

def _local_epoch(y, mo, d, h=0, mi=0, se=0):
    return time.mktime((y, mo, d, h, mi, se, 0, 0, -1))


def _write_pace(base, week_used, five_hour_used, week_resets_at, now):
    os.makedirs(base, exist_ok=True)
    atomic_write_json(os.path.join(base, "pace.json"), {
        "week_used": week_used, "five_hour_used": five_hour_used,
        "week_resets_at": int(week_resets_at), "updated": int(now),
    })


def _next_weekday_on_or_after(anchor, target_weekday):
    days_ahead = (target_weekday - anchor.weekday()) % 7
    return anchor + timedelta(days=days_ahead)


def _case_a():
    """no history and no transcripts -> default rate"""
    with tempfile.TemporaryDirectory(prefix="pace-selftest-a-") as base:
        now = time.time()
        _write_pace(base, week_used=10.0, five_hour_used=5.0, week_resets_at=now + 3 * 86400, now=now)
        res = compute_forecast(base, now=now)
        ok = (res is not None and res["rate_source"] == "default"
              and abs(res["rate"] - DEFAULT_RATE) < 1e-9
              and res["rate_recent"] is None and res["rate_week"] is None
              and res["p50"] >= res["week_used"])
        detail = "" if ok else "res=%r" % (res,)
        return ok, detail


def _case_b():
    """steady 2%/h during 10h/day for 4 days, mid-week -> p50 near arithmetic expectation"""
    with tempfile.TemporaryDirectory(prefix="pace-selftest-b-") as base:
        anchor = date(2027, 1, 1)
        wed = _next_weekday_on_or_after(anchor, 2)  # Wednesday
        now = _local_epoch(wed.year, wed.month, wed.day, 12, 0, 0)
        reset = now + 2 * 86400  # keeps week_start well before the 4 sample days
        _write_pace(base, week_used=80.0, five_hour_used=10.0, week_resets_at=reset, now=now)

        bins = []
        start_day = wed - timedelta(days=4)
        for i in range(4):
            d = start_day + timedelta(days=i)
            for hour in range(9, 19):
                for minute in (0, 10, 20, 30, 40, 50):
                    ep = _local_epoch(d.year, d.month, d.day, hour, minute, 0)
                    bins.append(int(ep) // TEN_MIN)
        atomic_write_json(os.path.join(base, "pace-activity.json"), {"files": {}, "bins": sorted(set(bins))})

        res = compute_forecast(base, now=now)
        naive = res["week_used"] + res["rate"] * res["active_hours_left"]
        tol = max(1.0, 0.25 * naive)
        ok = (res is not None and res["rate_source"] == "week"
              and abs(res["rate"] - 2.0) < 0.05
              and abs(res["p50"] - naive) <= tol)
        detail = "" if ok else "res=%r naive=%.2f" % (res, naive)
        return ok, detail


def _case_c():
    """a plan with Sunday 0 lowers p50 versus no plan"""
    anchor = date(2027, 1, 1)
    thu = _next_weekday_on_or_after(anchor, 3)  # Thursday
    now = _local_epoch(thu.year, thu.month, thu.day, 10, 0, 0)
    reset = now + 5 * 86400  # spans a full Sunday

    with tempfile.TemporaryDirectory(prefix="pace-selftest-c1-") as base_a:
        _write_pace(base_a, week_used=20.0, five_hour_used=5.0, week_resets_at=reset, now=now)
        res_a = compute_forecast(base_a, now=now)

    with tempfile.TemporaryDirectory(prefix="pace-selftest-c2-") as base_b:
        _write_pace(base_b, week_used=20.0, five_hour_used=5.0, week_resets_at=reset, now=now)
        with open(os.path.join(base_b, "pace-plan.json"), "w", encoding="utf-8") as f:
            json.dump({"hours_per_weekday": {"sun": 0}}, f)
        res_b = compute_forecast(base_b, now=now)

    with tempfile.TemporaryDirectory(prefix="pace-selftest-c3-") as base_c:
        _write_pace(base_c, week_used=20.0, five_hour_used=5.0, week_resets_at=reset, now=now)
        with open(os.path.join(base_c, "pace-plan.json"), "w", encoding="utf-8") as f:
            json.dump({"weekday_prior": {"sun": 0.3}}, f)
        res_c = compute_forecast(base_c, now=now)

    ok = (res_a is not None and res_b is not None and res_c is not None
          and res_b["p50"] < res_c["p50"] < res_a["p50"])
    detail = "" if ok else "res_a=%r res_b=%r res_c=%r" % (res_a, res_b, res_c)
    return ok, detail


def _case_g():
    """a weekday without samples draws from all finished days; the oldest (cut-short) day is left out"""
    with tempfile.TemporaryDirectory(prefix="pace-selftest-g-") as base:
        anchor = date(2027, 1, 1)
        sat = _next_weekday_on_or_after(anchor, 5)  # Saturday
        now = _local_epoch(sat.year, sat.month, sat.day, 8, 0, 0)
        reset = _local_epoch(sat.year, sat.month, sat.day, 23, 0, 0)
        _write_pace(base, week_used=30.0, five_hour_used=5.0, week_resets_at=reset, now=now)
        bins = []
        for i in range(5, 0, -1):  # Mon..Fri, 10 h each; Monday only from 15:00 (cut short)
            d = sat - timedelta(days=i)
            for hour in range(15 if i == 5 else 9, 19):
                for minute in (0, 10, 20, 30, 40, 50):
                    bins.append(int(_local_epoch(d.year, d.month, d.day, hour, minute, 0)) // TEN_MIN)
        atomic_write_json(os.path.join(base, "pace-activity.json"), {"files": {}, "bins": sorted(set(bins))})
        res = compute_forecast(base, now=now)
        naive = res["week_used"] + res["rate"] * 10.0
        ok = (res["data"]["pool_days"] == 4 and abs(res["active_hours_left"] - 10.0) < 0.5
              and abs(res["p50"] - naive) < 1.5 and res["p10"] < res["p50"] < res["p90"])
        detail = "" if ok else "res=%r naive=%.2f" % (res, naive)
        return ok, detail


def _case_i():
    """today's own pace so far overrides a low weekday prior for the rest of today"""
    anchor = date(2027, 1, 1)
    sun = _next_weekday_on_or_after(anchor, 6)
    now = _local_epoch(sun.year, sun.month, sun.day, 11, 0, 0)
    reset = _local_epoch(sun.year, sun.month, sun.day, 21, 0, 0)

    def run(worked_today):
        with tempfile.TemporaryDirectory(prefix="pace-selftest-i-") as base:
            _write_pace(base, week_used=60.0, five_hour_used=10.0, week_resets_at=reset, now=now)
            with open(os.path.join(base, "pace-plan.json"), "w", encoding="utf-8") as f:
                json.dump({"weekday_prior": {"sun": 0.3}}, f)
            bins = []
            for i in range(5, 0, -1):
                d = sun - timedelta(days=i)
                for hour in range(8, 21):
                    for minute in (0, 10, 20, 30, 40, 50):
                        bins.append(int(_local_epoch(d.year, d.month, d.day, hour, minute, 0)) // TEN_MIN)
            if worked_today:
                for hour in range(8, 11):
                    for minute in (0, 10, 20, 30, 40, 50):
                        bins.append(int(_local_epoch(sun.year, sun.month, sun.day, hour, minute, 0)) // TEN_MIN)
            atomic_write_json(os.path.join(base, "pace-activity.json"), {"files": {}, "bins": sorted(set(bins))})
            return compute_forecast(base, now=now)

    idle, busy = run(False), run(True)
    ok = idle["active_hours_left"] < 4.0 and 5.0 < busy["active_hours_left"] <= 10.0 and busy["p50"] > idle["p50"]
    return ok, "" if ok else "idle=%r busy=%r" % (idle, busy)


def _case_j():
    """near the reset the current work stretch is carried forward, and the range narrows"""
    anchor = date(2027, 1, 1)
    day = _next_weekday_on_or_after(anchor, 6)
    reset = _local_epoch(day.year, day.month, day.day, 21, 0, 0)

    def run(now_hour):
        now = _local_epoch(day.year, day.month, day.day, now_hour, 0, 0)
        with tempfile.TemporaryDirectory(prefix="pace-selftest-j-") as base:
            _write_pace(base, week_used=60.0, five_hour_used=10.0, week_resets_at=reset, now=now)
            bins = []
            for i in range(5, 0, -1):  # past days: mornings only
                d = day - timedelta(days=i)
                for hour in range(8, 12):
                    for minute in (0, 10, 20, 30, 40, 50):
                        bins.append(int(_local_epoch(d.year, d.month, d.day, hour, minute, 0)) // TEN_MIN)
            for hour in range(8, now_hour):  # today: working since 08:00 without a break
                for minute in (0, 10, 20, 30, 40, 50):
                    bins.append(int(_local_epoch(day.year, day.month, day.day, hour, minute, 0)) // TEN_MIN)
            atomic_write_json(os.path.join(base, "pace-activity.json"), {"files": {}, "bins": sorted(set(bins))})
            return compute_forecast(base, now=now)

    early, late = run(11), run(19)
    ok = (late["active_hours_left"] > 1.5 and late["data"]["persist_weight"] > 0.9
          and (late["p90"] - late["p10"]) < (early["p90"] - early["p10"]))
    return ok, "" if ok else "early=%r late=%r" % (early, late)


def _case_k():
    """past 100%: run-out time and idle minutes before the reset"""
    anchor = date(2027, 1, 1)
    day = _next_weekday_on_or_after(anchor, 6)
    now = _local_epoch(day.year, day.month, day.day, 19, 0, 0)
    reset = _local_epoch(day.year, day.month, day.day, 21, 0, 0)
    flat = lambda wd: [1.0 / 24.0] * 24
    even = runout_time(now, reset, 86.0, 102.0, {day: 10.0}, flat, 1.0, to_local)  # 14/16 of 2 h -> 20:45
    under = runout_time(now, reset, 86.0, 99.0, {day: 10.0}, flat, 1.0, to_local)
    over = runout_time(now, reset, 100.5, 104.0, {day: 10.0}, flat, 0.5, to_local)
    f = runout_fields(even, reset, to_local(now))
    tomorrow = runout_fields(now + 86400 + 3600, now + 86400 + 3600 + 5400, to_local(now))
    ok = (abs(even - (now + 105 * 60)) < 1 and under is None and over == now
          and f["runout_label"] == "20:45" and f["idle_min"] == 15 and f["idle_label"] == "15m"
          and tomorrow["runout_label"] == "Mon 20:00" and tomorrow["idle_label"] == "1h30m")
    return ok, "" if ok else "even=%r f=%r tomorrow=%r" % (even, f, tomorrow)


def _case_l():
    """new week: last week's total (from the peer too) anchors the forecast, no TIGHT carried over"""
    anchor_d = date(2027, 1, 1)
    day = _next_weekday_on_or_after(anchor_d, 6)
    reset = _local_epoch(day.year, day.month, day.day, 21, 0, 0)
    now = reset + 600
    with tempfile.TemporaryDirectory(prefix="pace-selftest-l-") as base:
        _write_pace(base, week_used=0.0, five_hour_used=5.0, week_resets_at=reset + WEEK_SECONDS, now=now)
        bins = []
        for i in range(4, 0, -1):  # four heavy days at the end of last week: 16 h each
            d = day - timedelta(days=i)
            for hour in range(6, 22):
                for minute in (0, 10, 20, 30, 40, 50):
                    bins.append(int(_local_epoch(d.year, d.month, d.day, hour, minute, 0)) // TEN_MIN)
        atomic_write_json(os.path.join(base, "pace-activity.json"), {"files": {}, "bins": sorted(set(bins))})
        atomic_write_json(os.path.join(base, "pace-activity-peer.json"), {"bins": [], "weeks": {str(int(reset)): 99.0}})
        atomic_write_json(os.path.join(base, "pace-forecast.json"), {
            "mode": "TIGHT", "mode_since": int(reset - 86400), "prior_rate": 2.5, "week_resets_at": reset})
        res = compute_forecast(base, now=now)
    ok = (res["data"].get("last_week_used") == 99.0 and res["rate_source"] == "last_week"
          and 85 <= res["p50"] <= 110 and "held" not in res["mode_reason"]
          and "median only" in res["mode_reason"]
          and decide_mode(None, 99.0, 112.0, use_p90=False)[0] == "NORMAL"
          and decide_mode(None, 104.0, 115.0, use_p90=False)[0] == "NORMAL"
          and decide_mode("TIGHT", 98.0, 110.0, use_p90=False)[0] == "NORMAL"
          and decide_mode("TIGHT", 102.0, 110.0, use_p90=False)[0] == "TIGHT"
          and decide_mode(None, 99.0, 112.0, use_p90=True)[0] == "TIGHT"
          and decide_mode(None, 78.0, 104.0, use_p90=False)[0] == "PLENTY")
    return ok, "" if ok else "res=%r" % (res,)


def _case_h():
    """day-to-day swing of the rate is measured from the history once there are enough days"""
    anchor = date(2027, 1, 1)
    mon = _next_weekday_on_or_after(anchor, 0)
    now = _local_epoch(mon.year, mon.month, mon.day, 12, 0, 0) + 7 * 86400
    reset = now + 86400
    bins, history, used = [], [], 0.0
    for i in range(6):  # six finished days, 10 active hours each, 5 / 10 / 15 % per day
        d = mon + timedelta(days=i)
        for hour in range(9, 19):
            for minute in (0, 10, 20, 30, 40, 50):
                bins.append(int(_local_epoch(d.year, d.month, d.day, hour, minute, 0)) // TEN_MIN)
        used += (5.0, 10.0, 15.0)[i % 3]
        history.append({"ts": int(_local_epoch(d.year, d.month, d.day, 20, 0, 0)), "week_used": used,
                        "five_hour_used": 0.0, "week_resets_at": int(reset), "five_hour_resets_at": None})
    ratios = daily_rate_ratios(history, set(bins), now, to_local)
    ok = len(ratios) == 5 and abs(sum(ratios) / len(ratios) - 1.0) < 1e-9 and max(ratios) > 1.3
    return ok, "" if ok else "ratios=%r" % (ratios,)


def _case_d():
    """hysteresis: p50 82 keeps a previous PLENTY, but a fresh read does not enter PLENTY"""
    now = time.time()
    reset = now + 60  # future, but negligible remaining active hours

    with tempfile.TemporaryDirectory(prefix="pace-selftest-d1-") as base1:
        _write_pace(base1, week_used=82.0, five_hour_used=50.0, week_resets_at=reset, now=now)
        atomic_write_json(os.path.join(base1, "pace-forecast.json"), {
            "mode": "PLENTY", "mode_since": int(now - 3600), "prior_rate": None, "week_resets_at": int(reset),
        })
        res1 = compute_forecast(base1, now=now)
    ok1 = res1 is not None and res1["mode"] == "PLENTY" and res1["mode_since"] == int(now - 3600)

    with tempfile.TemporaryDirectory(prefix="pace-selftest-d2-") as base2:
        _write_pace(base2, week_used=82.0, five_hour_used=50.0, week_resets_at=reset, now=now)
        res2 = compute_forecast(base2, now=now)
    ok2 = res2 is not None and res2["mode"] != "PLENTY"

    ok = ok1 and ok2
    detail = "" if ok else "res1=%r res2=%r" % (res1, res2)
    return ok, detail


def _case_e():
    """five_hour_used 85 with a weekly forecast on track -> NOT TIGHT (the 5-hour window never enters the mode)"""
    with tempfile.TemporaryDirectory(prefix="pace-selftest-e-") as base:
        now = time.time()
        _write_pace(base, week_used=50.0, five_hour_used=85.0, week_resets_at=now + 2 * 86400, now=now)
        res = compute_forecast(base, now=now)
        ok = (res is not None and res["mode"] != "TIGHT" and res["five_hour_used"] == 85.0
              and "5h" not in res["mode_reason"])
        detail = "" if ok else "res=%r" % (res,)
        return ok, detail


def _case_f_reset_passed():
    """bonus: week_resets_at already in the past -> flat p10=p50=p90=week_used, NORMAL"""
    with tempfile.TemporaryDirectory(prefix="pace-selftest-f-") as base:
        now = time.time()
        _write_pace(base, week_used=37.5, five_hour_used=1.0, week_resets_at=now - 10, now=now)
        res = compute_forecast(base, now=now)
        ok = (res is not None and res["p10"] == res["p50"] == res["p90"] == round(37.5, 1)
              and res["mode"] == "NORMAL")
        detail = "" if ok else "res=%r" % (res,)
        return ok, detail


def _case_m():
    now = _local_epoch(2026, 10, 21, 12)
    reset = _local_epoch(2026, 10, 25, 2)
    res = {}
    for n in ("0", "5"):
        os.environ["PACE_TARGET_HOURS"] = n
        with tempfile.TemporaryDirectory() as base:
            _write_pace(base, week_used=40.0, five_hour_used=10.0, week_resets_at=reset, now=now)
            res[n] = compute_forecast(base, now=now)
    a, b = res["0"], res["5"]
    ok = (a["target_at"] == reset and b["target_at"] == reset - 5 * 3600
          and b["active_hours_left"] <= a["active_hours_left"] and b["p50"] <= a["p50"] + 1.0)
    return ok, "n0 target=%s p50=%s h=%s | n5 target=%s p50=%s h=%s" % (
        a["target_at"], a["p50"], a["active_hours_left"], b["target_at"], b["p50"], b["active_hours_left"])


def _case_n():
    reset = _local_epoch(2026, 10, 25, 2)
    now = reset - 3 * 3600  # inside the last 5 hours
    os.environ["PACE_TARGET_HOURS"] = "5"
    out = []
    for fh in (10.0, 85.0):
        with tempfile.TemporaryDirectory() as base:
            _write_pace(base, week_used=95.0, five_hour_used=fh, week_resets_at=reset, now=now)
            out.append(compute_forecast(base, now=now)["mode"])
    return out == ["PLENTY", "PLENTY"], "modes=%s" % out


def _case_o():
    """five_hour_used None (no 5-hour window reported) -> shown as null, the reason names no 5h"""
    with tempfile.TemporaryDirectory(prefix="pace-selftest-o-") as base:
        now = time.time()
        _write_pace(base, week_used=50.0, five_hour_used=None, week_resets_at=now + 2 * 86400, now=now)
        res = compute_forecast(base, now=now)
        ok = (res is not None and res["five_hour_used"] is None and res["mode"] != "TIGHT"
              and "5h" not in res["mode_reason"])
        return ok, "" if ok else "res=%r" % (res,)


def _case_p():
    """target_percent scales the percent thresholds of the modes (100 = the old ones); the target hours reach 60 (Friday 09:00)"""
    d100 = [decide_mode(None, 91.0, 95.0)[0], decide_mode(None, 75.0, 85.0)[0]]
    d90 = [decide_mode(None, 91.0, 95.0, goal=90.0)[0], decide_mode(None, 75.0, 85.0, goal=90.0)[0]]
    saved = os.environ.pop("PACE_TARGET_HOURS", None)
    try:
        h60, hcap = target_hours_setting({"target_hours": 60}), target_hours_setting({"target_hours": 200, "max_target_hours": 500})
    finally:
        if saved is not None:
            os.environ["PACE_TARGET_HOURS"] = saved
    ok = d100 == ["NORMAL", "PLENTY"] and d90 == ["TIGHT", "NORMAL"] and h60 == 60.0 and hcap == ABS_MAX_TARGET_HOURS
    return ok, "goal100=%s goal90=%s hours60=%s cap=%s" % (d100, d90, h60, hcap)


def run_selftest():
    cases = [
        ("a: no data -> default rate", _case_a),
        ("b: steady 2%/h, 10h/day -> p50 near expectation", _case_b),
        ("c: plan Sunday=0 < Sunday prior 0.3 < no plan", _case_c),
        ("d: hysteresis keeps PLENTY / fresh does not enter PLENTY", _case_d),
        ("e: five_hour_used 85 -> not TIGHT (weekly only)", _case_e),
        ("f: week reset already passed -> flat/NORMAL", _case_f_reset_passed),
        ("g: weekday without data draws from all days, cut-short day left out", _case_g),
        ("h: day-to-day rate swing measured from history", _case_h),
        ("i: today's pace so far overrides a low weekday prior", _case_i),
        ("j: near the reset the current stretch carries forward, range narrows", _case_j),
        ("k: past 100% -> run-out time and idle minutes", _case_k),
        ("l: new week anchored on last week's total, no mode carried over", _case_l),
        ("m: target = reset - N h; N=0 identical to the reset forecast", _case_m),
        ("n: past the target -> PLENTY (also with a full 5h window)", _case_n),
        ("o: no 5-hour window reported -> no 5h in the reason", _case_o),
        ("p: target_percent scales the mode thresholds, target hours up to 60 (cap 96)", _case_p),
    ]
    all_ok = True
    saved = os.environ.get("PACE_TARGET_HOURS")
    os.environ["PACE_TARGET_HOURS"] = "0"  # a-l check the old at-the-reset behavior
    for name, fn in cases:
        try:
            ok, detail = fn()
        except Exception:
            ok, detail = False, traceback.format_exc()
        all_ok = all_ok and ok
        print("%s %s%s" % ("PASS" if ok else "FAIL", name, ("" if ok else " -- " + detail)))
    if saved is None:
        os.environ.pop("PACE_TARGET_HOURS", None)
    else:
        os.environ["PACE_TARGET_HOURS"] = saved
    return all_ok


if __name__ == "__main__":
    main()
