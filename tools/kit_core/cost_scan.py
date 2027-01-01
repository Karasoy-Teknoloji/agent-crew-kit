"""Sums the API-price cost of every transcript per file, day, hour and minute, with a cache: a file is read again only when it changed.

Every response is counted once across ALL files (ownership), so the sums of a file depend on which of its responses it owns; its cache entry keeps
a hash of the responses that belong to another file ("hx") and the file is read again when that set changes.

  file sums   {<signature>, <main>: bool, "proj", "sid", <type>: agent type, <first>: first day, <day>: {day: {"model": {model: sums}, <adv>:
              {model: [calls, usd, in, out, cr, cw5, cw1h]}, <effort>: {"model|effort": sums}}}, <hour>: {UTC hour: [{model: usd}, advisor usd,
              {"model|effort": usd}]}, <minute>: {UTC minute: usd}, <unpriced>: tokens, "hx", "t0", "t1", "fork", "ids": [key hash, ...]}
              sums = [n, in, out, cr, cw5, cw1h, usd]
  cache       {<key>: text, <files>: {path below the projects folder: file sums}}

Values a side passes: paths, the cache key (raise a number in it when this module or the reader counts differently), a function that reads one
transcript (transcripts.parse), the function epoch -> day, and its names `n`: an object with the attributes signature, main, type, first, day,
hour, minute, unpriced, adv, key, files, unknown (an agent without a type) and effort (the effort field of a response and of the sums, None = no
split by effort), no_effort (a response without one).
"""
import datetime
import hashlib
import json
import logging
import os
import sys
import time

from kit_core.transcripts import stat_signature
from kit_core.usage_price import request_cost

MINUTE_DAYS = 8    # days of minute sums kept (a quota calibration looks back 7 days)


def warn(text, logger):
    """A warning for the console and for the run log of a scheduled run (`logger`, when it has a handler). sys.stderr is None under pythonw
    (Task Scheduler): a bare .write() there would end a run that had only a warning to report."""
    try:
        if sys.stderr is not None:
            sys.stderr.write(text)
    except Exception:
        pass
    try:
        lg = logging.getLogger(logger)
        if lg.handlers:
            lg.warning("%s", text.strip())
    except Exception:
        pass


def time_zone(name, unknown):
    """The zone of the day boundary, None = the system's local one ("local", or a name nobody knows: `unknown`(name) is called then)."""
    if name.lower() == "local":
        return None
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:
        pass
    if name.upper() == "UTC":
        return datetime.timezone.utc
    if name == "Europe/Istanbul":
        return datetime.timezone(datetime.timedelta(hours=3))  # tzdata missing (e.g. Windows): Istanbul has been UTC+3 since 2016
    unknown(name)
    return None


def day_of(tz):
    """A function epoch -> 'YYYY-MM-DD' in the zone; it remembers the days of the 10-minute steps it has seen."""
    seen = {}

    def day(e):
        k = int(e // 600)
        d = seen.get(k)
        if d is None:
            d = datetime.datetime.fromtimestamp(k * 600, tz).strftime("%Y-%m-%d")
            if len(seen) > 50000:
                seen.clear()
            seen[k] = d
        return d
    return day


def write_private(path, text):
    """Replace a file in one step; its owner only can read it."""
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp = "%s.tmp%d" % (path, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def read_meta(path):
    """Only agentType and parentAgentId of a sub-agent's .meta.json; the description is never read or stored."""
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return {}
    return {k: d[k] for k in ("agentType", "parentAgentId") if isinstance(d, dict) and d.get(k)}


def file_sums(price, main, project, session, signature, meta, responses, n, day_of_epoch):
    """The sums of one transcript from its (already de-duplicated) responses."""
    F = {n.signature: signature, n.main: main, "proj": project, "sid": session, n.type: "" if main else (meta.get("agentType") or n.unknown),
         n.first: None, n.day: {}, n.hour: {}, n.minute: {}, n.unpriced: 0}
    minute_limit = time.time() - MINUTE_DAYS * 86400
    if not responses:
        return F
    F[n.first] = day_of_epoch(min(r["ts"] for r in responses))
    days, hours, minutes, adv, effort = F[n.day], F[n.hour], F[n.minute], n.adv, n.effort
    for r in responses:
        d = day_of_epoch(r["ts"])
        G = days.get(d)
        if G is None:
            G = days[d] = {"model": {}, adv: {}, effort: {}} if effort else {"model": {}, adv: {}}
        a = G["model"].setdefault(r["model"], [0, 0, 0, 0, 0, 0, 0.0])
        a[0] += 1
        a[1] += r["in"]
        a[2] += r["out"]
        a[3] += r["cr"]
        a[4] += r["cw5"]
        a[5] += r["cw1h"]
        h = str(int(r["ts"] // 3600))
        H = hours.get(h)
        if H is None:
            H = hours[h] = [{}, 0.0, {}] if effort else [{}, 0.0]
        if effort:
            ek = "%s|%s" % (r["model"], r.get(effort) or n.no_effort)
            b = G[effort].setdefault(ek, [0, 0, 0, 0, 0, 0, 0.0])
            b[0] += 1
            b[1] += r["in"]
            b[2] += r["out"]
            b[3] += r["cr"]
            b[4] += r["cw5"]
            b[5] += r["cw1h"]
        usd, advisors, unpriced = request_cost(price, r)
        F[n.unpriced] += unpriced
        if usd is not None:
            a[6] += usd
            H[0][r["model"]] = H[0].get(r["model"], 0.0) + usd
            if effort:
                b[6] += usd
                H[2][ek] = H[2].get(ek, 0.0) + usd
        total = usd or 0.0
        for call in r.get("adv") or []:   # advisor tokens of priced models only, like the advisor's cost
            if price.find(call["model"]) is not None:
                x = G[adv].setdefault(call["model"], [0, 0.0, 0, 0, 0, 0, 0])
                if effort:   # the call carries no effort of its own
                    b = G[effort].setdefault("%s|%s" % (call["model"], n.no_effort), [0, 0, 0, 0, 0, 0, 0.0])
                for j, key in enumerate(("in", "out", "cr", "cw5", "cw1h")):
                    x[2 + j] += call[key]
                    if effort:
                        b[1 + j] += call[key]
        for model, c in advisors:
            total += c
            x = G[adv].setdefault(model, [0, 0.0, 0, 0, 0, 0, 0])
            x[0] += 1
            x[1] += c
            if effort:
                ek = "%s|%s" % (model, n.no_effort)
                G[effort].setdefault(ek, [0, 0, 0, 0, 0, 0, 0.0])[6] += c
                H[2][ek] = H[2].get(ek, 0.0) + c
            H[0][model] = H[0].get(model, 0.0) + c
            H[1] += c
        if total and r["ts"] >= minute_limit:
            k = str(int(r["ts"] // 60))
            minutes[k] = minutes.get(k, 0.0) + total
    F[n.minute] = {k: round(v, 5) for k, v in minutes.items()}
    for G in days.values():
        for a in G["model"].values():
            a[6] = round(a[6], 6)
        for x in G[adv].values():
            x[1] = round(x[1], 6)
        if effort:
            for b in G[effort].values():
                b[6] = round(b[6], 6)
    for H in hours.values():
        H[0] = {m: round(v, 6) for m, v in H[0].items()}
        H[1] = round(H[1], 6)
        if effort:
            H[2] = {k: round(v, 6) for k, v in H[2].items()}
    return F


def ownership(inputs, main):
    """One owner file per API response. inputs: {rel: {<main>, "fork", "t0", "t1", "ids"}} -> {rel: set of key hashes owned by
    ANOTHER file (to be skipped there)}. A resumed session copies the earlier history into its own transcript (and the sub-agent
    files into its folder); each response must be counted once, in the file that owns it. Rank, smallest wins: main conversation
    before sub-agent, non-fork before fork agent, earlier first timestamp (the original session started before its resumed copy),
    earlier last timestamp (the original stopped when the copy was made), then path. Deterministic, so every run and every machine
    picks the same owner; the owner only decides main/sub, session and project attribution, never the total."""
    inf = float("inf")
    order = {}
    for rel, E in inputs.items():
        order[rel] = (0 if E[main] else 1, 1 if E["fork"] else 0, E["t0"] if E["t0"] is not None else inf,
                      E["t1"] if E["t1"] is not None else inf, rel)
    owner = {}
    for rel, E in inputs.items():
        for i in E["ids"]:
            c = owner.get(i)
            if c is None or order[rel] < order[c]:
                owner[i] = rel
    return {rel: {i for i in E["ids"] if owner[i] != rel} for rel, E in inputs.items()}


def _load_cache(path, key, n):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        if d.get(n.key) == key:
            return d.get(n.files) or {}
    except Exception:
        pass
    return {}


def scan(files, root, main_kind, parse, price, cache_path, key, n, day_of_epoch, not_written, use_cache=True):
    """({path below `root`: file sums} of all transcripts, number of files summed in this run). `files`: transcripts.list_files();
    parse(path, excluding) reads one; not_written(error) is called when the cache cannot be saved."""
    cache = _load_cache(cache_path, key, n) if use_cache else {}
    new = {}
    fresh = {}     # rel -> responses of the files read in this run (unfiltered)
    info = {}      # rel -> (main, path, project, session, signature, meta)
    inputs = {}
    for kind, path, project, session in files:
        rel = os.path.relpath(path, root)
        signature = stat_signature(path)
        if signature is None:
            continue
        main, meta = kind == main_kind, {}
        if not main:
            meta_path = path[:-6] + ".meta.json"
            signature = signature + (stat_signature(meta_path) or [])
            meta = read_meta(meta_path)
        info[rel] = (main, path, project, session, signature, meta)
        e = cache.get(rel)
        if e is not None and e.get(n.signature) == signature and "ids" in e:
            inputs[rel] = e
            continue
        try:
            P = parse(path, None)
        except OSError:
            del info[rel]
            continue
        fresh[rel] = P["reqs"]
        inputs[rel] = {n.main: main, "fork": bool(meta.get("parentAgentId") or meta.get("agentType") == "fork"),
                       "t0": P["t0"], "t1": P["t1"], "ids": [r["k"] for r in P["reqs"]]}
    excluding = ownership(inputs, n.main)
    changed = False
    summed = 0
    for rel, (main, path, project, session, signature, meta) in info.items():
        G, others = inputs[rel], excluding[rel]
        hx = hashlib.md5(",".join(sorted(others)).encode("ascii")).hexdigest()[:12] if others else ""
        if rel not in fresh and G.get("hx", "") == hx:
            new[rel] = G
            continue
        try:
            if rel in fresh:
                responses = [r for r in fresh[rel] if r["k"] not in others] if others else fresh[rel]
            else:
                responses = parse(path, others)["reqs"]
            F = file_sums(price, main, project, session, signature, meta, responses, n, day_of_epoch)
        except OSError:
            continue
        F.update({"hx": hx, "t0": G["t0"], "t1": G["t1"], "fork": G["fork"], "ids": G["ids"]})
        new[rel] = F
        changed = True
        summed += 1
    # old minutes are dropped on every write, also from files that were not read again (the cache would only grow)
    oldest = int((time.time() - MINUTE_DAYS * 86400) // 60)
    for F in new.values():
        minutes = F.get(n.minute)
        if minutes and any(int(k) < oldest for k in minutes):
            F[n.minute] = {k: v for k, v in minutes.items() if int(k) >= oldest}
            changed = True
    if changed or set(new) != set(cache):
        try:
            write_private(cache_path, json.dumps({n.key: key, n.files: new}, ensure_ascii=False, separators=(",", ":")))
        except OSError as e:
            not_written(e)
    return new, summed
