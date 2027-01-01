#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Transcript reader and price table for cost (stdlib only, no network, no prompt text is kept).

The price table, the cost formula and what makes ONE response out of its lines are tools/kit_core/usage_price.py; here are the names, paths
and texts of this plugin.

Reads Claude Code session transcripts:
  <config dir>/projects/<project>/<session>.jsonl                          main conversation
  <config dir>/projects/<project>/<session>/subagents/agent-*.jsonl        sub-agents (+ .meta.json: agentType only)
  <config dir>/projects/<project>/<session>/subagents/workflows/<wf>/agent-*.jsonl   Workflow sub-agents
The config dir is $CLAUDE_CONFIG_DIR, else ~/.claude.

Duplicates: Claude Code copies the earlier history into a resumed session's transcript (and copies the sub-agent files into the
new session folder), so the same API response can sit in several files. A response is identified by request_key() and is
counted ONCE across all files (cost_core.ownership picks the single file that owns it).

Prices live in ONE data file, cost-prices.json, next to this file. A local file replaces single models
(or the write multipliers) without touching the packaged copy: $COST_PRICES (a path) or <config dir>/cost/prices.json.
"""
import json
import os
import sys

BIN = os.path.dirname(os.path.realpath(__file__))
sys.path[:0] = [BIN, os.path.join(BIN, "..", "..", "..", "tools")]   # a --copy install has kit_core next to this file, the clone in tools/
from kit_core import usage_price  # noqa: E402

VERSION = 2  # parser version: part of the file-cache key, bump when a response is read or counted differently (here or in kit_core)
CLAUDE = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
PROJ = os.path.join(CLAUDE, "projects")
PRICE_PACKAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cost-prices.json")
PRICE_LOCAL = os.path.join(CLAUDE, "cost", "prices.json")
PRICE_ENV = "COST_PRICES"
# the key names of the price table; the local overrides have them too
PRICE_NAMES = {"models": "models", "write_multiplier": "writing_multiplier", "long_prompt_threshold": "long_prompt_threshold",
               "long_prompt_multiplier": "long_prompt_multiplier", "local_file": "local_file"}
PRICE_TEXTS = ("Could not read the price table: %s (%s)", "Invalid local price file: %s (%s)")
EFFORT = "effort"   # a field of kit_core that this plugin does not use: it is dropped, so results and state files have the fields they always had


# ------------------------------------------------------------------ price table
PriceError = usage_price.PriceError


def load_price():
    """Packaged price table, with the local override merged on top (model keys replace, the rest is kept).
    Returns the merged dict; raises PriceError when one of the two files is unreadable."""
    return usage_price.load_price(PRICE_PACKAGE, PRICE_LOCAL, PRICE_ENV, PRICE_NAMES, PRICE_TEXTS)


class Price(usage_price.Price):
    """USD per 1M tokens; model id matched by PREFIX, longest prefix wins. Unknown model -> find() returns None."""

    def __init__(self, d):
        super().__init__(d, PRICE_NAMES)


# The same functions under the names of this file, not wrapped: some run once per transcript line.
price_summary = usage_price.price_summary      # hash of the effective prices (cache key)
request_cost = usage_price.request_cost        # (price, response) -> (usd, advisor, unpriced tokens): the single cost formula
request_key = usage_price.request_key
key_summary = usage_price.key_summary
merge_usage = usage_price.merge_usage
request_burn = usage_price.finish_request


def new_request(ts, model, kh):
    """Empty accumulator for one API response (merge_usage fills it, request_burn finalizes it)."""
    r = usage_price.new_request(ts, model, kh, EFFORT)
    del r[EFFORT]
    return r


# ------------------------------------------------------------------ transcript parsing
def parse(path, excluding=None):
    """Read one transcript line by line. One dict per API response (see request_key):
    ts (first line of the response), model, in, out, cr (cache read), cw5 / cw1h (cache write 5m / 1h), adv (advisor calls),
    k (hash of the key). Streaming repeats the same response as several lines with a growing usage: the FINAL usage counts,
    taken as the per-field maximum over the lines (usage only grows within one response), never the sum.
    excluding: set of key hashes owned by another file (see cost_core.ownership); those responses are skipped here.
    Corrupt or partial lines are skipped. No prompt/answer text is read into the result. Returns {"reqs": [...], "t0": first / "t1": last timestamp of the file (epoch, or None)}."""
    requests = {}
    order = []
    last = None
    first = None
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if len(line) < 3:
                continue
            try:
                o = json.loads(line)
            except ValueError:
                continue
            if not isinstance(o, dict):
                continue
            ts = o.get("timestamp")
            e = None
            if isinstance(ts, str):
                try:
                    e = usage_price.ts_epoch(ts)
                except (ValueError, IndexError):
                    e = None
            if e is not None and (last is None or e > last):
                last = e
            if e is not None and (first is None or e < first):
                first = e
            if o.get("type") != "assistant" or o.get("isApiErrorMessage"):
                continue
            m = o.get("message")
            if not isinstance(m, dict):
                continue
            model = m.get("model") or ""
            if not isinstance(model, str) or not model or model.startswith("<"):
                continue
            u = m.get("usage")
            if not isinstance(u, dict):
                u = {}
            mid = request_key(o, m)
            if mid is None:
                continue
            kh = key_summary(mid)
            if excluding and kh in excluding:
                continue
            r = requests.get(mid)
            if r is None:
                r = new_request(e if e is not None else (last or 0.0), model, kh)
                requests[mid] = r
                order.append(r)
            merge_usage(r, u)
    for r in order:
        request_burn(r)
    return {"reqs": order, "t0": first, "t1": last}


def list_files():
    """[(kind, path, project, session)]; kind is 'main' (main conversation) or 'agent' (sub-agent, incl. Workflow agents)."""
    out = []
    if not os.path.isdir(PROJ):
        return out
    for proj in sorted(os.listdir(PROJ)):
        pd = os.path.join(PROJ, proj)
        if not os.path.isdir(pd):
            continue
        for name in sorted(os.listdir(pd)):
            path = os.path.join(pd, name)
            if os.path.isfile(path) and name.endswith(".jsonl"):
                out.append(("main", path, proj, name[:-6]))
            elif os.path.isdir(path):
                sd = os.path.join(path, "subagents")
                if not os.path.isdir(sd):
                    continue
                for a in sorted(os.listdir(sd)):
                    if a.startswith("agent-") and a.endswith(".jsonl"):
                        out.append(("agent", os.path.join(sd, a), proj, name))
                wd = os.path.join(sd, "workflows")
                if os.path.isdir(wd):
                    for wf in sorted(os.listdir(wd)):
                        wfd = os.path.join(wd, wf)
                        if not os.path.isdir(wfd):
                            continue
                        for a in sorted(os.listdir(wfd)):
                            if a.startswith("agent-") and a.endswith(".jsonl"):
                                out.append(("agent", os.path.join(wfd, a), proj, name))
    return out


def stat_signature(path):
    try:
        st = os.stat(path)
        return [st.st_size, st.st_mtime_ns]
    except OSError:
        return None
