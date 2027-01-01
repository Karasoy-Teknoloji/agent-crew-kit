"""The API-price cost of ONE transcript that is still being written, for a status line: every call reads only the bytes added since the last one.

Per transcript a small state file holds the offset after the last COMPLETE line, the summed cost of the closed responses and the one response
that is still open. A streamed response is written as several lines with a growing usage and only its final usage counts, so it is closed when the
next response starts. What a response is and what it costs: usage_price.py.

  state   {"v": version, "off": offset, "usd": sum, <open>: response or null, <closed>: [key hash, ...], <unpriced>: tokens without a price,
          <turn>: the sum when the last turn began (main conversation only)}; mode 0600, written atomically, deleted after STATE_DAYS

Nothing here raises for a file: no cost is shown then.

Values a side passes: the folder of the state files and the name of each, the version it wrote them with, its four field names in the order
above, and two functions: one returns its price table (usage_price.Price), one an empty response (usage_price.new_request with its effort field).
"""
import json
import os
import time

from kit_core.usage_price import finish_request, key_summary, merge_usage, request_cost, request_key

STATE_DAYS = 7
FIRST_READ = 16 * 1024 * 1024   # first read of a long main transcript: only its last 16 MB
CLOSED_KEPT = 24                # keys of the last closed responses (guards against a response repeated later in the file)


def state_path(folder, name):
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in name)[:120]
    return os.path.join(folder, safe + ".json")


def _read_state(path, version):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and d.get("v") == version:
            return d
    except (OSError, ValueError):
        pass
    return None


def _write_state(path, d):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp = "%s.tmp%d" % (path, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(d, f, separators=(",", ":"))
    os.replace(tmp, path)


def _delete_old(folder):
    limit = time.time() - STATE_DAYS * 86400
    try:
        for name in os.listdir(folder):
            path = os.path.join(folder, name)
            try:
                if os.stat(path).st_mtime < limit:
                    os.remove(path)
            except OSError:
                pass
    except OSError:
        pass


def _cost(price, response):
    """(USD with the advisor calls, unpriced tokens) of an open response; the response itself stays open."""
    usd, advisors, unpriced = request_cost(price, finish_request(dict(response, adv=list(response["adv"]))))
    return (usd or 0.0) + sum(x for _m, x in advisors), unpriced


def _close(d, price, fields):
    """Close the open response: add its cost to the sum."""
    open_, closed, unpriced, _turn = fields
    response = d[open_]
    if response is None:
        return
    usd, tokens = _cost(price, response)
    d["usd"] += usd
    d[unpriced] += tokens
    d[closed] = (d[closed] + [response["k"]])[-CLOSED_KEPT:]
    d[open_] = None


def is_prompt(o):
    """True for a line that is the user's own prompt (not a tool result, a meta/system injection or a compact summary)."""
    if o.get("type") != "user" or o.get("isSidechain") or o.get("isMeta") or o.get("isCompactSummary"):
        return False
    m = o.get("message")
    c = m.get("content") if isinstance(m, dict) else None
    if isinstance(c, str):
        return bool(c.strip())
    if isinstance(c, list):
        types = {x.get("type") for x in c if isinstance(x, dict)}
        return "tool_result" not in types and bool(types & {"text", "image"})
    return False


def _read_line(d, line, price, fields, new_request, main):
    open_, closed, _unpriced, turn = fields
    try:
        o = json.loads(line)
    except ValueError:
        return
    if not isinstance(o, dict):
        return
    if main and is_prompt(o):
        _close(d, price, fields)
        d[turn] = d["usd"]
        return
    if o.get("type") != "assistant" or o.get("isApiErrorMessage") or (main and o.get("isSidechain")):
        return
    m = o.get("message")
    if not isinstance(m, dict):
        return
    model = m.get("model") or ""
    if not isinstance(model, str) or not model or model.startswith("<"):
        return
    key = request_key(o, m)
    if key is None:
        return
    kh = key_summary(key)
    response = d[open_]
    if response is None or response["k"] != kh:
        if kh in d[closed]:
            return              # a response already counted, repeated later in the file
        _close(d, price, fields)
        response = d[open_] = new_request(0.0, model, kh)
    u = m.get("usage")
    merge_usage(response, u if isinstance(u, dict) else {})


def cost(path, folder, name, version, fields, price_table, new_request, main=False):
    """(USD of everything written to the transcript so far, USD since the last prompt of the user), the open response included, or None when the
    file is unreadable or there is no price table. main=True (the file of the main conversation): a prompt starts a new turn, lines of sub-agents
    are skipped, and the first read of a long file starts FIRST_READ bytes before its end."""
    open_, closed, unpriced, turn = fields
    try:
        price = price_table()
        state = state_path(folder, name)
        size = os.stat(path).st_size
        d = _read_state(state, version)
        new = d is None or size < d["off"]      # no state yet, or the file was truncated or replaced: start over
        if new:
            d = {"v": version, "off": 0, "usd": 0.0, open_: None, closed: [], unpriced: 0}
        changed = new
        if new and main and size > FIRST_READ:     # start at a line boundary near the end
            with open(path, "rb") as f:
                f.seek(size - FIRST_READ)
                i = f.read(65536).find(b"\n")
            d["off"] = size - FIRST_READ + (i + 1 if i >= 0 else 0)
        if size > d["off"]:
            with open(path, "rb") as f:
                f.seek(d["off"])
                data = f.read()
            last = data.rfind(b"\n")
            if last >= 0:               # only complete lines; a half-written last line is read on the next call
                for line in data[: last + 1].splitlines():
                    if len(line) > 2:
                        _read_line(d, line.decode("utf-8", "replace"), price, fields, new_request, main)
                d["off"] += last + 1
                changed = True
        if changed:
            if new:
                _delete_old(folder)
            try:
                _write_state(state, d)
            except OSError:      # e.g. Windows refuses os.replace while another refresh reads the file: computed again next time
                pass
        total = d["usd"] + (_cost(price, d[open_])[0] if d[open_] is not None else 0.0)
        return total, total - d.get(turn, 0.0)
    except Exception:
        return None


def agent_file(transcript_path, agent_id):
    """Path of a sub-agent transcript: <session transcript minus .jsonl>/subagents/agent-<id>.jsonl, else under workflows/<wf>/.
    None when it is not there (yet)."""
    if not isinstance(transcript_path, str) or not transcript_path.endswith(".jsonl") or not isinstance(agent_id, str):
        return None
    if not agent_id or any(c in agent_id for c in "/\\"):
        return None
    folder = os.path.join(transcript_path[:-6], "subagents")
    name = "agent-%s.jsonl" % agent_id
    path = os.path.join(folder, name)
    if os.path.isfile(path):
        return path
    workflows = os.path.join(folder, "workflows")
    try:
        for w in os.listdir(workflows):
            path = os.path.join(workflows, w, name)
            if os.path.isfile(path):
                return path
    except OSError:
        pass
    return None
