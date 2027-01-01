"""How many API-price dollars one percent of the WEEKLY limit is worth, and from it what an API-price amount costs on the plan.

The weekly limit arrives as an integer percent and the status line logs a row whenever it changes; the transcripts give API-price dollars per
minute. Both are joined:

  windows  inside one limit week (same reset time) the percent counts only when SEEN rising: every rise is a point (time, new level). A window runs
           from one point to the first later one that is at least STEP percentage points higher (one point is +-0.5 %, so with STEP = 4 the rounding
           error is at most 25 % per window and cancels across windows). Windows do not overlap.
  ratio    per window the dollars spent in (start, end] / percentage points gained
  robust   windows outside [median/3, median*3] are dropped (a percent that rose with almost no local spend = the web or another machine; local
           spend with almost no percent); the result is the sum of dollars over the sum of points of the kept windows, none with fewer than MIN_WINDOWS

  coefficient   the part of an API-price amount that the plan pays for it = (monthly price x 12 / 52) / (dollars per percent x 100)
  result file   {"usd_per_pct", "n", <dropped>, <step>, <median>, <window_days>, "t", "plan", <week_usd>, <coefficient>}; without enough windows or a
                plan price {"t", <missing>: word, ...}; mode 0600, written atomically

Values a side passes: its paths, the two words for what is missing (the plan price, the data), and its names `n`, the attributes dropped, step,
median, window_days, week_usd, coefficient and missing. Where a plan price comes from is the side's; `tier_price` only knows the prices.
"""
import bisect
import csv
import json
import os
import re
import time

STEP = 4              # minimum percentage points per window
MIN_WINDOWS = 4       # kept windows needed for a result
DAYS = 7              # only windows that ended in the last DAYS days (older weeks can sit in another regime: other machines, web use, limit changes)
MAX_AGE = 3 * 86400   # an older result is not used
FAKE_RESET = 4102444800   # placeholder reset time the status line may log (year 2100): not a real week
TIER_PRICES = (("max_20x", 200), ("max_5x", 100))   # a part of the account tier: USD per month
TYPE_PRICES = {"pro": 20}                           # the subscription type


# ---- from the quota history and the spend per minute to dollars per percent

def points(rows):
    """rows: [(ts, week_used, week_resets_at)] -> {reset: [(ts, level)]}: per limit week the points where the level was seen to RISE (running
    maximum, so a stale lower value from an old session is ignored). The first row of a week is not a rise."""
    weeks = {}
    for ts, used, reset in sorted(rows):
        if reset == FAKE_RESET or not reset:
            continue
        weeks.setdefault(reset, []).append((ts, used))
    out = {}
    for reset, week in weeks.items():
        peak = week[0][1]
        rises = []
        for ts, used in week[1:]:
            if used > peak:
                peak = used
                rises.append((ts, used))
        if rises:
            out[reset] = rises
    return out


def windows(week_points, step=STEP):
    """{reset: [(ts, level)]} -> [(start, end, points gained)], non-overlapping, inside each week."""
    out = []
    for pts in week_points.values():
        i = 0
        while i < len(pts):
            t0, level = pts[i]
            j = next((k for k in range(i + 1, len(pts)) if pts[k][1] - level >= step), None)
            if j is None:
                break
            out.append((t0, pts[j][0], pts[j][1] - level))
            i = j
    return out


def median(values):
    s = sorted(values)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2.0


def compute(rows, minutes, n, now=None, step=STEP, days=DAYS, min_windows=MIN_WINDOWS):
    """The result without plan price from [(ts, week_used, week_resets_at)] and {minute index: usd}; None when there is not enough data."""
    now = time.time() if now is None else now
    keys = sorted(minutes)
    usd = [minutes[k] for k in keys]
    found = []
    for t0, t1, gained in windows(points(rows), step):
        if t1 < now - days * 86400:
            continue
        first, last = bisect.bisect_right(keys, int(t0 // 60)), bisect.bisect_right(keys, int(t1 // 60))   # after the minute of t0, up to that of t1
        found.append((sum(usd[first:last]), gained))
    if len(found) < min_windows:
        return None
    middle = median([d / p for d, p in found])
    if middle <= 0:
        return None
    kept = [(d, p) for d, p in found if middle / 3.0 <= d / p <= middle * 3.0]
    if len(kept) < min_windows:
        return None
    return {"usd_per_pct": sum(d for d, _ in kept) / sum(p for _, p in kept), "n": len(kept), n.dropped: len(found) - len(kept),
            n.step: step, n.median: middle, n.window_days: days}


def read_history(path):
    """[(ts, week_used, week_resets_at)] of the quota history; broken rows are left out."""
    out = []
    try:
        with open(path, encoding="utf-8") as f:
            for r in csv.reader(f):
                try:
                    out.append((float(r[0]), float(r[1]), int(float(r[3]))))
                except (ValueError, IndexError):
                    continue
    except OSError:
        pass
    return out


def minute_sums(files, field):
    """{minute: usd} over all transcripts of a cost_scan.py scan; `field` is the name of its minutes."""
    d = {}
    for F in files.values():
        for k, v in (F.get(field) or {}).items():
            m = int(k)
            d[m] = d.get(m, 0.0) + v
    return d


# ---- the plan price

def tier_price(tier, kind):
    """(USD per month, the string that matched) of an account tier and a subscription type in lower case; (None, "") when neither is a known plan."""
    for part, price in TIER_PRICES:
        if part in tier:
            return price, tier
    if kind in TYPE_PRICES:
        return TYPE_PRICES[kind], kind
    return None, ""


def plan_of_file(path):
    """plan_usd_monthly of a plan file, else None."""
    try:
        with open(path, encoding="utf-8-sig") as f:
            v = json.load(f).get("plan_usd_monthly")
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
            return float(v)
    except (OSError, ValueError, AttributeError):
        pass
    return None


def plan_of_text(text):
    """The plan price a setting names (20, 100 or 200), else None."""
    m = re.search(r"\d+", text or "")
    return float(m.group()) if m and int(m.group()) in (20, 100, 200) else None


def week_usd(plan):
    """What one limit week costs on the plan: monthly price x 12 / 52."""
    return plan * 12.0 / 52.0


# ---- the result file

def refresh(path, rows, minutes, plan, words, n, now=None):
    """Compute and write the result. A good one on disk stays while there are not enough windows (read_coefficient ignores it once it is old)."""
    now = time.time() if now is None else now
    result = compute(rows, minutes, n, now)
    if result is None:
        try:
            with open(path, encoding="utf-8") as f:
                old = json.load(f)
            if old.get(n.coefficient):
                return old
        except (OSError, ValueError, AttributeError):
            pass
    if result is None or plan is None:
        o = {"t": now, n.missing: words[0] if result is not None else words[1]}
        if result is not None:
            o.update(result)
    else:
        w = week_usd(plan)
        o = dict(result, **{"t": now, "plan": plan, n.week_usd: w, n.coefficient: w / (result["usd_per_pct"] * 100.0)})
    from kit_core.cost_scan import write_private   # here: a status line only reads the file, and its start stays as fast
    write_private(path, json.dumps(o, separators=(",", ":")))
    return o


def read_coefficient(path, n, now=None, max_age=MAX_AGE):
    """What an API-price amount is multiplied with; None when the file is missing, older than `max_age` or has no result."""
    now = time.time() if now is None else now
    try:
        with open(path, encoding="utf-8") as f:
            o = json.load(f)
        k = o.get(n.coefficient)
        if isinstance(k, (int, float)) and k > 0 and now - float(o.get("t") or 0) <= max_age:
            return float(k)
    except (OSError, ValueError, AttributeError):
        pass
    return None
