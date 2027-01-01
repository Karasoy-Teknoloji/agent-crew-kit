#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""cost core: texts, tables, panel and CLI over the transcript scan (tools/kit_core/cost_scan.py), the daily and hourly records
(cost_records.py) and the views (cost_views.py); here are this plugin's paths, field names and versions (entry and the --status fast path are in cost.py)."""
import argparse
import datetime
import json
import os
import sys
import time
import types
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # python -I does not add the script directory

import cost_parse as CP  # noqa: E402  parser + price table (single source); also finds kit_core
from cost import SCRIPT, CLAUDE, DIR, STATUS, TZ_NAME, HOURLY_DAYS, WINDOWS, write_status, window_parts, _tz  # noqa: E402,F401  (paths and window rule live in one place)
from kit_core import cost_records, cost_scan, cost_views  # noqa: E402

DAILY = os.path.join(DIR, "daily.jsonl")
HOURLY = os.path.join(DIR, "hourly.jsonl")
CACHE = os.path.join(DIR, "cache.json")
VERSION = 2          # daily record schema (2: English keys); when it grows, old rows are overwritten on days that are recomputed
CACHE_VERSION = 6      # per-file cache schema (4: + per-minute usd buckets "min"; 5: + advisor tokens; 6: English keys)

# The field names of this plugin's state files, records and JSON output, for kit_core. Files with them are on disk: a changed name loses their history.
NAMES = types.SimpleNamespace(
    # the file cache (cost_scan)
    signature="signature", main="main", type="type", first="first", day="day", hour="hour", minute="min", unpriced="unpriced", adv="adv", key="key",
    files="files", unknown="unknown", effort=None, no_effort=None,
    # daily and hourly records, status cache (cost_records)
    sub="sub", project="project", session="session", agent_runs="agent_runs", runs="runs", days="days",
    # views (cost_views)
    period="period", lines="lines", summary="summary", label="label", start="start", end="end", active_days="active_days", partial="partial",
    usd_day="usd_day", request="request", hit="hit", session_count="session_count", advisor="advisor", top_sessions="top_sessions", date="date",
    unpriced_token="unpriced_token", period_count="period_count", full_period_count="full_period_count", no_full_period="no_full_period",
    total_usd="total_usd", avg_active_day_usd="avg_active_day_usd", avg_period_usd="avg_period_usd", avg_period_note="avg_period_note",
    busiest="busiest", cheapest="cheapest", cheapest_note="cheapest_note", pool_count="pool_count", created="created", time_zone="time_zone",
    today="today", note="note", scope="scope", first_day="first_day", last_day="last_day", window_days="days", hour_count="hour_count",
    completed_usd="completed_usd")
MAIN = CP.KINDS[0]
PERIODS = ("day", "week", "month", "year")
DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
NOTES = ("today excluded", "today only", "full periods only", "no full period, partial periods included")   # cost_views.summarize
NOTE = "API list-price equivalent (USD), not a subscription bill. Advisor calls included. No prompt or title text."

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def _warning(text):
    cost_scan.warn(text, "cost")


TZ = cost_scan.time_zone(TZ_NAME, lambda name: _warning("WARNING: time zone not found (%s), using local time\n" % name))
local_day = cost_scan.day_of(TZ)
write_0600 = cost_scan.write_private
short_model = cost_views.short_model
short_project = cost_views.short_project


def today_str():
    return datetime.datetime.now(TZ).strftime("%Y-%m-%d")


# ------------------------------------------------------------------ per-file parsing + cache
def scan(cache_use=True):
    """Scan all transcripts (unchanged ones come from the cache) -> {relative path: F}; every response is counted once across ALL files."""
    d = CP.load_price()
    key_ = "%d|%s|ao%s" % (CACHE_VERSION, CP.price_summary(d), CP.VERSION)
    files, scan.processed = cost_scan.scan(CP.list_files(), CP.PROJ, MAIN, CP.parse, CP.Price(d), CACHE, key_, NAMES, local_day,
                                           lambda e: _warning("could not write the cache: %s\n" % e), cache_use)
    return files


# ------------------------------------------------------------------ daily records
def build_records(files):
    return cost_records.build_days(files, VERSION, NAMES)


def daily_read():
    return cost_records.read_days(DAILY, NAMES)


def merge(registered, scanning, today, again=False, keep=()):
    return cost_records.merge_days(registered, scanning, today, VERSION, again, keep)


def save(again=False, cache_=True):
    day_recs, hour_recs = scan_records(scan(cache_))
    scanning = day_recs
    registered = daily_read()
    today = today_str()
    keep = missing_days(registered) if again else set()
    last, changing, kept = merge(registered, scanning, today, again, keep)
    new_count = len([d for d in last if d not in registered])
    cost_records.save_days(DAILY, last, DAILY + ".backup")
    days = sorted(last)
    print("cost record: %d days (new %d, updated %d, kept %d) | %s … %s | total %.2f $ | %s"
          % (len(last), new_count, changing - new_count, kept, days[0] if days else "-", days[-1] if days else "-",
             sum(r.get("usd", 0) for r in last.values()), DAILY))
    hour = merge_hourly(read_hourly(), hour_recs, int(time.time() // 3600), again, keep)
    write_hourly(hour)
    os.chmod(HOURLY, 0o600)
    print("hourly record: %d hours | %s" % (len(hour), HOURLY))
    if again:
        old = sorted(d for d in last if d not in scanning or d in keep)
        print("recomputed days: %d. Each response counted once (copies in resumed sessions removed)." % (len(last) - len(old)))
        if old:
            print("WARNING: %d days could not be recomputed (transcripts deleted), their old (possibly inflated) values were kept: %s"
                  % (len(old), ", ".join(old) if len(old) <= 6 else "%s … %s" % (old[0], old[-1])))
    status_write_cache(last, hour)
    return 0


def missing_days(registered):
    """Stored days that cannot be recomputed completely (a transcript is gone); --again keeps their stored row."""
    return cost_records.missing_days(registered, CP.PROJ, NAMES)


def build_hours(files):
    return cost_records.build_hours(files, NAMES)


def read_hourly():
    return cost_records.read_hours(HOURLY)


def merge_hourly(registered, scanning, now_h, again=False, keep=()):
    return cost_records.merge_hours(registered, scanning, now_h, HOURLY_DAYS, TZ, again, keep)


def write_hourly(hour):
    cost_records.write_hours(HOURLY, hour, TZ, NAMES)


def status_write_cache(records, hour):
    cost_records.write_status(STATUS, records, hour, TZ, NAMES)


def scan_records(files=None):
    """Daily + hourly records built from the scan. Returns (day records, hour records)."""
    d = files if files is not None else scan()
    day_recs = build_records(d)
    hour_recs = build_hours(d)
    return day_recs, hour_recs


def refresh_status():
    """Incremental: unchanged transcripts come from the file cache, only changed ones are read; same merge as --save.
    The hourly file is updated too (not rewritten when the content is unchanged)."""
    files = scan()
    day_recs, hour_recs = scan_records(files)
    last, _, _ = merge(daily_read(), day_recs, today_str())
    hour = merge_hourly(read_hourly(), hour_recs, int(time.time() // 3600))
    write_hourly(hour)
    cost_records.refresh_days(DAILY, last)    # the daily record too: macOS has no timer, and the refresh runs while Claude Code is in use
    status_write_cache(last, hour)
    # background-only extras, each failing silently: quota calibration ("real $", cost_ratio.py) and the lira rate (cost_fx.py)
    try:
        import cost_ratio
        cost_ratio.refresh(files)
    except Exception as e:
        _warning("could not compute the ratio: %s\n" % e)
    try:
        import cost_fx
        cost_fx.refresh()
    except Exception as e:
        _warning("could not fetch the exchange rate: %s\n" % e)
    return 0


# ------------------------------------------------------------------ periods
def compute_summary(lines, period):
    return cost_views.summarize(lines, period == PERIODS[0], NOTES, NAMES)


def every_data(records, today):
    """All views of the day records."""
    return cost_views.all_views(records, today, TZ, TZ_NAME, NOTE, PERIODS, DAY_NAMES, NOTES, False, NAMES)


def fetch_records(cache_=True):
    """CLI/JSON: stored history + a fresh scan (writes nothing). Returns the day records; the hour records are left in fetch_records.hour."""
    day_recs, hour_recs = scan_records(scan(cache_))
    last, _, _ = merge(daily_read(), day_recs, today_str())
    fetch_records.hour = merge_hourly(read_hourly(), hour_recs, int(time.time() // 3600))
    return last


def compute_window(records, hour, now=None):
    """Three rolling windows (last 24h / 7d / 30d): hour buckets + daily completion at the boundary (window_parts, cost.py)."""
    now_h = int((time.time() if now is None else now) // 3600)
    return cost_views.rolling_windows(records, hour, now_h, WINDOWS, window_parts, NAMES)


def window_lines(PL):
    L = [title("ROLLING WINDOWS (back from now; hour buckets, the current partial hour included)")]
    for P in PL:
        s = "  %-9s %s · main %s · sub %s" % (P["label"], money(P["usd"]), money(P["main"]["usd"]), money(P["sub"]["usd"]))
        if P["advisor"]["usd"] > 0:
            s += " · advisor %s" % money(P["advisor"]["usd"])
        L.append(s)
        if P["usd"] > 0:  # an empty window shows no model line
            L.append("    models: " + model_section(P))
        if P["completed_usd"] > 0.005:
            L.append("    (%s belongs to the time before the hourly record; completed pro rata from the daily total)" % money(P["completed_usd"]))
    return L


# ------------------------------------------------------------------ CLI output
def tr(x, nd=2):
    """Turkish number format: thousands '.', decimals ','."""
    return format(x, ",.%df" % nd).translate({44: 46, 46: 44})


def money(x, nd=2):
    return "$" + tr(x, nd)


def percent(x, nd=1):
    return tr(x * 100, nd) + "%"


def model_section(line, most=4):
    total = line["usd"] or 1
    parts = []
    for m, v in list(line["model"].items()):
        if v["usd"] <= 0:
            continue
        parts.append((short_model(m), v["usd"]))
    first = parts[:most]
    other = sum(v for _, v in parts[most:])
    s = " · ".join("%s %s (%s)" % (a, money(v, 0 if v >= 100 else 2), "<1%" if 100 * v / total < 0.5 else "%d%%" % round(100 * v / total)) for a, v in first)
    if other > 0:
        s += " · other %s" % money(other)
    return s


def main_sub_section(line):
    s = "main session %s · sub-agents %s" % (money(line["main"]["usd"]), money(line["sub"]["usd"]))
    if line["advisor"]["usd"] > 0:
        s += " · advisor %s (%d calls, included in the models)" % (money(line["advisor"]["usd"]), line["advisor"]["n"])
    return s


def summary_line(line):
    ib = line["hit"]
    return "requests %s · sessions %d · agent runs %d%s" % (tr(line["request"], 0), line["session_count"], line["agent_runs"],
                                                         " · cache " + percent(ib) if ib is not None else "")


def table(lines, first_column, width=24):
    L = []
    L.append("  %-*s %9s %9s %9s %9s %7s %7s" % (width, first_column, "$", "main", "sub", "$/day", "requests", "cache"))
    for s in lines:
        ib = str(round(s["hit"] * 100)) + "%" if s["hit"] is not None else "-"
        L.append("  %-*s %9s %9s %9s %9s %7s %7s" % (
            width, s["label"] + ("*" if s["partial"] else ""), tr(s["usd"]), tr(s["main"]["usd"]), tr(s["sub"]["usd"]),
            tr(s["usd_day"]), tr(s["request"], 0), ib))
    return L


def summary_end(lines, period, name):
    o = compute_summary(lines, period)
    if not o.get("total_usd"):
        return []
    L = []
    s = "  total %s · avg %s/active day (%d days)" % (money(o["total_usd"]), money(o["avg_active_day_usd"]), o["active_days"])
    if o["pool_count"] > 1:
        s += " · avg %s/%s (%s)" % (money(o["avg_period_usd"]), name, o["avg_period_note"])
    L.append(s)
    if o["pool_count"] > 1:
        L.append("  busiest %s %s · cheapest %s %s (%s)" % (o["busiest"]["label"], money(o["busiest"]["usd"]),
                                                     o["cheapest"]["label"], money(o["cheapest"]["usd"]), o["cheapest_note"]))
    return L


def combined_model(lines):
    return cost_views.combine(lines, NAMES)


def title(t):
    return "\n" + t + "\n" + "─" * min(len(t), 60)


def top_session_lines(list_, indent="  "):
    L = []
    for i, o in enumerate(list_, 1):
        L.append("%s%2d. %s  %s  %s" % (indent, i, o["id"][:8], o["date"][8:10] + "." + o["date"][5:7] if o["date"] else "?", money(o["usd"])))
    return L


def unpriced_line(V):
    """Warning line when some tokens belong to a model that has no price (their cost is NOT in the totals)."""
    n = sum(x.get("unpriced_token", 0) for x in V["day"]["lines"])
    if not n:
        return []
    return ["", "WARNING: %s tokens belong to a model that is not in the price table; they are not in the cost (add it to cost-prices.json or override it with a local price file)." % tr(n, 0)]


def default_report(V):
    """Summary report. A section with no data is not printed at all (no empty headings)."""
    L = []
    k = V["scope"]
    if not k["first_day"]:
        return ["No data (no usable transcript found under %s)." % os.path.join(CLAUDE, "projects")]
    L.append("Claude Code cost · API list-price equivalent (USD), not a bill · advisor calls included")
    L.append("Data: %s … %s · %d active days · day boundary %s · * = partial period" % (k["first_day"], k["last_day"], k["active_days"], V["time_zone"]))
    day = V["day"]["lines"]
    today = V["today"]
    if any(P["usd"] > 0 for P in V["window"]):
        L += window_lines(V["window"])
    b = [s for s in day if s["key"] == today]
    if b:
        s = b[0]
        L.append(title("TODAY"))
        L.append("  %s  %s · %s" % (s["label"], money(s["usd"]), summary_line(s)))
        L.append("  models: " + model_section(s))
        L.append("  " + main_sub_section(s))
    bd = datetime.date.fromisoformat(today)
    s7 = [s for s in day if datetime.date.fromisoformat(s["key"]) > bd - datetime.timedelta(days=7)]
    if s7:
        L.append(title("LAST 7 DAYS"))
        L += table(s7, "day")
        t = sum(s["usd"] for s in s7)
        busiest = max(s7, key=lambda s: s["usd"])
        cheap = min((s for s in s7 if s["key"] != today), key=lambda s: s["usd"], default=None)
        L.append("  total %s · avg %s/active day (%d days)%s · busiest %s %s%s" % (
            money(t), money(t / len(s7)), len(s7), " (today included)" if b else "", busiest["label"], money(busiest["usd"]),
            " · cheapest %s %s" % (cheap["label"], money(cheap["usd"])) if cheap else ""))
        L.append("  models: " + model_section(combined_model(s7)))
        L.append("  " + main_sub_section(combined_model(s7)))
    h = V["week"]["lines"]
    last4 = [s for s in h if datetime.date.fromisoformat(s["end"]) >= bd - datetime.timedelta(days=bd.weekday() + 21)]
    if last4:
        L.append(title("LAST 4 WEEKS"))
        L += table(last4, "week")
        L += summary_end(last4, "week", "week")
        L.append("  models: " + model_section(combined_model(last4)))
    months = V["month"]["lines"][-6:]
    if months:
        L.append(title("MONTHS"))
        L += table(months, "month")
        L += summary_end(months, "month", "month")
        L.append("  models: " + model_section(combined_model(months)))
    years = V["year"]["lines"]
    if years:
        L.append(title("YEARS"))
        L += table(years, "year")
        L += summary_end(years, "year", "year")
        L.append("  models: " + model_section(combined_model(years)))
        L.append("  (the yearly view fills up as history builds up: Claude Code deletes old transcripts, the daily totals are kept in daily.jsonl)")
    if V["top_sessions"]:
        L.append(title("10 MOST EXPENSIVE SESSIONS (all data; id = first 8 characters, date = first day seen)"))
        L += top_session_lines(V["top_sessions"])
    return L + unpriced_line(V)


def single_view(V, period, last):
    name = {"day": "DAY", "week": "WEEK", "month": "MONTH", "year": "YEAR"}[period]
    unit = period
    rows = V[period]["lines"]
    if last:
        rows = rows[-last:]
    L = [title("%s VIEW (periods with data)" % name)]
    if not rows:
        return L + ["  No data."]
    L += table(rows, unit)
    L += summary_end(rows, period, unit)
    A = combined_model(rows)
    L.append("  models: " + model_section(A, 6))
    L.append("  " + main_sub_section(A))
    types = defaultdict(lambda: [0.0, 0, 0])
    for s in rows:
        for t, v in s["type"].items():
            types[t][0] += v["usd"]
            types[t][1] += v["n"]
            types[t][2] += v.get("runs", 0)
    if types:
        L.append("  agent type: " + " · ".join("%s %s%s" % (t, money(v[0]), " (%d runs)" % v[2] if v[2] else "")
                                             for t, v in sorted(types.items(), key=lambda kv: -kv[1][0])[:8]))
    top = defaultdict(float)
    for s in rows:
        for o in s["top_sessions"]:
            top[(o["id"], o["date"])] += o["usd"]
    most = [{"id": i, "date": t, "usd": v} for (i, t), v in sorted(top.items(), key=lambda kv: -kv[1])[:10]]
    if most:
        L.append(title("10 MOST EXPENSIVE SESSIONS (periods shown; id = first 8 characters)"))
        L += top_session_lines(most)
    return L + unpriced_line(V)


# ------------------------------------------------------------------ dashboard / flat tables
def short_label(period, key_):
    if period == "day":
        return key_[8:10] + "." + key_[5:7]
    if period == "week":
        return "W" + key_.split("-W")[1]
    if period == "month":
        return ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][int(key_[5:7]) - 1] + " " + key_[2:4]
    return key_


def panel_tables(V):
    """V (every_data) -> {periods, breakdowns, summary}: flat row lists (no text; only numbers, dates, model/type/project names, session ids)."""
    periods, breakdown, summary = [], [], []
    session_all = set()
    for period in ("day", "week", "month", "year"):
        rows = V[period]["lines"]
        summ = V[period]["summary"]
        tok = defaultdict(int)
        adv = main_ = sub = request = runs = 0.0
        for s in rows:
            row_id = "%s|%s" % (period, s["key"])
            periods.append({
                "line": row_id, "view": period, "key": s["key"], "label": s["label"],
                "short": short_label(period, s["key"]), "start": s["start"], "end": s["end"], "active_days": s["active_days"],
                "partial": 1 if s["partial"] else 0, "usd": s["usd"], "usd_day": s["usd_day"],
                "main_usd": s["main"]["usd"], "sub_usd": s["sub"]["usd"], "advisor_usd": s["advisor"]["usd"],
                "advisor_n": s["advisor"]["n"], "request": s["request"], "session": s["session_count"],
                "agent_runs": s["agent_runs"], "hit": s["hit"]})
            for a, v in s["tok"].items():
                tok[a] += v
            adv += s["advisor"]["usd"]
            main_ += s["main"]["usd"]
            sub += s["sub"]["usd"]
            request += s["request"]
            runs += s["agent_runs"]
            top = s["usd"] or 1.0
            for m, v in s["model"].items():
                if v["usd"] > 0:
                    breakdown.append({"line": "%s|model|%s" % (row_id, m), "view": period, "key": s["key"], "dimension": "model",
                                    "name": short_model(m), "usd": v["usd"], "share": round(v["usd"] / top, 4), "request": v["n"]})
            for t, v in s["type"].items():
                if v["usd"] > 0:
                    breakdown.append({"line": "%s|type|%s" % (row_id, t), "view": period, "key": s["key"], "dimension": "type",
                                    "name": t, "usd": v["usd"], "share": round(v["usd"] / top, 4), "request": v["n"], "runs": v.get("runs", 0)})
            for pr, v in s["project"].items():
                if v["usd"] > 0:
                    breakdown.append({"line": "%s|project|%s" % (row_id, pr), "view": period, "key": s["key"], "dimension": "project",
                                    "name": pr, "usd": v["usd"], "share": round(v["usd"] / top, 4), "request": v["n"]})
            for i, o in enumerate(s["top_sessions"], 1):
                session_all.add(o["id"])
                breakdown.append({"line": "%s|session|%s" % (row_id, o["id"]), "view": period, "key": s["key"], "dimension": "session",
                                "name": o["id"][:8], "usd": o["usd"], "share": round(o["usd"] / top, 4), "date": o["date"], "order": i})
        t = tok["in"] + tok["cr"] + tok["cw5"] + tok["cw1h"]
        summary.append({
            "line": period, "view": period, "total_usd": summ.get("total_usd", 0), "active_days": summ.get("active_days", 0),
            "avg_active_day_usd": summ.get("avg_active_day_usd", 0), "avg_period_usd": summ.get("avg_period_usd", 0),
            "avg_period_note": summ.get("avg_period_note", ""),
            "busiest_label": (summ.get("busiest") or {}).get("label", ""), "busiest_usd": (summ.get("busiest") or {}).get("usd", 0),
            "cheapest_label": (summ.get("cheapest") or {}).get("label", ""), "cheapest_usd": (summ.get("cheapest") or {}).get("usd", 0),
            "period_count": summ.get("period_count", 0), "full_period_count": summ.get("full_period_count", 0), "pool_count": summ.get("pool_count", 0),
            "hit": round(tok["cr"] / t, 4) if t else None, "advisor_usd": round(adv, 4), "main_usd": round(main_, 4),
            "sub_usd": round(sub, 4), "request": int(request), "agent_runs": int(runs),
            "created": V["created"], "today": V["today"], "first_day": V["scope"]["first_day"], "last_day": V["scope"]["last_day"],
            "data_days": V["scope"]["active_days"]})
    return {"periods": periods, "breakdowns": breakdown, "summary": summary}


PANEL_TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cost-panel.html")


def panel_html(tables):
    """The static dashboard: the template with the flat tables embedded as JSON (no network needed to view it)."""
    with open(PANEL_TEMPLATE, encoding="utf-8") as f:
        template = f.read()
    data = json.dumps(tables, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    return template.replace("__COST_DATA__", data)


def write_panel(dir_):
    V = every_data(fetch_records(), today_str())
    tables = panel_tables(V)
    os.makedirs(dir_, mode=0o700, exist_ok=True)
    os.chmod(dir_, 0o700)
    for name, lines in tables.items():
        write_0600(os.path.join(dir_, name + ".json"), json.dumps(lines, ensure_ascii=False, separators=(",", ":")))
        print("%s: %d rows -> %s" % (name, len(lines), os.path.join(dir_, name + ".json")))
    try:
        path = os.path.join(dir_, "index.html")
        write_0600(path, panel_html(tables))
        print("panel: %s (open it as a file in a browser; no network needed)" % path)
    except OSError as e:
        _warning("could not read the panel template (%s); only the JSON tables were written\n" % e)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="cost", description="Claude Code spending statistics (API list-price equivalent, not a bill; everything stays local)")
    ap.add_argument("--day", action="store_true", help="daily view")
    ap.add_argument("--week", action="store_true", help="weekly view (ISO)")
    ap.add_argument("--month", action="store_true", help="monthly view")
    ap.add_argument("--year", action="store_true", help="yearly view")
    ap.add_argument("--window", action="store_true", help="rolling windows: last 24 hours / 7 days / 30 days (with the per-model breakdown)")
    ap.add_argument("--last", type=int, default=0, help="last N periods in the view")
    ap.add_argument("--json", action="store_true", help="print all views as JSON")
    ap.add_argument("--save", action="store_true", help="write the daily totals to daily.jsonl")
    ap.add_argument("--again", action="store_true", help="--save: overwrite the stored rows with the scan (after a price table change)")
    ap.add_argument("--panel", nargs="?", const=os.path.join(DIR, "panel"), metavar="DIR", help="write flat JSON tables and a static dashboard index.html (default: <claude dir>/cost/panel)")
    ap.add_argument("--share", action="store_true", help="save the daily totals, then write today's usage row to the shared repository (optional; on an error it only writes to the log)")
    ap.add_argument("--automatic", action="store_true", help="with --share: the periodic run from the status line (updates the row when the weekly %% changed; else writes nothing)")
    ap.add_argument("--ranking", action="store_true", help="with --share: also regenerate the shared ranking (RANKING.md)")
    ap.add_argument("--dry", action="store_true", help="with --share: only print the row, write nothing to GitHub")
    ap.add_argument("--status", action="store_true", help="status-line string (from the cache)")
    ap.add_argument("--refresh-status", action="store_true", help="refresh the status cache")
    ap.add_argument("--no-cache", action="store_true", help="do not use the file cache (full scan)")
    a = ap.parse_args(argv)
    try:
        return run_cmd(a)
    except CP.PriceError as e:
        _warning("ERROR: %s\n" % e)
        return 2


def run_cmd(a):
    _tz()
    if a.status:
        return write_status()
    if a.refresh_status:
        return refresh_status()
    if a.panel:
        return write_panel(a.panel)
    if a.share and a.automatic:
        import cost_share
        cost_share.share(automatic=True, prepare=lambda: save(a.again, not a.no_cache))
        return 0
    if a.share or a.ranking:
        rc = save(a.again, not a.no_cache)   # the totals are recorded first (same as --save); only the sharing is silent on errors
        import cost_share
        cost_share.share(ranking=a.ranking, dry=a.dry)
        return rc
    if a.save:
        return save(a.again, not a.no_cache)
    records = fetch_records(not a.no_cache)
    V = every_data(records, today_str())
    V["window"] = compute_window(records, fetch_records.hour)
    if a.json:
        json.dump(V, sys.stdout, ensure_ascii=False, separators=(",", ":"))
        sys.stdout.write("\n")
        return 0
    selected = [t for t in ("day", "week", "month", "year") if getattr(a, t)]
    if a.window:
        L = window_lines(V["window"])
    elif selected:
        L = []
        for t in selected:
            L += single_view(V, t, a.last)
    else:
        L = default_report(V)
    print("\n".join(L))
    return 0


