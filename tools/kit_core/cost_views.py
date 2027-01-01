"""Views over the daily and hourly cost records of cost_records.py: by day, week, month and year, and rolling windows. Numbers only: a side
turns them into its texts and tables.

  view     {<period>: word, <lines>: [line, ...], <summary>: {...}}; empty periods are never produced
  window   the last 24 hours, 7 days, ...: {<label>, <window_days>, "usd", <main>/<sub>: {"usd"}, <advisor>: {"usd", "n"}, "model": {model: {"usd"}},
           <hour_count>, <completed_usd>: the part taken from daily totals because it is older than the hourly record}

Values a side passes: its four words for the periods (day, week, month, year), its seven day names, the four notes of a summary, whether the
groups of a line carry their tokens, and its names `n`: those of cost_records.py, and the attributes
  of a view     period lines summary
  of a line     label start end active_days partial usd_day request hit session_count advisor top_sessions date unpriced_token
  of a summary  period_count full_period_count no_full_period total_usd avg_active_day_usd avg_period_usd avg_period_note busiest cheapest
                cheapest_note pool_count
  of all views  created time_zone today note scope first_day last_day
  of a window   window_days hour_count completed_usd
"""
import datetime
import os
import re
from collections import defaultdict

TOKENS = ("in", "out", "cr", "cw5", "cw1h")


# ---- periods

def week_key(d):
    y, w, _ = d.isocalendar()
    return "%d-W%02d" % (y, w)


def period_limits(period, d, periods):
    """(first, last) day of the period of the date `d`."""
    day, week, month, _year = periods
    if period == day:
        return d, d
    if period == week:
        start = d - datetime.timedelta(days=d.weekday())
        return start, start + datetime.timedelta(days=6)
    if period == month:
        start = d.replace(day=1)
        following = (start.replace(day=28) + datetime.timedelta(days=4)).replace(day=1)
        return start, following - datetime.timedelta(days=1)
    return datetime.date(d.year, 1, 1), datetime.date(d.year, 12, 31)


def period_key(period, d, periods):
    day, week, month, _year = periods
    if period == day:
        return d.isoformat()
    if period == week:
        return week_key(d)
    if period == month:
        return d.strftime("%Y-%m")
    return str(d.year)


def period_label(period, start, end, periods, day_names):
    day, week, month, _year = periods
    if period == day:
        return "%s %s" % (start.strftime("%d.%m"), day_names[start.weekday()])
    if period == week:
        return "%s (%s–%s)" % (week_key(start), start.strftime("%d.%m"), end.strftime("%d.%m"))
    if period == month:
        return start.strftime("%Y-%m")
    return str(start.year)


# ---- short names

def short_model(m):
    mm = re.match(r"claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?$", m)
    if not mm:
        return m
    s = mm.group(1).capitalize() + " " + mm.group(2)
    return s + "." + mm.group(3) if mm.group(3) else s


def short_project(p):
    """Claude Code names a project folder after its working directory with every non-alphanumeric character replaced by '-'.
    The home directory prefix is stripped so projects show as '-work-repo' style short names (derived from $HOME, never hardcoded)."""
    prefix = re.sub(r"[^A-Za-z0-9]", "-", os.path.expanduser("~"))
    s = p[len(prefix):] if prefix and p.startswith(prefix) else p
    return s.lstrip("-") or "~"


# ---- lines and their summary

def _add(dst, src, skip):
    for k, v in src.items():
        if k in skip:
            continue
        if isinstance(v, dict):
            _add(dst.setdefault(k, {}), v, skip)
        elif isinstance(v, (int, float)):
            dst[k] = dst.get(k, 0) + v


def hit_rate(k):
    """The share of the prompt tokens that came from the cache, None without any."""
    t = k.get("in", 0) + k.get("cr", 0) + k.get("cw5", 0) + k.get("cw1h", 0)
    return round(k.get("cr", 0) / t, 4) if t else None


def _group(k, n, tokens=False):
    o = {"usd": round(k.get("usd", 0.0), 4), "n": int(k.get("n", 0))}
    if tokens:
        for a in TOKENS:
            o[a] = int(k.get(a, 0))
        o[n.hit] = hit_rate(k)
    if k.get(n.runs):
        o[n.runs] = int(k[n.runs])
    return o


def _by_cost(groups):
    return sorted(groups.items(), key=lambda kv: -kv[1].get("usd", 0))


def summarize(lines, by_day, notes, n):
    """Total, averages, busiest/cheapest. Partial periods (the running one, the one the history starts in) are left out of the average and the
    cheapest/busiest pick; with no full period they are all used and the note says so. notes: today excluded, today only, full periods only,
    no full period; by_day: the lines are days."""
    full = [x for x in lines if not x[n.partial]]
    pool = full or lines
    s = {n.period_count: len(lines), n.full_period_count: len(full), n.no_full_period: not full}
    if not lines:
        return s
    total = sum(x["usd"] for x in lines)
    active = sum(x[n.active_days] for x in lines)
    s[n.total_usd] = round(total, 4)
    s[n.active_days] = active
    s[n.avg_active_day_usd] = round(total / active, 4)
    s[n.avg_period_usd] = round(sum(x["usd"] for x in pool) / len(pool), 4)
    s[n.avg_period_note] = notes[(0 if full else 1) if by_day else (2 if full else 3)]
    high = max(pool, key=lambda x: x["usd"])
    low = min(pool, key=lambda x: x["usd"])
    s[n.busiest] = {n.label: high[n.label], "usd": high["usd"]}
    s[n.cheapest] = {n.label: low[n.label], "usd": low["usd"]}
    s[n.cheapest_note] = s[n.avg_period_note]
    s[n.pool_count] = len(pool)
    return s


def _sessions(pairs, first_day, n):
    return [{"id": sid, n.date: first_day.get(sid, ""), "usd": round(v, 4)} for sid, v in pairs]


def view(days, period, today, first_day, periods, day_names, notes, group_tokens, n):
    """One view of the day records. first_day: {session: the first day it was seen}."""
    groups = defaultdict(list)
    for d in sorted(days):
        r = days[d]
        if r.get("usd", 0) <= 0 and not r.get("n"):
            continue
        dt = datetime.date.fromisoformat(d)
        groups[period_key(period, dt, periods)].append((dt, r))
    first = datetime.date.fromisoformat(min(days)) if days else None
    today = datetime.date.fromisoformat(today)
    lines = []
    for key in sorted(groups):
        rows = groups[key]
        start, end = period_limits(period, rows[0][0], periods)
        A = {}
        for _, r in rows:
            _add(A, r, ("v", n.day))
        sessions = A.get(n.session, {})
        projects = sorted(((short_project(p), v) for p, v in A.get(n.project, {}).items()), key=lambda kv: -kv[1].get("usd", 0))
        advisor = A.get(n.adv, {})
        line = {
            n.key: key, n.label: period_label(period, start, end, periods, day_names), n.start: start.isoformat(), n.end: end.isoformat(),
            n.active_days: len(rows), n.partial: bool(start <= today <= end or (first is not None and start < first)),
            "usd": round(A.get("usd", 0.0), 4), n.usd_day: round(A.get("usd", 0.0) / len(rows), 4),
            n.request: int(A.get("n", 0)),
            "tok": {a: int(A.get(a, 0)) for a in TOKENS},
            n.hit: hit_rate(A),
            n.session_count: len(sessions), n.agent_runs: int(A.get(n.agent_runs, 0)),
            n.advisor: {"usd": round(advisor.get("usd", 0.0), 4), "n": int(advisor.get("n", 0))},
            n.main: _group(A.get(n.main, {}), n, group_tokens), n.sub: _group(A.get(n.sub, {}), n, group_tokens),
            "model": {m: _group(v, n, True) for m, v in _by_cost(A.get("model", {})) if v.get("usd", 0) > 0 or v.get("n")},
            n.project: {p: _group(v, n) for p, v in projects[:10]},
            n.top_sessions: _sessions([kv for kv in sorted(sessions.items(), key=lambda kv: -kv[1])[:10] if kv[1] > 0], first_day, n),
        }
        if A.get(n.unpriced):
            line[n.unpriced_token] = int(A[n.unpriced])
        line[n.type] = {t: _group(v, n, group_tokens) for t, v in _by_cost(A.get(n.type, {})) if v.get("usd", 0) > 0 or v.get("n")}
        lines.append(line)
    return {n.period: period, n.lines: lines, n.summary: summarize(lines, period == periods[0], notes, n)}


def all_views(days, today, tz, tz_name, note, periods, day_names, notes, group_tokens, n):
    """Every view, the scope of the data and the ten most expensive sessions."""
    first_day, total = {}, defaultdict(float)
    for d in sorted(days):
        for sid in days[d].get(n.session, {}):
            first_day.setdefault(sid, d)
    for r in days.values():
        for sid, v in r.get(n.session, {}).items():
            total[sid] += v
    known = sorted(days)
    V = {
        n.created: datetime.datetime.now(tz).isoformat(timespec="seconds"),
        n.time_zone: tz_name,
        n.today: today,
        n.note: note,
        n.scope: {n.first_day: known[0] if known else None, n.last_day: known[-1] if known else None, n.active_days: len(known)},
        n.top_sessions: _sessions(sorted(total.items(), key=lambda kv: -kv[1])[:10], first_day, n),
    }
    for period in periods:
        V[period] = view(days, period, today, first_day, periods, day_names, notes, group_tokens, n)
    return V


def combine(lines, n):
    """The model, main, sub and advisor sums of several lines, the most expensive model first."""
    A = {"usd": 0.0, "model": {}, n.main: {"usd": 0.0}, n.sub: {"usd": 0.0}, n.advisor: {"usd": 0.0, "n": 0}}
    for s in lines:
        A["usd"] += s["usd"]
        A[n.main]["usd"] += s[n.main]["usd"]
        A[n.sub]["usd"] += s[n.sub]["usd"]
        A[n.advisor]["usd"] += s[n.advisor]["usd"]
        A[n.advisor]["n"] += s[n.advisor]["n"]
        for m, v in s["model"].items():
            A["model"][m] = {"usd": A["model"].get(m, {"usd": 0.0})["usd"] + v["usd"]}
    A["model"] = dict(sorted(A["model"].items(), key=lambda kv: -kv[1]["usd"]))
    return A


# ---- rolling windows

def rolling_windows(days, hours, now_h, windows, parts, n):
    """`windows`: ((label, days), ...) back from the UTC hour now_h. parts(days, now_h, first hour known, {hour: usd}, {day: usd}): what a window
    is made of, as (kind, key, weight): kind "s" an hour record, anything else the share `weight` of a day."""
    first = min(hours) if hours else None
    hour_usd = {h: r.get("usd", 0.0) for h, r in hours.items()}
    day_usd = {d: r.get("usd", 0.0) for d, r in days.items()}
    out = []
    for label, length in windows:
        P = {n.label: label, n.window_days: length, "usd": 0.0, n.main: {"usd": 0.0}, n.sub: {"usd": 0.0}, n.advisor: {"usd": 0.0, "n": 0},
             "model": {}, n.hour_count: 0, n.completed_usd: 0.0}
        for kind, k, w in parts(length, now_h, first, hour_usd, day_usd):
            if kind == "s":
                r = hours[k]
                P["usd"] += r.get("usd", 0.0)
                P[n.main]["usd"] += r.get(n.main, 0.0)
                P[n.sub]["usd"] += r.get(n.sub, 0.0)
                P[n.advisor]["usd"] += r.get(n.adv, 0.0)
                for m, v in (r.get("model") or {}).items():
                    P["model"][m] = {"usd": P["model"].get(m, {"usd": 0.0})["usd"] + v}
                P[n.hour_count] += 1
            else:
                r = days[k]
                P["usd"] += r.get("usd", 0.0) * w
                P[n.completed_usd] += r.get("usd", 0.0) * w
                P[n.main]["usd"] += r.get(n.main, {}).get("usd", 0.0) * w
                P[n.sub]["usd"] += r.get(n.sub, {}).get("usd", 0.0) * w
                P[n.advisor]["usd"] += r.get(n.adv, {}).get("usd", 0.0) * w
                for m, v in (r.get("model") or {}).items():
                    P["model"][m] = {"usd": P["model"].get(m, {"usd": 0.0})["usd"] + v.get("usd", 0.0) * w}
        P["model"] = dict(sorted(P["model"].items(), key=lambda kv: -kv[1]["usd"]))
        out.append(P)
    return out
