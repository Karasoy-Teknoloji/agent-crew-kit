"""Where a quota meter should stand now: the line of a window, the moment the weekly meter was reset, and the user's own share of a window.

A meter that stands below its line leaves room for more work; one on or above it is ahead of its window. Nothing here reads a file, the
environment or the clock. Times are epochs, meters and shares are %.

  history   readings, oldest first: dicts with ts, week_used and week_resets_at
  plan      the user's settings: a dict, or None; read are "five_hour_release_minutes" and "five_hour_reserve_percent"

Values a side passes: the length of a window, the gap before its reset in which the line is flat, and the defaults of the settings.
"""

FIVE_HOUR_MINUTES = 300
METER_RESET_DROP = 10.0   # the weekly meter fell by this many points or more: it was reset, or an old session wrote its old value just before
METER_RISES = 3           # so many rises in a row are real use, not the values of several old sessions
METER_DIP = 2.0           # a dip up to this is rounding


def finite(v):
    """v as a float when it is a real finite number (never a bool, a text, NaN or infinity), else None."""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v in (float("inf"), float("-inf")):
        return None
    return float(v)


def plan_number(plan, key):
    """A number of the plan (a figure written as text counts; a bool, NaN or infinity does not), or None."""
    v = (plan or {}).get(key)
    if not isinstance(v, bool):
        try:
            v = float(v)
        except (TypeError, ValueError):
            return None
    return finite(v)


# ---- the line of a window

def quota_line(now, resets_at, length, gap, start=None, top=100.0):
    """The % the meter stands at when the window is used up evenly, `gap` seconds before its reset: linear from 0 at the window's start (the
    reset minus `length` seconds, or `start`, a later moment the meter was reset at) up to `top` at the reset minus the gap, flat from there
    to the reset. None when there is no live window: no reset known, or the reset is not ahead of `now`."""
    t, reset, s = finite(now), finite(resets_at), finite(start)
    if t is None or reset is None or reset <= t:
        return None
    begin = reset - length
    if s is not None and begin < s <= t:
        begin = s
    ramp, elapsed = reset - gap - begin, t - begin
    if elapsed <= 0:         # a reset further ahead than the window is long: it has not started
        return 0.0
    if elapsed >= ramp:      # inside the gap (a gap as long as the window has no ramp)
        return top
    return top * elapsed / ramp


def below_line(used, line):
    """True only while the meter `used` is known and strictly below `line`. An unknown meter or line (None) is never below."""
    u = finite(used)
    return line is not None and u is not None and u < line


def valid_gap(v, most=FIVE_HOUR_MINUTES):
    """True for a gap in whole minutes from 0 to `most` (never a bool)."""
    return isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= most


def gap_setting(v, default, most=FIVE_HOUR_MINUTES):
    """A gap a user set, else `default` when it is absent or not valid."""
    return v if valid_gap(v, most) else default


# ---- a weekly meter that was reset in mid-week

def week_meter_start(history, week_resets_at, now):
    """The moment the weekly meter was last reset inside the week that ends at `week_resets_at`: the first reading after a fall of
    METER_RESET_DROP points or more. None when the readings show none (the week's start counts then).
    Sessions that have not called the API since go on writing their values from before the reset, each its own. So after a jump up
    (METER_RESET_DROP less the rounding, so every jump a fall can answer) the level before it is kept, and a fall is a reset only when it goes
    more than METER_DIP below that level. The level is dropped when the meter is back at it, or when METER_RISES rises in a row, no fall
    between and the last one no jump, show that the jump was real use."""
    start = prev = level = None
    before = None            # the value before prev when prev was a rise of more than the rounding: it may be an old one too
    rises = 0
    for row in history:
        if row["week_resets_at"] != week_resets_at or row["ts"] > now:
            continue
        v = row["week_used"]
        d = 0 if prev is None else v - prev
        if d < 0:
            rises = 0
            if d <= -METER_RESET_DROP and (level is None or v < level - METER_DIP):
                start, level = row["ts"], None
            elif level is not None and v <= level + METER_DIP:
                level = None
        elif d > 0:
            jump = d >= METER_RESET_DROP - METER_DIP
            rises += 1 if rises or not jump else 0    # a jump starts no row of rises
            if jump and (level is None or rises > METER_RISES):
                level, rises = prev if before is None else before, 0
            elif not jump and rises >= METER_RISES:
                level = None
        if d:
            before = prev if d > METER_DIP else None
        prev = v
    return start


def rows_since(history, week_resets_at, start, week_used):
    """The readings since the meter reset at `start` without the old sessions' values: the meter only grows between two resets, so a reading
    more than METER_DIP points above a later one, or above the use now, is an old one."""
    out, low = [], week_used
    for row in reversed(history):
        if row["ts"] < start or row["week_resets_at"] != week_resets_at:
            continue
        if row["week_used"] <= low + METER_DIP:
            out.append(row)
        low = min(low, row["week_used"])
    return out[::-1]


# ---- the user's own share of a 5-hour window

def five_hour_release_setting(plan, default):
    """The length, in minutes, of the last part of a 5-hour window in which the user's own share is released; 0 = never."""
    v = plan_number(plan, "five_hour_release_minutes")
    return default if v is None else min(max(v, 0.0), float(FIVE_HOUR_MINUTES))


def five_hour_reserve_setting(plan):
    """The user's own share of every 5-hour window, 0 to 100 %; None when the plan does not say."""
    v = plan_number(plan, "five_hour_reserve_percent")
    return None if v is None else min(max(v, 0.0), 100.0)


def five_hour_released(now, resets_at, forecast, minutes):
    """True inside the last `minutes` before the 5-hour reset while `forecast` (% at the reset) is known and below 100: the meter will not
    reach 100 % by the reset, so the user's share would be lost and other work may spend it."""
    return bool(resets_at) and minutes > 0 and resets_at - minutes * 60 <= now < resets_at and forecast is not None and forecast < 100


def five_hour_share(plan, used, resets_at, now, forecast, default_release):
    """The user's own share of the 5-hour window now, or None without one: {"percent", "from" (the meter's % the share begins at),
    "release_at" (None = never, or no live window), "released" (five_hour_released), "holds" (the meter of a live window has reached the share
    and it is not released)}. `default_release`: minutes, when the plan does not say."""
    share, reset, u = five_hour_reserve_setting(plan), finite(resets_at), finite(used)
    if not share:
        return None
    minutes, start = five_hour_release_setting(plan, default_release), 100.0 - share
    released, live = five_hour_released(now, reset, finite(forecast), minutes), bool(reset) and reset > now
    return {"percent": share, "from": start, "release_at": reset - minutes * 60 if live and minutes > 0 else None,
            "released": released, "holds": live and not released and u is not None and u >= start}
