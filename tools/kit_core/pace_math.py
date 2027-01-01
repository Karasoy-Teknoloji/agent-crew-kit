"""Where a weekly quota will stand at a coming moment, from what was used so far: the arithmetic of a forecast.

forecast = used + sum over the days left of (rate x day factor x active hours). The rate is % per active hour, the day factor its measured
day-to-day swing, the active hours come from the user's plan or from finished days; MC_TRIALS trials give P10, P50 and P90.

A side reads its files and calls, in this order, choose_rate(), project(), decide_mode() and runout_fields(). Nothing here reads a file, the
environment or the clock, and the same arguments give the same numbers: the random numbers are seeded with the 10-minute step of `now`.

  bins      the 10-minute steps with activity: a set of epoch // TEN_MIN
  history   readings, oldest first: dicts with ts (epoch), week_used (%) and week_resets_at (epoch)
  local     a function of the side: epoch -> aware datetime in the user's time zone
  weekday   0 = Monday ... 6 = Sunday

Values a side passes: the three mode names, the seven day names, the units of the idle label, the plan's hours, the default rate and the goal.
"""
import random
from collections import defaultdict
from datetime import datetime, timedelta

TEN_MIN = 600
BINS_PER_HOUR = 6
WEEK_SECONDS = 7 * 86400
MC_TRIALS = 4000
DAY_HOURS = 6.0   # active hours of a day nothing is known about


def percentile(sorted_vals, pct):
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * (pct / 100.0)
    f = int(k)
    c = min(f + 1, len(sorted_vals) - 1)
    if f == c:
        return sorted_vals[f]
    return sorted_vals[f] * (c - k) + sorted_vals[c] * (k - f)


def midnight(day, tz):
    return datetime(day.year, day.month, day.day, tzinfo=tz)


# ---- rates: % per active hour

def active_hours_between(bins, start_epoch, end_epoch):
    return sum(1 for b in bins if start_epoch <= b * TEN_MIN < end_epoch) / BINS_PER_HOUR


def compute_rate_week(week_used, week_start, now, bins):
    hours = active_hours_between(bins, week_start, now)
    return week_used / hours if hours >= 2.0 else None


def compute_rate_recent(history, week_resets_at, week_used, now, bins):
    """The rate since the reading nearest to 24 hours ago (at most 36), else since the week's first one when that is 3 hours old."""
    same_week = [x for x in history if x["week_resets_at"] == week_resets_at]
    candidates = [x for x in same_week if x["ts"] >= now - 36 * 3600]
    then = None
    if candidates:
        then = min(candidates, key=lambda x: abs(x["ts"] - (now - 24 * 3600)))
    elif same_week:
        first = min(same_week, key=lambda x: x["ts"])
        if now - first["ts"] >= 3 * 3600:
            then = first
    if then is None:
        return None
    delta = week_used - then["week_used"]
    hours = active_hours_between(bins, then["ts"], now)
    return delta / hours if hours >= 1.5 and delta >= 0 else None


def compute_rate_window(history, week_resets_at, week_used, now, bins, window_h):
    """The rate over roughly the last window_h hours (None when too little activity)."""
    rows = [x for x in history if x["week_resets_at"] == week_resets_at and x["ts"] <= now - window_h * 3600]
    if not rows:
        return None
    then = max(rows, key=lambda x: x["ts"])
    if now - then["ts"] > 2 * window_h * 3600:
        return None
    hours = active_hours_between(bins, then["ts"], now)
    delta = week_used - then["week_used"]
    return delta / hours if hours >= 1.0 and delta >= 0 else None


def choose_rate(history, week_resets_at, week_used, week_start, now, bins, last_week, prior, default):
    """{"rate", "source", "recent", "week"}: the last 24 hours blended with the whole week, else the one of them that is known, else
    `last_week` (last week's average rate), `prior` (the last rate ever measured) or `default`; None = not known. `week_start`: where the
    meter began to count."""
    week = compute_rate_week(week_used, week_start, now, bins)
    recent = compute_rate_recent(history, week_resets_at, week_used, now, bins)
    blend = 0.6 * recent + 0.4 * week if recent is not None and week is not None else None
    for source, rate in (("blend", blend), ("recent", recent), ("week", week), ("last_week", last_week), ("prior", prior), ("default", default)):
        if rate is not None:
            break
    return {"rate": rate, "source": source, "recent": recent, "week": week}


def current_stretch_start(bins, now, gap_h=3.0):
    """Start of the work stretch going on now: back from now until a gap of gap_h hours without activity (sleep, a long break).
    None when nothing was active within the last gap_h hours."""
    now_bin = int(now // TEN_MIN)
    gap_bins = int(gap_h * BINS_PER_HOUR)
    past = sorted((b for b in bins if b <= now_bin), reverse=True)
    if not past or now_bin - past[0] > gap_bins:
        return None
    start = past[0]
    for b in past[1:]:
        if start - b > gap_bins:
            break
        start = b
    return start * TEN_MIN


def persistence(bins, history, week_resets_at, week_used, now, rate, horizon_end):
    """Near the end the work going on now says most about what is left: carry the current stretch's share of active time and its recent
    rate forward. The weight grows from 0 a day before the end to 0.95 at the end; with no current stretch it is 0 and the profile
    decides alone."""
    horizon_h = max((horizon_end - now) / 3600.0, 0.0)
    start = current_stretch_start(bins, now)
    weight = min(0.95, max(0.0, 1.0 - horizon_h / 24.0)) if start is not None else 0.0
    if weight == 0.0:
        return {"weight": 0.0, "horizon_h": horizon_h, "frac": 0.0, "rate": rate}
    look_h = min(4.0, max(0.5, (now - start) / 3600.0))
    frac = min(1.0, active_hours_between(bins, now - look_h * 3600, now + 1) / look_h)
    rate_short = compute_rate_window(history, week_resets_at, week_used, now, bins, max(3.0, look_h))
    rate_p = 0.5 * rate_short + 0.5 * rate if rate_short is not None else rate
    return {"weight": weight, "horizon_h": horizon_h, "frac": frac, "rate": rate_p}


def daily_rate_ratios(history, bins, now, local):
    """Day-to-day swing of the rate: each finished day's rate divided by the mean of those days. Compares the last reading of a day with
    the previous such reading of the same week; empty with fewer than 4 days."""
    today = local(now).date()
    day_end = {}
    for row in history:  # oldest first, so the last reading of a day wins
        d = local(row["ts"]).date()
        if d < today:
            day_end[(row["week_resets_at"], d)] = row
    ends = sorted(day_end.values(), key=lambda x: x["ts"])
    rates = []
    for prev, cur in zip(ends, ends[1:]):
        if prev["week_resets_at"] != cur["week_resets_at"]:
            continue
        hours = active_hours_between(bins, prev["ts"], cur["ts"])
        delta = cur["week_used"] - prev["week_used"]
        if hours >= 2.0 and delta >= 0:
            rates.append(delta / hours)
    if len(rates) < 4:
        return []
    mean = sum(rates) / len(rates)
    return [x / mean for x in rates] if mean > 0 else []


# ---- active hours: when a day has them, and how many

def build_daily_profile(bins, now, local):
    """(hours of the finished days per weekday, weekday -> share of each hour of the day, hours of all finished days)."""
    today = local(now).date()
    bins_by_date = defaultdict(set)
    hour_of = {}
    for b in bins:
        at = local(b * TEN_MIN)
        if at.date() < today:
            bins_by_date[at.date()].add(b)
            hour_of[b] = at.hour

    # The oldest day is cut short (by how long data is kept, or where it starts), so it would look like a short work day:
    # leave it out once there are other days
    if len(bins_by_date) >= 3:
        del bins_by_date[min(bins_by_date)]

    hours_by_weekday = defaultdict(list)
    all_days = []
    if bins_by_date:
        day = min(bins_by_date)
        while day < today:
            hours = len(bins_by_date.get(day, ())) / BINS_PER_HOUR
            hours_by_weekday[day.weekday()].append(hours)
            all_days.append(hours)
            day += timedelta(days=1)

    hour_bins_by_weekday = defaultdict(lambda: [0] * 24)
    hour_bins_all = [0] * 24
    for day, steps in bins_by_date.items():
        for b in steps:
            hour_bins_by_weekday[day.weekday()][hour_of[b]] += 1
            hour_bins_all[hour_of[b]] += 1

    def hour_share_for(weekday):
        counts = hour_bins_by_weekday.get(weekday, [0] * 24)
        use = counts if len(hours_by_weekday.get(weekday, ())) >= 3 and sum(counts) > 0 else hour_bins_all
        total = sum(use)
        return [c / total for c in use] if total > 0 else [1.0 / 24.0] * 24

    return hours_by_weekday, hour_share_for, all_days


def share_in_range(hour_share, start_dt, end_dt):
    """The part of a day's active hours that falls between two moments of that day."""
    total = 0.0
    day_start = midnight(start_dt.date(), start_dt.tzinfo)
    for h in range(24):
        b_start = day_start + timedelta(hours=h)
        overlap = (min(b_start + timedelta(hours=1), end_dt) - max(b_start, start_dt)).total_seconds()
        if overlap > 0:
            total += hour_share[h] * (overlap / 3600.0)
    return total


def daily_hours_resolved(day, dates, weekday_hours, hours_by_weekday, all_days):
    """(active hours of a whole day, where they come from): the plan's date, the plan's weekday, finished days of the weekday, all days."""
    if day.isoformat() in dates:
        return dates[day.isoformat()], "plan_date"
    if day.weekday() in weekday_hours:
        return weekday_hours[day.weekday()], "plan_weekday"
    for samples, source in ((hours_by_weekday.get(day.weekday()), "weekday_mean"), (all_days, "overall_mean")):
        if samples:
            return sum(samples) / len(samples), source
    return DAY_HOURS, "default"


def build_segments(now_local, end_local):
    """[(date, from, to)]: the time left, cut at each midnight."""
    segs, start = [], now_local
    while start.date() < end_local.date():
        end = midnight(start.date(), now_local.tzinfo) + timedelta(days=1)
        segs.append((start.date(), start, end))
        start = end
    return segs + [(start.date(), start, end_local)]


# ---- the trials

def monte_carlo(week_used, rate, rate_source, segments, hours_by_weekday, all_days, day_ratios, now, today_obs=None, persist=None, anchor=None,
                n=MC_TRIALS):
    """(p10, p50, p90, mean active hours left). `segments`: (date, share of the day, hours of the whole day, their source, weekday prior, clock
    hours). `today_obs`: (date, active hours so far today, share of a typical day already gone). `anchor`: (last week's total, share of the
    week left, last week's hours)."""
    today_date, today_worked, today_gone = today_obs or (None, 0.0, 0.0)
    rng = random.Random(int(now // TEN_MIN))
    totals = []
    hours_sums = []
    # Rate = measured average x a per-trial factor for the error in that average
    #        x a per-day factor for how far one day's pace strays from it (measured once enough days exist)
    est_lo, est_hi = (0.6, 1.4) if rate_source in ("prior", "default") else (0.85, 1.15)
    pool = all_days if len(all_days) >= 3 else []
    for _ in range(n):
        trial_rate = rate * rng.uniform(est_lo, est_hi)
        total = week_used
        total_hours = 0.0
        for day, share, base_hours, source, prior, wall_h in segments:
            if source in ("plan_date", "plan_weekday"):
                h = base_hours * share * rng.uniform(0.85, 1.15) if base_hours != 0 else 0.0
            else:
                # A finished day of the same weekday, shrunk toward all days (scaled by the weekday prior)
                # while that weekday has few samples of its own
                samples = hours_by_weekday.get(day.weekday()) or []
                if pool and rng.random() >= len(samples) / (len(samples) + 2.0):
                    h = rng.choice(pool) * prior * share
                elif len(samples) >= 2 or (samples and pool):
                    h = rng.choice(samples) * share
                else:
                    h = base_hours * share * rng.uniform(0.5, 1.5)
                if day == today_date and today_gone >= 0.05:
                    # Today's own pace so far, trusted more the more of the day is gone
                    w = min(0.9, 2.0 * today_gone)
                    h = w * (today_worked / today_gone) * share + (1.0 - w) * h
            h = min(h, wall_h)  # never more active hours than clock hours left in the segment
            day_factor = rng.choice(day_ratios) if day_ratios else rng.uniform(0.4, 1.6)
            total += trial_rate * day_factor * h
            total_hours += h
        if persist and persist["weight"] > 0:
            # blend with the current stretch carried forward to the end
            wp = persist["weight"]
            h_p = min(persist["horizon_h"], persist["frac"] * rng.uniform(0.75, 1.25) * persist["horizon_h"])
            gain_p = persist["rate"] * rng.uniform(0.85, 1.15) * h_p
            total = week_used + wp * gain_p + (1.0 - wp) * (total - week_used)
            total_hours = wp * h_p + (1.0 - wp) * total_hours
        if anchor:
            # same use as last week over the part of the week still ahead, weighted by that part
            a_total, wa, a_hours = anchor
            gain_a = a_total * wa * rng.uniform(0.85, 1.15)
            total = week_used + wa * gain_a + (1.0 - wa) * (total - week_used)
            total_hours = wa * a_hours * wa + (1.0 - wa) * total_hours
        totals.append(total)
        hours_sums.append(total_hours)
    totals.sort()
    p10, p50, p90 = (round(percentile(totals, p), 1) for p in (10, 50, 90))
    return p10, p50, p90, sum(hours_sums) / len(hours_sums) if hours_sums else 0.0


def runout_time(now, end, used, p50, day_hours, hour_share_for, persist_weight, local):
    """When the median forecast reaches 100 %: its gain is spread over the time left the way work is expected to fall (learned hours of
    the day), blended with the current stretch going on evenly. None when it stays below."""
    if p50 < 100.0:
        return None
    if used >= 100.0 or p50 <= used:
        return now
    steps = []
    t = float(now)
    while t < end:
        lt = local(t)
        steps.append((t, day_hours.get(lt.date(), 0.0) * hour_share_for(lt.weekday())[lt.hour]))
        t += TEN_MIN
    if not steps:
        return None
    total_p = sum(w for _, w in steps)
    wp = persist_weight if total_p > 0 else 1.0
    need = (100.0 - used) / (p50 - used)
    cum = 0.0
    for t, w in steps:
        step = (1.0 - wp) * (w / total_p if total_p > 0 else 0.0) + wp / len(steps)
        if step > 0 and cum + step >= need:
            return min(end, t + TEN_MIN * (need - cum) / step)
        cum += step
    return end


def project(now, end, week_resets_at, week_used, rate, rate_source, history, bins, local, rate_history=None, dates=None, weekday_hours=None,
            weekday_prior=None, last_week=None):
    """The forecast at `end`, a moment after `now` and not after the reset.

    `history` gives the day-to-day swing, `rate_history` the current stretch (default: the same readings; fewer when the meter was reset
    in mid-week). The plan: `dates` {"YYYY-MM-DD": hours}, `weekday_hours` {weekday: hours}, `weekday_prior` {weekday: the share of a normal
    day assumed until the weekday has days of its own}. `last_week`: (total %, active hours); early in the week the forecast leans on it,
    fading out as the week goes by."""
    hours_by_weekday, hour_share_for, all_days = build_daily_profile(bins, now, local)
    now_local = local(now)
    segments, day_hours = [], {}
    for day, start_dt, end_dt in build_segments(now_local, local(end)):
        share = share_in_range(hour_share_for(day.weekday()), start_dt, end_dt)
        hours, source = daily_hours_resolved(day, dates or {}, weekday_hours or {}, hours_by_weekday, all_days)
        prior = (weekday_prior or {}).get(day.weekday(), 1.0)
        if source in ("overall_mean", "default"):
            hours *= prior
        day_hours[day] = hours
        segments.append((day, share, hours, source, prior, (end_dt - start_dt).total_seconds() / 3600.0))

    today = now_local.date()
    day_start = midnight(today, now_local.tzinfo)
    worked = active_hours_between(bins, day_start.timestamp(), now)
    today_obs = (today, worked, share_in_range(hour_share_for(today.weekday()), day_start, now_local))
    day_ratios = daily_rate_ratios(history, bins, now, local)
    persist = persistence(bins, history if rate_history is None else rate_history, week_resets_at, week_used, now, rate, end)
    left = min(1.0, max(0.0, (end - now) / WEEK_SECONDS))
    anchor = (last_week[0], left, last_week[1]) if last_week else None
    p10, p50, p90, hours_left = monte_carlo(week_used, rate, rate_source, segments, hours_by_weekday, all_days, day_ratios, now, today_obs,
                                            persist, anchor)
    return {"p10": p10, "p50": p50, "p90": p90, "active_hours_left": hours_left,
            "runout": runout_time(now, end, week_used, p50, day_hours, hour_share_for, persist["weight"], local),
            "anchor_weight": left if last_week else None, "pool_days": len(all_days), "rate_days": len(day_ratios),
            "persist_weight": persist["weight"], "persist_frac": persist["frac"], "today_worked_h": worked}


# ---- what a side shows

def runout_fields(runout, reset, now_local, local, day_names, units):
    """The run-out moment and how long the quota stays empty before the reset. `day_names`: Monday first; `units`: (hour, minute), as ("h", "m")."""
    if runout is None:
        return {"runout_at": None, "idle_min": None, "runout_label": None, "idle_label": None}
    idle = max(0, int(round((reset - runout) / 60.0)))
    lt = local(runout)
    label = lt.strftime("%H:%M") if lt.date() == now_local.date() else "%s %s" % (day_names[lt.weekday()], lt.strftime("%H:%M"))
    hours, minutes = divmod(idle, 60)
    idle_label = ("%d%s" % (hours, units[0]) if hours else "") + ("%d%s" % (minutes, units[1]) if minutes or not hours else "")
    return {"runout_at": int(runout), "idle_min": idle, "runout_label": label, "idle_label": idle_label}


def decide_mode(modes, prev_mode, p50, p90, use_p90=True, goal=100.0):
    """(mode, reason). `modes`: the side's names for (much is left, on track, too fast). A mode is kept a little past the threshold it
    began at. use_p90=False (far from the end): only the median decides; a tail that far out can still be corrected. Every percent
    threshold is scaled by goal/100, `goal` = the % to be at."""
    plenty, normal, tight = modes
    k = goal / 100.0
    T = lambda x: round(x * k, 4)          # a scaled threshold
    g = lambda x: "%g" % T(x)              # ... as printed in a reason
    if not use_p90:
        if prev_mode == plenty and p50 < T(85):
            return plenty, "%s held: p50 %.1f<%s (median only this early)" % (plenty, p50, g(85))
        # this early the median is mostly last week's total: about the goal means "on track", so the tight mode needs a clear overshoot
        if prev_mode == tight and p50 > T(100):
            return tight, "%s held: p50 %.1f>%s (median only this early)" % (tight, p50, g(100))
        if p50 > T(105):
            return tight, "p50 %.1f>%s (median only this early)" % (p50, g(105))
        if p50 < T(80):
            return plenty, "p50 %.1f<%s (median only this early)" % (p50, g(80))
        return normal, "p50 %.1f in normal range (median only this early)" % p50
    if prev_mode == plenty and (p50 < T(85) and p90 < T(105)):
        return plenty, "%s held: p50 %.1f<%s, p90 %.1f<%s" % (plenty, p50, g(85), p90, g(105))
    if prev_mode == tight and (p50 > T(95) or p90 > T(105)):
        return tight, "%s held: p50 %.1f>%s or p90 %.1f>%s" % (tight, p50, g(95), p90, g(105))
    if p50 > T(100) or p90 > T(110):
        return tight, "p50 %.1f>%s or p90 %.1f>%s" % (p50, g(100), p90, g(110))
    if p50 < T(80) and p90 < T(100):
        return plenty, "p50 %.1f<%s and p90 %.1f<%s" % (p50, g(80), p90, g(100))
    return normal, "p50 %.1f, p90 %.1f in normal range" % (p50, p90)
