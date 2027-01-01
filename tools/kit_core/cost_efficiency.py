"""What a finished item costs: one person's weekly summary out of a cost report, the count of the items finished in that week, and the order of the
people by cost per item. Sums and numbers only: a side turns them into its texts and tables.

  report    {"fx_rate"/..: TL per USD, <projects>: [{<project>: name, <jobs>: [usage]}], <sessions>: [usage]}
  usage     {<session>: id, the TOKENS, <usd_total>, "tl", <quota_share_tl>, <week_percent>}; a figure nobody knows is None
  summary   {<version>, <person>, <week>: ISO week, <start>, <end>, <fx_rate>, <done>, <total>: bucket, <projects>: {name: bucket}}
  bucket    {"tok": {token: n}, "usd", "tl_api": TL at API list prices, <tl_subscription>: TL of the plan, <quota_percent>}; None when unknown

Only the name of a project survives in a summary: names of jobs, session ids and folders are never copied.

Values a side passes: the version of its summaries, its words for a job without a project and for the main sessions that started no job, and its
names `n`: the attributes above, unknown_project and main_session. Where a finished item comes from is the side's.
"""
import datetime
import json
import os
import time

TOKENS = ("in", "out", "cr", "cw5", "cw1h")
CACHE_HOURS = 6       # a count of finished items is asked again after this
USD_STEP = 100        # a person's weekly dollars count as changed per this step


def week_limits(day):
    """(ISO week id, Monday, Sunday) of a date (YYYY-MM-DD or date)."""
    d = datetime.date.fromisoformat(day) if isinstance(day, str) else day
    y, w, _ = d.isocalendar()
    start = d - datetime.timedelta(days=d.weekday())
    return "%d-W%02d" % (y, w), start, start + datetime.timedelta(days=6)


# ---- the weekly summary

class _Bucket:
    """Sums of usage records; a figure stays None until one record knows it."""

    def __init__(self, n):
        self.fields = (("tl_api", "tl"), (n.tl_subscription, n.quota_share_tl), (n.quota_percent, n.week_percent))
        self.usd_field = n.usd_total
        self.tok, self.usd = {k: 0 for k in TOKENS}, 0.0
        self.sums, self.known = {k: 0.0 for k, _ in self.fields}, set()

    def add(self, usage):
        for k in TOKENS:
            self.tok[k] += int(usage.get(k, 0))
        self.usd += usage.get(self.usd_field, 0.0)
        for key, field in self.fields:
            if usage.get(field) is not None:
                self.sums[key] += usage[field]
                self.known.add(key)

    def result(self):
        return {"tok": self.tok, "usd": round(self.usd, 2), **{k: round(v, 2) if k in self.known else None for k, v in self.sums.items()}}


def build_summary(report, person, day, version, n, done=None):
    """The summary of the week of `day`. The report must have the dollars of a main session split over the jobs it started; its tokens are split here,
    in equal shares. Sessions that started no job go to `main_session`."""
    week, start, end = week_limits(day)
    projects, total, jobs_of = {}, _Bucket(n), {}
    for g in report.get(n.projects, []):
        for job in g[n.jobs]:
            jobs_of[job.get(n.session)] = jobs_of.get(job.get(n.session), 0) + 1
    sessions = {s.get(n.session): s for s in report.get(n.sessions, [])}
    for g in report.get(n.projects, []):
        h = projects.setdefault(g[n.project] or n.unknown_project, _Bucket(n))
        for job in g[n.jobs]:
            h.add(job)
            total.add(job)
            s = sessions.get(job.get(n.session))
            if s:
                share = 1.0 / jobs_of[job[n.session]]
                for k in TOKENS:
                    part = int(round(s.get(k, 0) * share))
                    h.tok[k] += part
                    total.tok[k] += part
    for sid, s in sessions.items():
        if not jobs_of.get(sid):
            for h in (projects.setdefault(n.main_session, _Bucket(n)), total):
                h.add(s)
    return {n.version: version, n.person: person, n.week: week, n.start: start.isoformat(), n.end: end.isoformat(),
            n.fx_rate: round(report[n.fx_rate], 4) if report.get(n.fx_rate) else None, n.done: done,
            n.total: total.result(), n.projects: {p: h.result() for p, h in sorted(projects.items(), key=lambda kv: -kv[1].usd)}}


def summary_text(summary):
    """The text of a summary file."""
    return json.dumps(summary, ensure_ascii=False, indent=1, sort_keys=True) + "\n"


# ---- finished items

def count_done(items, login, day, tz=None):
    """Number of distinct items ({"assignees", "status_at": UTC time, "url" or "repo" and "number"}) of `login` that were finished in the week of `day`;
    the week is judged in `tz` (local time by default)."""
    _, start, end = week_limits(day)
    seen = set()
    for o in items:
        if login.lower() not in [x.lower() for x in o.get("assignees", [])] or not o.get("status_at"):
            continue
        try:
            t = datetime.datetime.fromisoformat(o["status_at"].replace("Z", "+00:00")).astimezone(tz).date()
        except ValueError:
            continue
        if start <= t <= end:
            seen.add(o.get("url") or "%s#%s" % (o.get("repo"), o.get("number")))
    return len(seen)


def cached_count(path, login, day, count, now=None):
    """The number `count`() gives, kept in the file `path` for CACHE_HOURS per login and week; None (= unknown) is not kept."""
    now = time.time() if now is None else now
    week = week_limits(day)[0]
    key = "%s|%s" % (login.lower(), week)
    try:
        with open(path, encoding="utf-8") as f:
            kept = json.load(f)
        if not isinstance(kept, dict):
            kept = {}
    except (OSError, ValueError):
        kept = {}
    e = kept.get(key)
    if isinstance(e, dict) and isinstance(e.get("n"), int) and 0 <= now - float(e.get("t", 0)) < CACHE_HOURS * 3600:
        return e["n"]
    number = count()
    if number is None:
        return None
    kept = {k: v for k, v in kept.items() if k.endswith("|" + week)}
    kept[key] = {"n": number, "t": now}
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(kept, f)
    except OSError:
        pass
    return number


# ---- several people: {name: summary or None}

def change_key(summaries, day, n, *more):
    """What of the summaries of this week is worth a new publication: [(name, finished items, dollars in USD_STEP steps, more(summary)...)], sorted.
    Times and a small drift of the dollars never change it."""
    week = week_limits(day)[0]
    return sorted((name, o.get(n.done), int((o[n.total].get("usd") or 0) // USD_STEP), *(f(o) for f in more))
                  for name, o in summaries.items() if o and o.get(n.week) == week)


def per_item(amount, done):
    """The amount per finished item; None when nothing was finished or the amount is unknown."""
    return amount / done if amount is not None and done else None


def rank(summaries, day, n):
    """[(name, TL per finished item at API list prices)], lowest first, of this week's summaries with a finished item and a known amount."""
    week = week_limits(day)[0]
    s = [(name, per_item(o[n.total].get("tl_api"), o.get(n.done))) for name, o in summaries.items() if o and o.get(n.week) == week and o.get(n.done)]
    return sorted(((name, v) for name, v in s if v is not None), key=lambda x: (x[1], x[0]))


def project_split(summary, n, percent, most=3):
    """The share of the biggest projects in the dollars, `percent` is how a side writes one ("%s %d%%"): "a 60% · b 30% · +2"; "—" without dollars."""
    p = [(name, v.get("usd") or 0.0) for name, v in (summary.get(n.projects) or {}).items()]
    total = sum(u for _, u in p)
    if total <= 0:
        return "—"
    p.sort(key=lambda x: -x[1])
    s = " · ".join(percent % (name, round(100 * u / total)) for name, u in p[:most])
    return s + (" · +%d" % (len(p) - most) if len(p) > most else "")
