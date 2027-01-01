#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""USD -> TRY rate for the status lines (stdlib only). The ONLY network access of the cost tools.

The rules (source TCMB, when a download is due, what is refused) are tools/kit_core/fx.py; here are only the names of this plugin:
the cache <config dir>/cost/fx.json {rate, date (TCMB date), t (fetched_at), tried (last attempt)} (0600) and the user agent.

refresh() is called only from the background refresh (cost_core.refresh_status), never from the status-line render path. A failed fetch
keeps the cached rate. Computation everywhere stays in USD; only the displayed value is multiplied by this rate (cost.money), so old sums
are shown at today's rate.
"""
import os
import sys
import time

BIN = os.path.dirname(os.path.realpath(__file__))
sys.path[:0] = [BIN, os.path.join(BIN, "..", "..", "..", "tools")]   # a --copy install has kit_core next to this file, the clone in tools/
from kit_core import fx  # noqa: E402
from kit_core.fx import last_release, parse  # noqa: E402,F401  (also the names of this file)

CLAUDE = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
FILE = os.path.join(CLAUDE, "cost", "fx.json")
FIELDS = ("rate", "date", "t", "tried")   # of the cache; cost.py reads "rate"
USER_AGENT = "cost/1"


def refresh(now=None, fetch=None):
    """Fetch and cache the rate when due. fetch: injectable fetcher (tests) returning the XML text. Never raises for a failed fetch."""
    return fx.refresh(FILE, FIELDS, time.time() if now is None else now, (lambda: fx.download(USER_AGENT)) if fetch is None else fetch)
