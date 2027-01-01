#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Incremental API-price cost of ONE transcript file (used by the sub-agent status-line row; stdlib only, no network).

How a transcript is followed without reading it from the start again is tools/kit_core/cost_tail.py; here are the state folder, the field names
and the version of this plugin. Prices are those of cost_parse (cost-prices.json): one price table, one formula.

State: <config dir>/cost/agent/<name>.json (0600, written atomically); a state older than 7 days is deleted when a new one is made.
Never raises to the caller: total() returns None when anything is wrong (the caller then shows no cost).
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # python -I does not add the script directory

import cost_parse as CP  # noqa: E402  (also finds kit_core)
from kit_core import cost_tail  # noqa: E402

DIR = os.path.join(CP.CLAUDE, "cost", "agent")
VERSION = 2   # of the state files (2: English keys)
FIELDS = ("open", "closed", "unpriced", "turn0")   # of the state files
_price = None


def _price_table():
    global _price
    if _price is None:
        _price = CP.Price(CP.load_price())
    return _price


def _status_path(name):
    return cost_tail.state_path(DIR, name)


def total(path, name=None):
    """API-price USD of everything written to the transcript so far (the open response included), reading only new bytes.
    Returns None when the file is unreadable or the cost cannot be priced at all (unknown model only)."""
    r = cost_tail.cost(path, DIR, name or path, VERSION, FIELDS, _price_table, CP.new_request)
    return None if r is None else r[0]


def turn_total(path, name):
    """API-price USD of the MAIN session's own responses since its last real user prompt (the last action; agents excluded:
    they run in subagent files / sidechain lines and have their own rows). Incremental like total(); the first read of a long
    transcript starts at its last 16 MB. None when it cannot be computed."""
    r = cost_tail.cost(path, DIR, "main-" + name, VERSION, FIELDS, _price_table, CP.new_request, main=True)
    return None if r is None else r[1]


agent_file = cost_tail.agent_file


def main(argv):
    """cost_incremental.py <transcript.jsonl>: print its API-price USD (diagnostics)."""
    if len(argv) != 2:
        sys.stderr.write(__doc__)
        return 2
    v = total(argv[1])
    print("-" if v is None else "%.4f" % v)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
