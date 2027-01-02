"""What the account has used of its quota, as the file says that the status line keeps, and the fields made of it.

  pace     JSON object: updated, week_used, week_resets_at, five_hour_resets_at, and of the forecast p50, mode and runout_at

A reading is (used %, epoch of the reset), or (None, None): one that is missing, old or not plausible is never quoted. A number that is not finite,
or too large for a float or for a date, counts as missing. Times are epochs, a text time is local 'YYYY-MM-DD HH:MM'.

Values a side passes: the path, the age at which the file is too old, and its word for "the limit lasts until the reset".
"""
import math
import time

from kit_core.pace_inputs import read_json_safe
from kit_core.ranking import MODE

WEEK_AHEAD = 8 * 86400        # a weekly reset further ahead than this is not plausible
FIVE_HOUR_AHEAD = 6 * 3600    # the same for the 5-hour window


def _number(v):
    try:
        return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
    except OverflowError:
        return False


def _time(v):
    """The time in a field, also one written as text; 0.0 when it is empty. ValueError, TypeError or OverflowError when it is none."""
    t = float(v or 0)
    if not math.isfinite(t):
        raise ValueError("not finite")
    return t


def plausible(used, reset, now, ahead):
    """The reading of a window, (None, None) unless `used` is a % and the reset is ahead of `now`, at most `ahead` seconds."""
    if not _number(used) or not 0 <= used <= 100 or not now < reset <= now + ahead:
        return None, None
    return int(round(used)), reset


def minute(t):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(t))


# ---- the file of the status line

def read_pace(path):
    """(content, its "updated" time); (None, 0.0) when the file is missing or damaged."""
    p = read_json_safe(path)
    try:
        return p, _time(p.get("updated"))
    except (ValueError, TypeError, OverflowError, AttributeError):
        return None, 0.0


def week_of_pace(pace, updated, now, max_age):
    """The weekly reading of read_pace(); none when it is older than `max_age` seconds or its week was reset since."""
    try:
        used, reset = pace.get("week_used"), _time(pace.get("week_resets_at"))
    except (ValueError, TypeError, OverflowError, AttributeError):
        return None, None
    return plausible(used, reset, now, WEEK_AHEAD) if now - updated <= max_age else (None, None)


# The fields below count only while week_of_pace() has a reading.

def forecast(pace):
    """(median forecast % at the target, pace mode); each None when unknown."""
    p = pace or {}
    median, mode = p.get("p50"), p.get("mode")
    return (int(round(median)) if _number(median) and 0 <= median <= 1000 else None,
            mode if isinstance(mode, str) and MODE.match(mode) else None)


def run_out(pace, updated, enough):
    """(text time the limit runs out, text time of the forecast); `enough` instead of the first one when the limit lasts until the reset. (None, None)
    without a forecast, also for a file of an older status line, which has no "runout_at"."""
    if not pace or "runout_at" not in pace or not updated:
        return None, None
    at = pace["runout_at"]
    try:
        if _number(at) and at > 0:
            return minute(at), minute(updated)
        return (enough, minute(updated)) if at is None and _number(pace.get("p50")) else (None, None)
    except (ValueError, OverflowError, OSError):   # no date of this system
        return None, None


def five_hour_reset(pace, now):
    """Text time of the reset of the 5-hour window, None when unknown or not plausible. One that has passed stays as it is."""
    t = (pace or {}).get("five_hour_resets_at")
    return minute(t) if _number(t) and 0 < t <= now + FIVE_HOUR_AHEAD else None
