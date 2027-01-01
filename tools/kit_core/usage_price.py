"""What the API responses in a Claude Code transcript would cost at API list prices: the price table, the one cost formula, and the rules that
make ONE response out of the lines it was written as.

Nothing here knows where a file is or reads a clock. Values a side passes:

  package, local, env   paths of the packaged table and of the local override, and the environment variable that points to another override
  texts                 (text for an unreadable package, text for an unreadable override), each with two %s: the path and the reason
  names                 the key names of the side's price table, one mapping for all functions:
                        "models", "write_multiplier", "long_prompt_threshold", "long_prompt_multiplier", and "local_file", the key under which
                        load_price() records the override it used
  effort_field          the name of the effort in a response dict

The table: {models: {model id prefix: {"in", "out", "read", and for a model with a long-prompt tier its threshold and multiplier}},
write_multiplier: {"5m", "1h"}}, in USD per 1M tokens. The names "in", "out", "read", "5m" and "1h" are fixed.

A response: {"ts", "model", effort_field, "k" (hash of its key), "in", "out", "cr" (cache read), "cw5" / "cw1h" (cache write 5 minutes / 1 hour),
"adv" (advisor calls: dicts with model, in, out, cr, cw5, cw1h)}.

A side that caches results keeps a number of its own in the cache key and raises it when a new version of this module counts differently.
"""
import datetime
import hashlib
import json
import os
import re

_EPOCH_DAY = datetime.date(1970, 1, 1).toordinal()
_TS_CACHE_MAX = 300000
_ts_cache = {}


def ts_epoch(s):
    """'2026-10-02T10:25:33.736Z' -> epoch seconds (float, UTC)."""
    k = s[:19]
    base = _ts_cache.get(k)
    if base is None:
        year, month, day, hour, minute, second = int(s[0:4]), int(s[5:7]), int(s[8:10]), int(s[11:13]), int(s[14:16]), int(s[17:19])
        days = datetime.date(year, month, 1).toordinal() - _EPOCH_DAY + day - 1      # calendar.timegm, whose import costs a status line 2 ms
        base = ((days * 24 + hour) * 60 + minute) * 60 + second
        if len(_ts_cache) > _TS_CACHE_MAX:
            _ts_cache.clear()
        _ts_cache[k] = base
    frac = 0.0
    if len(s) > 20 and s[19] == ".":
        j = 20
        while j < len(s) and s[j].isdigit():
            j += 1
        if j > 20:
            frac = float("0." + s[20:j])
    return base + frac


def _int(x):
    try:
        return int(x or 0)
    except (TypeError, ValueError):
        return 0


# ---- price table

class PriceError(Exception):
    """The packaged table or the local override cannot be read."""


def _read_json(path):
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    if not isinstance(d, dict):
        raise ValueError("root is not an object")
    return d


def load_price(package, local, env, names, texts):
    """The packaged table with the override merged on top (model keys and write multipliers replace, the rest is kept). The override is the file
    that `env` names, else `local`; one that does not exist is none. Raises PriceError when a file that is there cannot be read."""
    try:
        d = _read_json(package)
    except (OSError, ValueError) as e:
        raise PriceError(texts[0] % (package, e))
    local = os.environ.get(env) or local
    if os.path.isfile(local):
        try:
            o = _read_json(local)
        except (OSError, ValueError) as e:
            raise PriceError(texts[1] % (local, e))
        models, write = names["models"], names["write_multiplier"]
        d[models] = dict(d.get(models) or {}, **(o.get(models) or {}))
        if o.get(write):
            d[write] = dict(d.get(write) or {}, **o[write])
        d[names["local_file"]] = local
    return d


def price_summary(d):
    """Hash of the effective prices: changes whenever the packaged table or an override changes (for a cache key)."""
    return hashlib.md5(json.dumps(d, sort_keys=True).encode("utf-8")).hexdigest()


class Price:
    """A table ready for lookups. The model id is matched by PREFIX, the longest prefix wins."""

    def __init__(self, d, names):
        self.models = d.get(names["models"], {})
        c = d.get(names["write_multiplier"], {})
        self.w5 = float(c.get("5m", 1.25))
        self.w1 = float(c.get("1h", 2.0))
        self.long_threshold, self.long_multiplier = names["long_prompt_threshold"], names["long_prompt_multiplier"]
        self.keys = sorted(self.models, key=len, reverse=True)
        self._found = {}

    def find(self, model):
        """The prices of a model id, None when no prefix matches."""
        if model in self._found:
            return self._found[model]
        p = None
        for k in self.keys:
            if model.startswith(k):
                p = self.models[k]
                break
        self._found[model] = p
        return p


def request_cost(price, r):
    """API list-price cost of ONE finished response: (usd, advisor, unpriced_tokens).
    usd = cost of the response itself, None when its model is not in the table (then its tokens count as unpriced);
    advisor = [(advisor model, usd)] for the advisor calls inside the response (an unpriced advisor model is skipped and its tokens
    counted as unpriced). A prompt longer than the model's threshold multiplies the whole response."""
    unpriced = 0
    pr = price.find(r["model"])
    if pr is None:
        usd = None
        unpriced += r["in"] + r["out"] + r["cr"] + r["cw5"] + r["cw1h"]
    else:
        prompt = r["in"] + r["cr"] + r["cw5"] + r["cw1h"]
        threshold = pr.get(price.long_threshold)
        multiplier = float(pr.get(price.long_multiplier, 1)) if threshold and prompt > threshold else 1.0
        i = pr["in"]
        usd = (r["in"] * i + r["out"] * pr["out"] + r["cr"] * pr["read"]
               + r["cw5"] * price.w5 * i + r["cw1h"] * price.w1 * i) / 1e6 * multiplier
    advisor = []
    for a in r.get("adv") or []:
        pa = price.find(a["model"])
        if pa is None:
            unpriced += a["in"] + a["out"] + a["cr"] + a["cw5"] + a["cw1h"]
            continue
        advisor.append((a["model"], (a["in"] * pa["in"] + a["out"] * pa["out"] + a["cr"] * pa["read"]
                                     + (a["cw5"] * price.w5 + a["cw1h"] * price.w1) * pa["in"]) / 1e6))
    return usd, advisor, unpriced


# ---- one response out of its lines

def request_key(o, m):
    """Stable identity of ONE API response (`o` the transcript line, `m` its message): message.id, else requestId, else the line's uuid.
    Why message.id first: in real transcripts message.id and requestId are 1:1 (never one id with two requestIds or the other
    way round), and every copy of a response carries both, so either one identifies it; message.id is the one the API assigns.
    uuid is the last resort only: it is per transcript LINE (a streamed response is written as several lines with different
    uuids), so it cannot merge streaming chunks and counts each line once. Claude Code writes message.id on every assistant line."""
    k = m.get("id") or o.get("requestId") or o.get("uuid")
    return k if isinstance(k, str) and k else None


def key_summary(k):
    """Short stable hash of a request key (to store instead of the id itself; 48 bits)."""
    return hashlib.blake2b(k.encode("utf-8", "replace"), digest_size=6).hexdigest()


_EFFORT = re.compile(r"^[a-z0-9_-]{1,16}\Z")


def read_effort(o):
    """The effort of one transcript line, "" when the line carries none or it is not a plain word: never a guessed value."""
    e = o.get("effort")
    return e if isinstance(e, str) and _EFFORT.match(e) else ""


def new_request(ts, model, key_hash, effort_field):
    """Empty accumulator for one response (merge_usage fills it, finish_request finalizes it)."""
    return {"ts": ts, "model": model, effort_field: "", "k": key_hash, "in": 0, "out": 0, "cr": 0, "_cc": 0, "_w1": 0, "_w5": 0, "adv": []}


def merge_usage(r, u):
    """Merge one line's usage block into the accumulator: per-field MAXIMUM (a streamed response is written as several lines with a
    growing usage; never summed). Advisor iterations: the last line that carries them wins."""
    r["in"] = max(r["in"], _int(u.get("input_tokens")))
    r["cr"] = max(r["cr"], _int(u.get("cache_read_input_tokens")))
    cc = u.get("cache_creation") if isinstance(u.get("cache_creation"), dict) else {}
    r["_cc"] = max(r["_cc"], _int(u.get("cache_creation_input_tokens")))
    r["_w1"] = max(r["_w1"], _int(cc.get("ephemeral_1h_input_tokens")))
    r["_w5"] = max(r["_w5"], _int(cc.get("ephemeral_5m_input_tokens")))
    r["out"] = max(r["out"], _int(u.get("output_tokens")))
    adv = []
    for step in u.get("iterations") or []:
        if not isinstance(step, dict) or step.get("type") != "advisor_message":
            continue
        cc = step.get("cache_creation") if isinstance(step.get("cache_creation"), dict) else {}
        w1 = _int(cc.get("ephemeral_1h_input_tokens"))
        w5 = _int(cc.get("ephemeral_5m_input_tokens"))
        total = _int(step.get("cache_creation_input_tokens"))
        if w1 + w5 < total:
            w5 += total - (w1 + w5)
        adv.append({"model": step.get("model") or "", "in": _int(step.get("input_tokens")),
                    "out": _int(step.get("output_tokens")), "cr": _int(step.get("cache_read_input_tokens")),
                    "cw5": w5, "cw1h": w1})
    if len(adv) >= len(r["adv"]):
        r["adv"] = adv


def finish_request(r):
    """Finalize an accumulator in place: cache writes split into 5 minutes / 1 hour (what no line attributes counts as 5 minutes)."""
    w1, w5, total = r.pop("_w1"), r.pop("_w5"), r.pop("_cc")
    if w1 + w5 < total:
        w5 += total - (w1 + w5)
    r["cw5"], r["cw1h"] = w5, w1
    return r
