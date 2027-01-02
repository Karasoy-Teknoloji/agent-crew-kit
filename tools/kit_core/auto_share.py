"""When a job that a status line starts in the background may share again, and that only one runs at a time. What it shares is the side's matter.

  state    JSON object; here only the time of the last check and the last value that was shared are read, the other keys stay as they are
  marker   an empty file whose time is the moment of the next check: a shell sees from one file time that nothing is due yet
  lock     the lock file of pace_inputs.py

Values a side passes: every path, the key names in the state and in the plan, the default interval, the age at which a lock counts as left behind, and
its words for the three answers of decision().
"""
import os

from kit_core.pace_inputs import acquire_lock, atomic_write_json, read_plan, release_lock  # noqa: F401  (release_lock: also a name of this file)

LONGEST_HOURS = 24 * 30
read_state = read_plan   # the JSON object of a file, {} when it is missing or damaged


def _number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def interval_hours(plan_path, key, default):
    """Hours between two checks: `key` of the plan file when it is a number above 0 and at most LONGEST_HOURS, else `default`."""
    v = read_plan(plan_path).get(key)
    return float(v) if _number(v) and 0 < v <= LONGEST_HOURS else default


def due(state, key, now, hours):
    """True when the last check (`key` of the state) is at least `hours` old or there was none."""
    last = state.get(key)
    return not _number(last) or now - last >= hours * 3600


def decision(value, shared, words):
    """Which of the three `words` (nothing to share, the same as last time, share) holds for a value and the one that was shared last."""
    nothing, same, share = words
    return nothing if value is None else same if value == shared else share


def save(state_path, marker_path, state, key, now, hours):
    """Write the state with the check time `now` and set the marker to the next one. OSError when a file cannot be written."""
    state[key] = now
    atomic_write_json(state_path, state)
    with open(marker_path, "a"):
        pass
    os.utime(marker_path, (now, now + hours * 3600))


def take_lock(path, now, left_behind):
    """True when this run has the lock now (release_lock gives it back), False while another one runs. A lock older than `left_behind`
    seconds is taken over. OSError when its folder cannot be made: then nothing is running, sharing just does not work here."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    return acquire_lock(path, left_behind, now) is not None
