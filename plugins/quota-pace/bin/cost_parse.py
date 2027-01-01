#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Transcript reader and price table for cost (stdlib only, no network, no prompt text is kept).

The price table, the cost formula and what makes ONE response out of its lines are tools/kit_core/usage_price.py, the transcript files and
their reader tools/kit_core/transcripts.py; here are the names, paths and texts of this plugin.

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
KINDS = ("main", "agent")     # kinds of a transcript, compared by cost_core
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


# ------------------------------------------------------------------ transcripts (the module is loaded on use: the status line prices a response but never scans)
def parse(path, excluding=None):
    """Read one transcript: {"reqs": [one dict per API response], "t0": first / "t1": last timestamp of the file (epoch, or None)}. A response has
    ts (its first line), model, in, out, cr (cache read), cw5 / cw1h (cache write 5m / 1h), adv (advisor calls), k (hash of the key).
    excluding: set of key hashes owned by another file (see cost_core.ownership); those responses are skipped here."""
    from kit_core import transcripts
    d = transcripts.parse(path, EFFORT, excluding)
    for r in d["reqs"]:
        del r[EFFORT]
    return d


def list_files():
    """[(kind, path, project, session)]; kind is 'main' (main conversation) or 'agent' (sub-agent, incl. Workflow agents)."""
    from kit_core import transcripts
    return transcripts.list_files(PROJ, KINDS)


def stat_signature(path):
    """[size, mtime in ns] of a file, None when it cannot be read."""
    from kit_core import transcripts
    return transcripts.stat_signature(path)
