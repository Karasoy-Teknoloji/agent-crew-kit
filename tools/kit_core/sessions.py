"""The live Claude Code sessions of a machine: who they are, what their transcript says, which one takes a message, which one a limit stopped.

Claude Code registers every running session in <config dir>/sessions/<pid>.json (name, sessionId, cwd, startedAt, status, kind, entrypoint,
procStart); its transcript is <config dir>/projects/<cwd with every other character as '-'>/<sessionId>.jsonl, whose `assistant` entries
carry the model. Nothing here starts, stops or writes to a session.

What a side passes: the names of the fields of a session record (`n`: name, started, status, entry, path, model, halt, reset, and worker, or None for
a side without worker sessions; pid, sid, cwd and kind are fixed), the scores of the models, its own names and texts, and its functions, at call time.
"""
import fnmatch
import json
import os
import re

from kit_core.run_state import duration_text, iso_epoch, local_time, number

FIVE_HOURS = 5 * 3600
RESUME_DELAY = 10 * 60        # a resume waits this long after the 5-hour reset (Claude Code's own auto-continue goes first)
RESUME_MAX_AGE = 12 * 3600    # a limit stop older than this is left alone (a session left open for days)
RESUME_MAX_SESSIONS = 5       # at most this many sessions per pass
WARNED_KEPT = 50              # stops remembered as handled
LIMIT = re.compile(r"session limit|5-hour limit|usage limit", re.I)
OTHER_LIMIT = re.compile(r"spend limit|weekly limit|monthly", re.I)   # a 5-hour reset does not lift these
LIMIT_TAIL = 64_000
MODEL_TAIL = 400_000


# ------------------------------------------------------------------ transcripts
def transcript_path(config, cwd, sid):
    return os.path.join(config, "projects", re.sub(r"[^A-Za-z0-9]", "-", cwd or ""), "%s.jsonl" % sid)


def last_answers(path, tail):
    """The `assistant` entries in the last `tail` bytes of a transcript, oldest first; [] for no file."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - tail))
            data = f.read().decode("utf-8", errors="replace")
    except OSError:
        return []
    out = []
    for line in data.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict) and e.get("type") == "assistant":
            out.append(e)
    return out


def last_model(path):
    """`message.model` of the last assistant entry that names one, or None (new session, no file)."""
    model = None
    for e in last_answers(path, MODEL_TAIL):
        m = e.get("message")
        if isinstance(m, dict) and m.get("model") and not str(m["model"]).startswith("<"):
            model = m["model"]
    return model


def limit_halt(path, text_field):
    """The 5-hour limit stop that ended this transcript, or None: the LAST assistant entry is Claude Code's synthetic 429 (`error: "rate_limit"`,
    text "You've hit your session limit · resets 6:30pm"). Spend and weekly limits are not 5-hour stops. {t (epoch), uuid, <text_field>}."""
    last = (last_answers(path, LIMIT_TAIL) or [None])[-1]
    if not last or last.get("error") != "rate_limit":
        return None
    content = (last.get("message") or {}).get("content") or []
    text = " ".join(c.get("text") or "" for c in content if isinstance(c, dict)) if isinstance(content, list) else str(content)
    t = iso_epoch(last.get("timestamp"))
    if t is None or not LIMIT.search(text) or OTHER_LIMIT.search(text):
        return None
    return {"t": t, "uuid": last.get("uuid") or last.get("timestamp"), text_field: text[:160]}


def new_lines(path, offset):
    """(new complete lines after byte `offset`, new offset)."""
    try:
        with open(path, "rb") as f:
            f.seek(offset)
            data = f.read()
    except OSError:
        return [], offset
    last = data.rfind(b"\n") + 1
    return [s.decode("utf-8", errors="replace") for s in data[:last].split(b"\n") if s], offset + last


def model_score(model, scores):
    """(score, version tuple) of a model id by the side's {family: score}: claude-opus-5-5 -> (score of opus, (5, 5)). Unknown -> (-1, ()), ranked last."""
    m = str(model or "").lower()
    for family, score in scores.items():
        if family in m:
            version = tuple(int(x) for x in re.findall(r"(?<!\d)\d{1,2}(?!\d)", m.split(family, 1)[1])[:2])
            return score, version
    return -1, ()


# ------------------------------------------------------------------ registry
def entries(folder, read_json):
    """[(file name, entry)] of the registry, in the order of the folder; [] when there is no folder."""
    return [(name, read_json(os.path.join(folder, name))) for name in (os.listdir(folder) if os.path.isdir(folder) else ()) if name.endswith(".json")]


def live_sessions(found, n, valid, path_of, model_of):
    """The records of the registry entries `found` whose process is alive and wrote them, by file name. model_of None: the model is not read."""
    out = []
    for _, d in sorted(found, key=lambda e: e[0]):
        pid, sid = int(number(d.get("pid")) or 0), d.get("sessionId")
        if not pid or not sid or not valid(d):     # dead, or a left-over file whose pid number was used again
            continue
        path = path_of(d.get("cwd"), sid)
        out.append({"pid": pid, n.name: d.get("name") or "", "sid": sid, "cwd": d.get("cwd") or "", n.started: (number(d.get("startedAt")) or 0) / 1000.0,
                    n.status: d.get("status") or "", "kind": d.get("kind"), n.entry: d.get("entrypoint"), n.path: path,
                    n.model: model_of(path) if model_of else None})
    return out


# ------------------------------------------------------------------ who takes a message
def excluded_names(setting, path):
    """The patterns of sessions to leave alone: a comma list (`setting`) and a file with one per line (# starts a comment)."""
    out = [x.strip() for x in (setting or "").split(",") if x.strip()]
    try:
        with open(path, encoding="utf-8") as f:
            out += [s.strip() for s in f if s.strip() and not s.lstrip().startswith("#")]
    except OSError:
        pass
    return out


def drop_reason(o, n, excluding, own, source, target=None):
    """Why this session cannot take a message, or None. Only a person's terminal session (`cli`) qualifies, never a headless run, a session of the job
    itself (its names start with `own`) or a worker session. source: where the patterns come from, for the text. target: exactly this name."""
    if target:
        return None if o[n.name] == target and o[n.entry] == "cli" else "not the test target"
    if o[n.entry] != "cli":
        return "not a terminal session (%s)" % o[n.entry]
    if not o[n.name]:
        return "no name (cannot be addressed)"
    if o[n.name].lower().startswith(own):
        return "%s's own session" % own
    if n.worker and o.get(n.worker):            # it follows only its own brief: a message to it is lost
        return "a worker session (%s)" % o[n.worker]
    if any(fnmatch.fnmatchcase(o[n.name].lower(), d.lower()) for d in excluding):
        return "excluded by %s" % source
    return None


def sort_candidates(sessions, n, reason, score):
    """(candidates best first, [(session, reason)] for the rest). Highest model score first, then the newer model version, then the oldest session
    start. A name shared by several live sessions cannot be addressed and is dropped."""
    candidate, dropped = [], []
    for o in sessions:
        why = reason(o)
        (dropped if why else candidate).append((o, why) if why else o)
    counts = {}
    for o in candidate:
        counts[o[n.name]] = counts.get(o[n.name], 0) + 1
    unique = [o for o in candidate if counts[o[n.name]] == 1]
    dropped += [(o, "name shared by %d live sessions" % counts[o[n.name]]) for o in candidate if counts[o[n.name]] > 1]
    unique.sort(key=lambda o: (-score(o[n.model])[0], tuple(-x for x in (score(o[n.model])[1] + (0, 0, 0))[:3]), o[n.started]))
    return unique, dropped


def table_lines(candidate, dropped, n, now):
    lines = []
    for i, o in enumerate(candidate):
        lines.append("  %s %-24s %-20s %-5s age %-7s" % ("-> " if i == 0 else "   ", o[n.name][:24], (o[n.model] or "model unknown")[:20],
                                                         o[n.status] or "?", duration_text(now - o[n.started])))
    for o, why in dropped:
        lines.append("     %-24s %-20s %-5s excluded: %s" % (o[n.name][:24] or "(no name)", (o[n.model] or "-")[:20], o[n.status] or "?", why))
    return lines


# ------------------------------------------------------------------ resume after the 5-hour limit
def resume_status(pace, handled, now, fields, words):
    """Is a resume due? A dict with the four `fields` (ready, key, reason, detail) and r5, the reset in pace.json. ready True: pace.json shows a used-up
    5-hour window (five_hour_used >= 100) whose reset passed RESUME_DELAY ago and is not the `handled` one (key = that reset, recorded once).
    False: that window is still full (or inside the delay): everything waits for it. None, every other case (pace.json missing or stale, or
    already showing a newer window because a session went on): the transcripts decide. words: the three reasons, in this order."""
    def answer(ready, key, reason, detail):
        return dict(zip(fields, (ready, key, reason, detail)), r5=r5)
    u5, r5 = number(pace.get("five_hour_used")), number(pace.get("five_hour_resets_at"))
    if r5 and u5 is not None and u5 >= 100 and now < r5 + FIVE_HOURS:
        if now < r5 + RESUME_DELAY:
            return answer(False, None, words[1], "5-hour window full, resets %s; resume check at %s" % (local_time(r5), local_time(r5 + RESUME_DELAY)))
        if handled != int(r5):
            return answer(True, int(r5), words[0], "the 5-hour window reset at %s" % local_time(r5))
    return answer(None, None, words[2], "the limit stops are read from the transcripts")


def halt_reset(t, r5):
    """When the 5-hour window of a stop at `t` resets: pace.json's r5 when the stop lies in that window; at the latest the start of a newer window
    pace.json already shows (r5 - 5 h); otherwise at most 5 h after the stop."""
    if r5 and r5 - FIVE_HOURS <= t < r5:
        return r5
    if r5 and t < r5 - FIVE_HOURS:
        return min(t + FIVE_HOURS, r5 - FIVE_HOURS)
    return t + FIVE_HOURS


def limit_stopped(sessions, n, r5, now, warned, left_out, halt_of, held=None, every=False):
    """The sessions still stopped by a 5-hour limit whose reset (+ RESUME_DELAY) has passed: idle, not left_out(session), last assistant entry the
    429 (halt_of(path)), that stop not in `warned` (uuids) and not held(session, halt). every=True lists those whose reset has not come yet too."""
    out = []
    for o in sessions:
        if left_out(o) or o[n.status] != "idle":
            continue
        d = halt_of(o[n.path])
        if not d or d["uuid"] in warned or now - d["t"] > RESUME_MAX_AGE or (held and held(o, d)):
            continue
        reset = halt_reset(d["t"], r5)
        if every or now >= reset + RESUME_DELAY:
            out.append(dict(o, **{n.halt: d, n.reset: reset}))
    return sorted(out, key=lambda o: o[n.started])[:RESUME_MAX_SESSIONS]


def wake(stopped, n, warned, save, send, log):
    """Send the resume message to every stopped session once: the stop (uuid) goes into `warned` and save() writes it BEFORE send(session), so a
    crash or a slow relay never sends it twice. [(name, answer)]."""
    result = []
    for o in stopped:
        warned.append(o[n.halt]["uuid"])
        del warned[:-WARNED_KEPT]
        save()
        answer = send(o)
        log("resume alarm: '%s' (stopped %s) -> %s" % (o[n.name], local_time(o[n.halt]["t"]), answer))
        result.append((o[n.name], answer))
    return result
