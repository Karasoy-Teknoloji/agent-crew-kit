# -*- coding: utf-8 -*-
"""cost_efficiency: the weekly cost-per-finished-work side of the usage leaderboard (RANKING.md).

Plain Python, spends no model tokens. It adds NO new job: cost_share (the existing 2-hourly `cost --save --share` run) calls it.

Published per person (aggregates only), next to the daily row in the same shared clone and the same commit:
  reports/usage/<person>.week.json = {version, person, week (ISO), start, end, fx_rate, done, total, projects}
    total / projects[<repo>] = {tok: {in, out, cr, cw5, cw1h}, usd, tl_api, tl_subscription, quota_percent}
  No job names, no conversation text, no file or session paths (job names may carry customer names): only the repo name of the project.
  tl_api = API-list-price equivalent in TL; tl_subscription = the share of the weekly subscription fee the usage used (weekly quota % x weekly
  plan price), None when the quota calibration (ratio.json) is missing; quota_percent = the weekly quota percent the usage consumed.

Cost numbers come from tools/cost_report.py (one code path: transcript scan, price table, USD->TL rate, quota calibration, project
attribution), imported from the clone; the sums, the count and the order are tools/kit_core/cost_efficiency.py. A copy of this plugin without the clone's tools/ publishes nothing (logged), the daily row is unaffected.

Finished work ("done") = issues with the person as assignee whose board Status was SET to Done during the ISO week (Mon-Sun, local time).
Source: tools/gh_board.list_items (GraphQL Projects, 100 items per request, board ids from ~/.claude/gh-board-ids.json), the Status value's
own `updatedAt` (the moment the Status was last set, so moving a Done card around other fields does not count). Boards: every product board
with a Done option and the org's shared test-queue project; the boards in the config key COST_SEPARATE_BOARDS (project numbers, e.g. a management mirror or a personal scratch board) are skipped; one
issue on several boards counts once. Cached 6 h per (login, week); skipped when the GraphQL budget is below gh_board.MIN_GQL.
"""
import datetime
import importlib
import json
import os
import sys
import types

_PLUGIN_BIN = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [_PLUGIN_BIN, os.path.join(_PLUGIN_BIN, "..", "..", "..", "tools")]   # kit_core: next to this file in a copy install, else in tools/
from kit_core import cost_efficiency  # noqa: E402

SEPARATE_BOARDS = tuple(x for x in os.environ.get("COST_SEPARATE_BOARDS", "").replace(",", " ").split() if x)   # config key: boards never counted
FILE_SUFFIX = ".week.json"
VERSION = 1
# The field names of the cost report (tools/cost_report.py) and of the published weekly files, which the other machines read
NAMES = types.SimpleNamespace(
    version="version", person="person", week="week", start="start", end="end", fx_rate="fx_rate", done="done", total="total", projects="projects",
    tl_subscription="tl_subscription", quota_percent="quota_percent",
    project="project", jobs="jobs", session="session", sessions="sessions", usd_total="usd_total", quota_share_tl="quota_share_tl", week_percent="week_percent",
    unknown_project="unknown", main_session="main-session")   # main_session: main (coordinator) sessions that started no sub-agent job
week_cap = cost_efficiency.week_limits
compute_done = cost_efficiency.count_done
summary_write_text = cost_efficiency.summary_text
work_per = cost_efficiency.per_item


def tools_dir():
    """tools/ of the clone this plugin lives in (plugins/quota-pace/bin -> repo root); None in a copy without it."""
    d = os.path.normpath(os.path.join(_PLUGIN_BIN, "..", "..", "..", "tools"))
    return d if os.path.isfile(os.path.join(d, "cost_report.py")) and os.path.isfile(os.path.join(d, "gh_board.py")) else None


def _tools_module(name):
    d = tools_dir()
    if not d:
        raise RuntimeError("no tools/ (a copy outside the clone)")
    if d not in sys.path:
        sys.path.insert(0, d)
    return importlib.import_module(name)


# ------------------------------------------------------------------ the weekly summary
def build_summary(R, person, today, done=None):
    """The publishable weekly summary from a cost_report.conversion(...) result (built with distribute_main=True, so a job's cost includes
    its share of the main session that started it)."""
    return cost_efficiency.build_summary(R, person, today, VERSION, NAMES, done)


def week_summary(person, today):
    """This week's summary of the local transcripts, or None (logged by the caller) when the cost report cannot run."""
    from types import SimpleNamespace
    try:
        MR = _tools_module("cost_report")
        a = SimpleNamespace(week="", day=None, project=None, distribute_main=True, json=True, most=0)
        start, end, label, jobs, sessions = MR.install_data(a)
        return build_summary(MR.conversion(jobs, sessions, a), person, today)
    except (Exception, SystemExit) as e:
        _log("no weekly summary: %s: %s" % (type(e).__name__, e))
        return None


def _log(m):
    try:
        import cost_share
        cost_share.write_log(m)
    except Exception:
        pass


# ------------------------------------------------------------------ finished work (board Status set to Done this week)
def _cache_path():
    import cost
    return os.path.join(cost.DIR, "done-cache.json")


def _count_on_boards(login, today):
    """The count from the boards; None (logged) when there is no gh, no budget or an API error."""
    try:
        GB = _tools_module("gh_board")
        ids = GB.load_ids()
        g, _ = GB.rates()
        if g["remaining"] < GB.MIN_GQL:
            raise RuntimeError("GraphQL budget low (%s)" % g["remaining"])
        items = []
        for k, b in sorted(ids["boards"].items(), key=lambda kv: int(kv[0])):
            if k in SEPARATE_BOARDS or not any(GB.norm_name(o) == "done" for o in b["fields"].get("Status", {}).get("options", {})):
                continue
            items += GB.list_items(ids, k, "Done")
        import cost_core as CK
        return compute_done(items, login, today, CK.TZ)
    except (Exception, SystemExit) as ex:
        _log("no finished count: %s: %s" % (type(ex).__name__, str(ex)[:120]))
        return None


def done_count(login, today, now=None):
    """Finished-work count of `login` for the week of `today`, None = unknown. Cached for cost_efficiency.CACHE_HOURS."""
    return cost_efficiency.cached_count(_cache_path(), login, today, lambda: _count_on_boards(login, today), now)


# ------------------------------------------------------------------ the published file, change key, leaderboard text
def file_path(clone_report_dir, file_stem):
    return os.path.join(clone_report_dir, file_stem + FILE_SUFFIX)


def read_summary(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) and d.get("version") == VERSION and isinstance(d.get("total"), dict) else None


def efficiency_key(summaries, today):
    return cost_efficiency.change_key(summaries, today, NAMES)


def tl_text(x):
    return "₺" + "{:,.0f}".format(x) if x is not None else "—"


def efficiency_rank(summaries, today):
    return cost_efficiency.rank(summaries, today, NAMES)


def project_distribution(o):
    return cost_efficiency.project_split(o, NAMES, "%s %d%%")


def table_lines(order_names, summaries, today, medal):
    """Markdown lines (no trailing blank) of the finished-work section; order_names = people in the existing ranking order."""
    wid = week_cap(today)[0]
    L = ["### Finished work and its cost (%s)" % wid, "",
         "| # | Person | Weekly % | Finished (✅ Done) | ₺ API equivalent | ₺ subscription share | ₺ / finished item (API) | ₺ / finished item (subscription) | Project split |",
         "|---|---|---:|---:|---:|---:|---:|---:|---|"]
    for i, name in enumerate(order_names, 1):
        o = summaries.get(name)
        if not o or o.get("week") != wid:
            L.append("| %s | %s | — | — | — | — | — | — | — |" % (medal.get(i, str(i)), name))
            continue
        t, b = o["total"], o.get("done")
        L.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
            medal.get(i, str(i)), name, "%d%%" % round(t["quota_percent"]) if t.get("quota_percent") is not None else "—",
            b if b is not None else "—", tl_text(t.get("tl_api")), tl_text(t.get("tl_subscription")),
            tl_text(work_per(t.get("tl_api"), b)), tl_text(work_per(t.get("tl_subscription"), b)), project_distribution(o)))
    vs = efficiency_rank(summaries, today)
    L += ["", "**Efficiency (lowest ₺ / finished item, API equivalent; at least 1 item):** " + (
        " · ".join("%s %s %s/item" % (medal.get(i, "%d." % i), name, tl_text(v)) for i, (name, v) in enumerate(vs, 1))
        if vs else "_no finished work this week_"), "",
         "Finished = issues assigned to the person whose board Status was set to ✅ Done during the week (Mon-Sun) (product boards + the shared test queue; an issue counts once). "
         "₺ API equivalent = API list price × the TCMB exchange rate; ₺ subscription share = weekly quota % × the weekly plan fee. The ranking rule is unchanged (7-day $); "
         "efficiency is a separate line, lower is better. The project split is the dollar share; job names and conversation content are never shared."]
    return L
