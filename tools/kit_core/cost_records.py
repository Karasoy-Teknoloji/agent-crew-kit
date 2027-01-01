"""Daily and hourly cost records out of the file sums of cost_scan.py, and their history on disk.

Claude Code deletes old transcripts, so the history is kept in two files with one JSON object per line and a fresh scan is merged into it: a day or
an hour whose transcripts are gone keeps its stored row.

  day    {"v": version, <day>, usd and tokens, <adv>, <main>, <sub>, "model": {..}, <type>: {..}, <project>: {..}, <session>: {id: usd},
         <agent_runs>, <unpriced>, <effort>: {<main>/<sub>: {"model|effort": bucket}}}, zero values left out
  hour   {"h": UTC hour, <hour>: label, "usd", <main>, <sub>, <adv>, "model": {model: usd}, <effort>: {<main>/<sub>: {"model|effort": usd}}}

Values a side passes: paths, the version of its daily rows, the days of hours to keep, the zone, and its names `n`: those of cost_scan.py (main
also names the type of a main conversation), and the attributes sub, project, session, agent_runs, runs and days (in the status cache).
"""
import datetime
import json
import os
import shutil
import time
from collections import defaultdict

from kit_core.cost_scan import write_private

TOKENS = ("in", "out", "cr", "cw5", "cw1h")


def _line(row):
    return json.dumps(row, ensure_ascii=False, separators=(",", ":"))


def _write_when_changed(path, text):
    try:
        with open(path, encoding="utf-8") as f:
            if f.read() == text:
                return
    except OSError:
        pass
    write_private(path, text)


# ---- days

def bucket():
    return {"usd": 0.0, "n": 0, "in": 0, "out": 0, "cr": 0, "cw5": 0, "cw1h": 0}


def add_sums(k, a):
    k["n"] += a[0]
    k["in"] += a[1]
    k["out"] += a[2]
    k["cr"] += a[3]
    k["cw5"] += a[4]
    k["cw1h"] += a[5]
    k["usd"] += a[6]


def _new_day(d, version, n):
    r = bucket()
    r.update({"v": version, n.day: d, n.adv: {"usd": 0.0, "n": 0}, n.main: bucket(), n.sub: bucket(),
              "model": {}, n.type: {}, n.project: {}, n.session: defaultdict(float), n.agent_runs: 0, n.unpriced: 0})
    if n.effort:
        r[n.effort] = {n.main: {}, n.sub: {}}
    return r


def build_days(files, version, n):
    """{day: record} of the file sums."""
    days = {}
    for F in files.values():
        if not F[n.day]:
            continue
        type_ = n.main if F[n.main] else (F[n.type] or n.unknown)
        group = n.main if F[n.main] else n.sub
        for d, G in F[n.day].items():
            R = days.get(d)
            if R is None:
                R = days[d] = _new_day(d, version, n)
            upper = [R, R[group], R[n.type].setdefault(type_, bucket()), R[n.project].setdefault(F["proj"], bucket())]
            for m, a in G["model"].items():
                for k in upper:
                    add_sums(k, a)
                add_sums(R["model"].setdefault(m, bucket()), a)
                R[n.session][F["sid"]] += a[6]
            if n.effort:
                for ek, b in (G.get(n.effort) or {}).items():
                    add_sums(R[n.effort][group].setdefault(ek, bucket()), b)
            for am, (calls, usd, *tokens) in G[n.adv].items():
                for k in upper:
                    k["usd"] += usd
                km = R["model"].setdefault(am, bucket())
                km["usd"] += usd
                for key, v in zip(TOKENS, tokens):
                    km[key] += v   # advisor tokens count under the advisor's model only, not in the totals
                R[n.adv]["usd"] += usd
                R[n.adv]["n"] += calls
                R[n.session][F["sid"]] += usd
        if not F[n.main] and F[n.first] in days:
            R = days[F[n.first]]
            R[n.agent_runs] += 1
            R[n.type].setdefault(type_, bucket())[n.runs] = R[n.type][type_].get(n.runs, 0) + 1
        if F[n.unpriced]:
            days[sorted(F[n.day])[0]][n.unpriced] += F[n.unpriced]
    return {d: clean(R, ("v", n.day)) for d, R in days.items()}


def clean(o, keep):
    """Round; drop zero values and empty groups (the keys in `keep` stay)."""
    if isinstance(o, dict):
        out = {}
        for k, v in o.items():
            v = clean(v, keep)
            if k in keep:
                out[k] = v
            elif isinstance(v, (dict,)) and not v:
                continue
            elif isinstance(v, (int, float)) and not isinstance(v, bool) and v == 0:
                continue
            else:
                out[k] = v
        return out
    if isinstance(o, float):
        return round(o, 6)
    return o


def read_days(path, n):
    """{day: stored record}; broken lines are left out."""
    d = {}
    try:
        with open(path, encoding="utf-8") as f:
            for s in f:
                s = s.strip()
                if not s:
                    continue
                try:
                    r = json.loads(s)
                except ValueError:
                    continue
                if isinstance(r, dict) and r.get(n.day):
                    d[r[n.day]] = r
    except OSError:
        pass
    return d


def merge_days(stored, scanned, today, version, again=False, keep=()):
    """Stored daily rows + a fresh scan: (day -> record, changed, kept). When a past day scans lower than the stored row (transcripts were
    deleted) the stored row is kept. Today, a row of an older version and `again` always take the scan, except the days in `keep` (only with
    again: days whose transcripts are partly deleted, a scan would undercount them)."""
    out = {}
    changed = kept = 0
    for d in set(stored) | set(scanned):
        s, x = stored.get(d), scanned.get(d)
        if x is None:
            out[d] = s
        elif s is None:
            out[d] = x
            changed += 1
        elif again and d in keep and d != today:
            out[d] = s
            kept += 1
        elif again or d == today or s.get("v", 0) < version or x.get("usd", 0) >= s.get("usd", 0) - 0.005:
            out[d] = x
            if abs(x.get("usd", 0) - s.get("usd", 0)) > 1e-6:
                changed += 1
        else:
            out[d] = s
            kept += 1
    return out, changed, kept


def missing_days(stored, projects, n):
    """Stored days that cannot be recomputed completely: a session recorded in the day has no transcript any more (main file or session folder)."""
    present = set()
    if os.path.isdir(projects):
        for project in os.listdir(projects):
            folder = os.path.join(projects, project)
            if os.path.isdir(folder):
                for name in os.listdir(folder):
                    present.add(name[:-6] if name.endswith(".jsonl") else name)
    return {d for d, r in stored.items() if any(sid not in present for sid in (r.get(n.session) or {}))}


def _day_lines(days):
    return "\n".join(_line(days[d]) for d in sorted(days)) + "\n"


def save_days(path, days, backup):
    """Write the daily file and keep the one before it as `backup`; folder and files are readable by their owner only."""
    text = _day_lines(days)
    folder = os.path.dirname(path)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    os.chmod(folder, 0o700)
    if os.path.exists(path):
        shutil.copyfile(path, backup)
        os.chmod(backup, 0o600)
    write_private(path, text)
    os.chmod(path, 0o600)


def refresh_days(path, days):
    """Write the same rows without the backup, and nothing when they are on disk already."""
    if days:
        _write_when_changed(path, _day_lines(days))


# ---- hours

def build_hours(files, n):
    """{UTC hour: record} of the file sums. Hour = epoch // 3600 (the local hour for zones a whole number of hours off)."""
    S = {}
    for F in files.values():
        group = n.main if F[n.main] else n.sub
        for hk, H in (F.get(n.hour) or {}).items():
            if n.effort:
                models, adv, efforts = H
            else:
                (models, adv), efforts = H, None
            R = S.get(int(hk))
            if R is None:
                R = S[int(hk)] = {"usd": 0.0, n.main: 0.0, n.sub: 0.0, n.adv: 0.0, "model": {}}
                if n.effort:
                    R[n.effort] = {}
            if efforts:
                E = R[n.effort].setdefault(group, {})
                for ek, v in efforts.items():
                    E[ek] = E.get(ek, 0.0) + v
            t = sum(models.values())
            R["usd"] += t
            R[group] += t
            R[n.adv] += adv
            for m, v in models.items():
                R["model"][m] = R["model"].get(m, 0.0) + v
    for R in S.values():
        for k in ("usd", n.main, n.sub, n.adv):
            R[k] = round(R[k], 6)
        R["model"] = {m: round(v, 6) for m, v in R["model"].items() if v}
        if n.effort:
            R[n.effort] = {g: {k: round(v, 6) for k, v in E.items() if v} for g, E in R[n.effort].items()}
    return S


def hour_label(h, tz):
    return datetime.datetime.fromtimestamp(h * 3600, tz).strftime("%Y-%m-%dT%H")


def read_hours(path):
    d = {}
    try:
        with open(path, encoding="utf-8") as f:
            for s in f:
                try:
                    r = json.loads(s)
                    h = int(r["h"])
                except (ValueError, KeyError, TypeError):
                    continue
                d[h] = r
    except OSError:
        pass
    return d


def merge_hours(stored, scanned, now_h, days, tz, again=False, keep=()):
    """The last `days` days. A fresh scan overwrites the stored row; an old hour whose transcript was deleted (scan lower than stored) keeps
    the stored row. The last 48 hours always come from the scan. again: every hour that has a scan takes it (stored duplicates are dropped),
    except the hours of the days in `keep` (partly deleted transcripts)."""
    start = now_h - days * 24
    out = {}
    for h in set(stored) | set(scanned):
        if h < start:
            continue
        s, x = stored.get(h), scanned.get(h)
        if x is None:
            out[h] = s
        elif again and h <= now_h - 48 and hour_label(h, tz)[:10] in keep:
            out[h] = s
        elif again or s is None or h > now_h - 48 or x.get("usd", 0) >= s.get("usd", 0) - 0.005:
            out[h] = dict(x, h=h)
        else:
            out[h] = s
    return out


def write_hours(path, hours, tz, n):
    """Write the hourly file, zero values left out; nothing when its content is the same."""
    whole = ("h", n.hour, "model", n.effort)
    lines = []
    for h in sorted(hours):
        r = dict(hours[h])
        r["h"] = h
        r[n.hour] = hour_label(h, tz)
        lines.append(_line({k: v for k, v in r.items() if k in whole or (isinstance(v, (int, float)) and v != 0)}))
    _write_when_changed(path, "\n".join(lines) + "\n" if lines else "")


# ---- what the status line reads

def write_status(path, days, hours, tz, n):
    """{"t": now, <days>: {day: usd} of 32 days, "e": first hour known, <hour>: {UTC hour: usd} of 31 days}."""
    today = datetime.datetime.now(tz).date()
    usd = {}
    for i in range(32):
        d = (today - datetime.timedelta(days=i)).isoformat()
        r = days.get(d)
        if r:
            usd[d] = round(r.get("usd", 0.0), 4)
    now_h = int(time.time() // 3600)
    recent = {str(h): round(r.get("usd", 0.0), 4) for h, r in hours.items() if h > now_h - 31 * 24 and r.get("usd")}
    write_private(path, json.dumps({"t": time.time(), n.days: usd, "e": min(hours) if hours else None, n.hour: recent}, separators=(",", ":")))
