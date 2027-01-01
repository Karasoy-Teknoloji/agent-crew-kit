#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Quota calibration for cost: how many API-price dollars one percent of the WEEKLY limit is worth ("real $").

The calibration itself (windows of the quota history, robust ratio, result file) is tools/kit_core/cost_ratio.py; here are this plugin's paths and
field names, and where the plan price comes from.

real $ of an agent = its API $ / (API $ per 100 %) x W, with W = plan price x 12 / 52 (what one limit week costs on the plan).
Plan price: pace-plan.json "plan_usd_monthly" > CLAUDE_SHARED_PLAN / ~/.config/claude-shared/plan (100|200) > the account tier in
.credentials.json (only subscriptionType and rateLimitTier are read, nothing else) > unknown (then no "real $").
Result file: <config dir>/cost/ratio.json (0600), refreshed in the background by cost_core.refresh_status.
"""
import json
import os
import sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "..", "tools"))  # repo layout: tools/hidden.py (a --copy install ships it next to this file)
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from hidden_loader import hidden  # noqa: E402  (one hidden-launch helper)
from kit_core import cost_ratio  # noqa: E402
import time
import types

FAKE_RESET = cost_ratio.FAKE_RESET
CLAUDE = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
DIR = os.path.join(CLAUDE, "cost")
RATIO = os.path.join(DIR, "ratio.json")
HISTORY = os.path.join(CLAUDE, "pace-history.csv")
# The field names of ratio.json; files with them are on disk
NAMES = types.SimpleNamespace(dropped="dropped", step="step", median="median", window_days="window_days", week_usd="week_usd", coefficient="coefficient",
                              missing="missing")
MISSING = ("plan", "data")   # what is missing for a result

points = cost_ratio.points
week_usd = cost_ratio.week_usd


def compute_ratio(lines, minutes, now=None):
    """lines: [(ts, week_used, week_resets_at)]; minutes: {minute index: usd}. Returns a dict
    {usd_per_pct, n, dropped, step, median, window_days} or None when there is not enough data."""
    return cost_ratio.compute(lines, minutes, NAMES, now)


def _keychain_tier(config_dir=None):
    """macOS only: rateLimitTier/subscriptionType from the Keychain item "Claude Code-credentials" (the blob also holds OAuth
    tokens: it is parsed in-process and only those two strings are kept). Cached as a tier string in <config>/plan-tier.cache
    (TTL 1 day, failures cached for 10 minutes) so the status line does not spawn `security` on every refresh. Fails silently."""
    if sys.platform != "darwin":
        return ""
    cache = os.path.join(config_dir or CLAUDE, "plan-tier.cache")
    try:
        with open(cache, encoding="utf-8") as f:
            lines = f.read().split("\n")
        if time.time() - os.path.getmtime(cache) < (86400 if lines[0] == "ok" else 600):
            return lines[1] if len(lines) > 1 else ""
    except (OSError, ValueError):
        pass
    tier = ""
    try:
        import subprocess
        r = hidden.run(["security", "find-generic-password", "-s", "Claude Code-credentials", "-w"],
                           capture_output=True, timeout=2, stdin=subprocess.DEVNULL)
        o = (json.loads(r.stdout.decode("utf-8", "replace") or "{}").get("claudeAiOauth") or {}) if r.returncode == 0 else {}
        tier = (str(o.get("rateLimitTier") or "") + " " + str(o.get("subscriptionType") or "")).strip().lower()
    except Exception:
        tier = ""
    try:
        os.makedirs(os.path.dirname(cache), exist_ok=True)
        with open(cache, "w", encoding="utf-8") as f:
            f.write(("ok\n" if tier else "none\n") + tier)
    except OSError:
        pass
    return tier


def plan_identity(config_dir=None):
    """Monthly plan price from the account tier: max_20x -> 200, max_5x -> 100, pro -> 20; anything else (team default tier,
    enterprise, unknown, nothing readable) -> None. Sources in order, only tier strings are looked at:
    1. <config>/.credentials.json claudeAiOauth (Linux/Windows), 2. oauthAccount.userRateLimitTier in .claude.json (no secrets;
    this is where macOS has it), 3. macOS Keychain (see _keychain_tier)."""
    cfg = config_dir or CLAUDE
    sources = []
    try:
        with open(os.path.join(cfg, ".credentials.json"), encoding="utf-8") as f:
            o = json.load(f).get("claudeAiOauth") or {}
        sources.append((str(o.get("rateLimitTier") or "").lower(), str(o.get("subscriptionType") or "").lower()))
    except (OSError, ValueError, AttributeError):
        pass
    for path in (os.path.join(cfg, ".claude.json"), os.path.join(os.path.expanduser("~"), ".claude.json")):
        try:
            with open(path, encoding="utf-8") as f:
                h = json.load(f).get("oauthAccount") or {}
            sources.append((str(h.get("userRateLimitTier") or "").lower(), ""))
            break
        except (OSError, ValueError, AttributeError):
            continue
    kt = None
    while True:
        for tier, kind in sources:
            price, _ = cost_ratio.tier_price(tier, kind)
            if price:
                return price
        if kt is not None:
            return None
        kt = _keychain_tier(cfg)
        sources = [(kt, kt.split()[-1] if kt else "")]


def plan_monthly(config_dir=None):
    """Monthly plan price in USD: pace-plan.json plan_usd_monthly, else the claude-shared plan setting, else the account tier."""
    v = cost_ratio.plan_of_file(os.path.join(config_dir or CLAUDE, "pace-plan.json"))
    if v:
        return v
    import settings   # tools/settings.py, the one config-key reader (personal key: no team-config value)
    v = cost_ratio.plan_of_text(settings.value("plan", "CLAUDE_SHARED_PLAN", team=False))
    if v:
        return v
    p = plan_identity(config_dir)
    return float(p) if p else None


def refresh(files, now=None):
    """Recompute and write ratio.json from the scan. Keeps the previous file when there is not enough data yet."""
    plan = plan_monthly()
    return cost_ratio.refresh(RATIO, cost_ratio.read_history(HISTORY), cost_ratio.minute_sums(files, "min"), plan, MISSING, NAMES, now)


def read_coefficient(now=None):
    """real $ = API $ x coefficient. None when ratio.json is missing, stale or has no result."""
    return cost_ratio.read_coefficient(RATIO, NAMES, now)
