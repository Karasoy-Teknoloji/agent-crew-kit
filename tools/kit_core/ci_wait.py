#!/usr/bin/env python3
"""The standard CI run waiter: no improvised shell loops, no `gh run watch`.

  python ci_wait.py OWNER/REPO RUN_ID [RUN_ID ...]      # start as a background command; it exits when every run has finished

Checks each unfinished run with ONE REST call (`gh api repos/O/R/actions/runs/ID`) every 5 minutes (env CI_WAIT_INTERVAL, seconds).
When `gh` is a pacing shim with an ETag cache, an unchanged run costs no quota. A run younger than the smaller of --stuck-after and
--no-runner-after costs that one call per poll; an older unfinished run also costs its job list (the STUCK / NO-RUNNER checks below),
and a job-less queued run once more its workflow's runs, plus the job lists of at most 3 older runs of that workflow when none of them
is plainly alive. When a run completes it prints one result line and drops it from the list:

  OK|FAIL <repo> run <id> <workflow> (<branch>): <conclusion>; failed jobs: <names or -> <url>

(one extra call for the job list, only when the conclusion is not success). A run that was cancelled before it had any job prints DROPPED
in place of FAIL: it says nothing about its commit (a newer head's run replaces the waiting one), so wait for the newer run of the same
workflow and branch. Other lines:

  NOTFOUND <repo> run <id>: ...      GitHub answered 404 (mistyped run id or repo, or no access): the run is dropped at once, not polled
  RERUN <repo> run <id>: attempt N   a run that was being waited on started a new attempt (re-run); the wait continues for that attempt
  WAIT <repo> run <id>: still running after N min, stopped waiting      the limit passed and the last read of the run worked
  ERROR <repo> run <id>: <first stderr line of gh>                       3 reads of the run failed in a row (expired token, 401/403, gh
                                                                         missing, no network); printed once per streak, polling continues
  UNREADABLE <repo> run <id>: last read failed (<reason>) after N min, stopped waiting
                                                                         the limit passed and the last read of the run failed: the run's
                                                                         state is unknown, NOT "still running"

Runs that never start. A healthy run gets its first job within seconds. Two read-only checks, using the run's own timestamps and one
extra call (`.../runs/ID/jobs`) only for a run that is already older than the threshold:

  STUCK <repo> run <id> <workflow> (<branch>): N min queued|pending with no job; this run cannot be cancelled; a new dispatch or push
        cancels any run pending in the same concurrency group, check the workflow's group first
      status queued/pending, no job, updated_at equal to created_at (GitHub never touched it) for more than --stuck-after seconds (env
      CI_WAIT_STUCK, default 180). The run is dropped (it will not start by itself; POST .../cancel answers 409). NOT stuck: a run that
      waits in a concurrency group behind another run is job-less and pending too; it is told apart by the same workflow having another,
      older, live run on any branch, because a workflow-level group (`concurrency: group: x`) spans branches (one call to
      .../workflows/WF/runs). The WAIT line at the limit then ends with "; waiting behind run <id> (<branch>)". Live: in_progress,
      waiting, or queued/pending with a job, touched by GitHub or younger than --stuck-after; a dead or stuck run holds nothing. When no
      older run is plainly alive, the job lists of at most HOLDER_READS (3) older untouched runs, newest first, are read. Limit: the API
      does not show the group, so in a workflow whose group is per branch, or that has none, a really stuck run stays silent while any
      older run of the workflow on another branch is alive (in busy workflows it may be reported only as WAIT at the limit).
  NO-RUNNER <repo> run <id> <workflow> (<branch>): job "<name>" [labels] queued N min without a runner
      a job queued with no runner_name for more than --no-runner-after seconds (env CI_WAIT_NORUNNER, default 600); printed once per
      job, the wait continues (--exit-on-no-runner: the run is dropped and the exit code is 5). A side can judge the line further with an
      `annotate` hook (see inspect()): a finding turned into kind WAIT prints as "WAIT ... queued N min; <note>" and never ends the wait.
  Both lines end with `; started by <login>[, <login>]` (the run's actor and triggering_actor) when the answer names them.

Sweep (read-only; never cancels or dispatches):

  python ci_wait.py --sweep OWNER/REPO [OWNER/REPO ...] [--stuck-after S] [--no-runner-after S]

lists the queued / pending / in-progress runs of each repo that are STUCK, and the jobs that are NO-RUNNER, one line each in the formats
above. A STUCK run older than CI_WAIT_DEAD_DAYS days (default 3) whose commit is no branch tip any more is dead and not listed; exit 0
nothing listed, 1 something listed, 2 bad arguments, 3 a repo could not be read (ERROR line; wins over 1).

Exit codes: 0 every run finished and succeeded; 1 a run failed or was cancelled, or did not finish within CI_WAIT_MAX seconds (default
6 h); 4 a run was STUCK; 5 a job was NO-RUNNER and --exit-on-no-runner was given (same rank as 4); 2 bad arguments, or a run was NOTFOUND
(it wins over 3 and 1, so a typo is never mistaken for a red build); 3 a run was UNREADABLE at the limit (wins over 1: a run whose state
is unknown is not reported as a plain failure). One or two failed reads (network blip, rate limit) are retried at the next round without
a line.

A core module (tools/kit_core): each side has a thin layer over it that passes its own names and settings. What a layer can pass:
  run       how `gh` is started (default kit_core.hidden.run)
  state     the object that carries `last_error` (default this module); a layer passes its own module, so `layer.last_error` works
  annotate  see inspect(); wait() and sweep() take `new_annotate`, called once per poll round / sweep, so a hook can share its reads inside it
"""
import json
import os
import sys
import time
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.realpath(__file__))))  # python -I drops the script dir
from kit_core import hidden  # noqa: E402  (one hidden-launch helper)

INTERVAL = int(os.environ.get("CI_WAIT_INTERVAL") or 300)
MAX_WAIT = int(os.environ.get("CI_WAIT_MAX") or 6 * 3600)
STUCK_AFTER = int(os.environ.get("CI_WAIT_STUCK") or 180)         # seconds a queued/pending run may have no job
NORUNNER_AFTER = int(os.environ.get("CI_WAIT_NORUNNER") or 600)   # seconds a job may be queued without a runner
DEAD_DAYS = int(os.environ.get("CI_WAIT_DEAD_DAYS") or 3)        # days after which a STUCK run whose commit is no branch tip is dropped (dead_stuck)
EXIT_STUCK, EXIT_NORUNNER = 4, 5
UNTOUCHED = 5   # seconds: updated_at this close to created_at means GitHub never touched the run
HOLDER_READS = 3   # job lists of older job-less-looking runs read per poll to find a live concurrency-group holder (waits_on_group)


NOT_FOUND = "not found"   # api() answer for HTTP 404 (any other failure is None)
FAIL_STREAK = 3           # failed reads of one run in a row before ERROR is printed
last_error = ""           # why the latest api() call returned None (first line of gh's stderr); read by wait() right after the call
_SELF = sys.modules[__name__]   # the default `state`


def first_line(text, default):
    """First non-blank line of `text`, cut to 200 characters; `default` when there is none."""
    return next((ln.strip()[:200] for ln in (text or "").splitlines() if ln.strip()), default)


def api(path, run=None, state=None):
    """Parsed JSON of `gh api <path>`; NOT_FOUND for an HTTP 404 (the run does not exist for this id / repo / login); None on any other
    failure (the next round tries again; `state.last_error` says why)."""
    state = state or _SELF
    state.last_error = ""
    try:
        r = (run or hidden.run)(["gh", "api", path], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        if r.returncode != 0 and ("HTTP 404" in (r.stderr or "") or "HTTP 404" in (r.stdout or "")):
            return NOT_FOUND
        if r.returncode != 0:
            state.last_error = first_line(r.stderr, f"gh exit {r.returncode}")
            return None
        if not r.stdout.strip():
            state.last_error = "empty answer"
            return None
        return json.loads(r.stdout)
    except Exception as exc:   # gh missing (OSError), timeout, bad JSON
        state.last_error = f"gh could not be read: {type(exc).__name__}"
        return None


def ts(value):
    """Epoch seconds of a GitHub ISO time, None when missing or unreadable."""
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def run_tag(repo, run):
    return f"{repo} run {run.get('id')} {run.get('name') or '?'} ({run.get('head_branch') or '?'})"


def workflow_runs(repo, run, fetch):
    """The newest 100 runs of the run's workflow on every branch (one call, `.../workflows/WF/runs`), [] when the run names no workflow,
    None when unreadable. Read by waits_on_group: a workflow-level concurrency group (`concurrency: group: x`) spans branches, so the
    read may not filter by branch (a feature-branch run can wait behind a dev run)."""
    if not run.get("workflow_id") or not isinstance(run.get("id"), int):
        return []
    data = fetch(f"repos/{repo}/actions/workflows/{run['workflow_id']}/runs?per_page=100")
    return [r for r in data.get("workflow_runs") or [] if isinstance(r, dict) and isinstance(r.get("id"), int)] if isinstance(data, dict) else None


def never_started(run, total_jobs, now, stuck_after):
    """THE rule "GitHub never started this run": queued / pending, no job, updated_at within UNTOUCHED of created_at, older than
    `stuck_after`. stuck_findings reports such a run STUCK unless it waits on a live holder; waits_on_group never counts it as a holder."""
    created, updated = ts(run.get("created_at")), ts(run.get("updated_at"))
    return (total_jobs == 0 and run.get("status") in ("queued", "pending") and created is not None
            and (updated is None or updated - created <= UNTOUCHED) and now - created >= stuck_after)


def waits_on_group(repo, run, fetch, now, stuck_after):
    """The live holder (a run dict: the first alive one, newest first; truthy) when another, older run of the same workflow, on any branch, is alive and so can hold the concurrency group the run waits in
    (normal); False when none is; None when a needed read failed. The API does not show the group, so the same workflow stands for it: a
    group of one workflow can span branches. Alive: in_progress or waiting (environment approval), or queued / pending and not
    never_started (it has a job, was touched by GitHub or is younger than `stuck_after`). A dead or stuck run is no holder, so it cannot
    hide a stuck run; a run that waits behind a live run needs no chain walk, because that live run is older than this one as well.
    Calls: workflow_runs (1); if no older run is alive by its list entry, the job lists of at most HOLDER_READS older untouched job-less
    looking runs, newest first (none past the cap: not waiting, so the run is reported STUCK)."""
    runs = workflow_runs(repo, run, fetch)
    if runs is None:
        return None
    older = sorted((r for r in runs if r["id"] < run["id"] and r.get("status") in ("in_progress", "waiting", "queued", "pending")),
                   key=lambda r: -r["id"])
    for r in older:
        if r.get("status") in ("in_progress", "waiting") or not never_started(r, 0, now, stuck_after):
            return r
    for r in older[:HOLDER_READS]:
        jobs = fetch(f"repos/{repo}/actions/runs/{r['id']}/jobs?per_page=100&filter=latest")
        if not isinstance(jobs, dict):
            return None
        if jobs.get("total_count", len(jobs.get("jobs") or [])):
            return r
    return False


def job_stuck(job, now, after):
    """THE decision "this job sits in the queue": seconds it has waited when the job is queued, has no runner and has waited at least `after`
    seconds, else None. (`waiting` jobs, held by needs or an environment approval, are another status and never count.) Called by the
    run waiter and the sweep (NO-RUNNER, `after` = NORUNNER_AFTER)."""
    since = ts(job.get("created_at")) or ts(job.get("started_at"))
    if job.get("status") != "queued" or job.get("runner_name") or since is None or now - since < after:
        return None
    return int(now - since)


def run_is_idle(found, job_list):
    """THE decision "this run is not running" (an ownerless-work check judges the item of such a run as if it had no run):
    `found` (stuck_findings of the run) holds a STUCK finding (no job ever started, not waiting on a group), or holds a NO-RUNNER finding
    and no job of the run has a runner (none runs, none has run): everything queued waits. A run with a NO-RUNNER job next to a job that
    runs, or ran, on a runner is running: it is listed, but it is not idle."""
    return any(f["kind"] == "STUCK" for f in found) or (bool(found) and not any(j.get("runner_name") for j in job_list))


def run_actors(run):
    """The logins that started a run, [actor, triggering_actor] without repeats and blanks (original case); [] when the answer names none.
    The one reader of "who started it": the line text (finding_text) and the sweep's actor_out both come from it."""
    out = []
    for key in ("actor", "triggering_actor"):
        who = run.get(key)
        login = who.get("login") if isinstance(who, dict) else None
        if isinstance(login, str) and login.strip() and login.strip() not in out:
            out.append(login.strip())
    return out


def stuck_findings(repo, run, jobs, now, stuck_after, norunner_after, group_wait=lambda: False):
    """Structured findings for one unfinished run from its job list (`jobs` = the .../jobs answer): [{kind: STUCK | NO-RUNNER, key, repo, run,
    workflow, branch, job, job_name, labels, wait, url, idle}]; `idle` = run_is_idle (the same value on every finding of the run). `group_wait()` says whether a job-less run waits in a concurrency group (True / False,
    None = unreadable); it is called only for a job-less queued run old enough. None when group_wait could not be read."""
    status, created = run.get("status"), ts(run.get("created_at"))
    job_list = jobs.get("jobs") or []
    total = jobs.get("total_count", len(job_list))
    base = {"repo": repo, "run": run.get("id"), "workflow": run.get("name") or "?", "branch": run.get("head_branch") or "?",
            "url": run.get("html_url") or "", "job": None, "job_name": None, "labels": [], "actors": run_actors(run)}
    found = []
    if never_started(run, total, now, stuck_after):
        grp = group_wait()
        if grp is None:
            return None
        if not grp:
            found.append(dict(base, kind="STUCK", key=f"run {run.get('id')}", wait=int(now - created), status=status))
    for j in job_list:
        waited = job_stuck(j, now, norunner_after)
        if waited is not None:
            found.append(dict(base, kind="NO-RUNNER", key=f"job {j.get('id')}", job=j.get("id"), job_name=j.get("name") or "?",
                              labels=list(j.get("labels") or []), wait=waited))
    idle = run_is_idle(found, job_list)
    return [dict(f, idle=idle) for f in found]


def branch_tips(repo, fetch, cache):
    """The tip SHAs of every branch of `repo` (GET repos/R/branches, 100 per page, at most 10 pages), read once per repo into `cache`;
    None when a page could not be read or the repo has more branches (then nothing is decided from it)."""
    if repo not in cache:
        tips = set()
        for page in range(1, 11):
            data = fetch(f"repos/{repo}/branches?per_page=100&page={page}")
            if not isinstance(data, list):
                tips = None
                break
            tips |= {(b.get("commit") or {}).get("sha") for b in data if isinstance(b, dict)} - {None}
            if len(data) < 100:
                break
        else:
            tips = None
        cache[repo] = tips
    return cache[repo]


def dead_stuck(repo, run, fetch, now, cache, dead_days=DEAD_DAYS):
    """THE decision "this STUCK run is dead, not news": created more than `dead_days` days ago and its head commit is the
    tip of no branch any more (the branch moved on or was deleted), so no push or dispatch will ever touch it again and it cannot be
    cancelled (409). The sweep drops it instead of listing it every day. A run whose commit is still a tip, a younger run
    and an unreadable branch list (branch_tips None) stay STUCK. A dead run holds no concurrency group (waits_on_group counts only live
    runs), so a newer job-less run of the same workflow behind it is STUCK on its own line and shows the blocked CI."""
    created, sha = ts(run.get("created_at")), run.get("head_sha")
    if created is None or not sha or now - created < dead_days * 86400:
        return False
    tips = branch_tips(repo, fetch, cache)
    return tips is not None and sha not in tips


def finding_text(f):
    tag = f"{f['repo']} run {f['run']} {f['workflow']} ({f['branch']})"
    who = f"; started by {', '.join(f['actors'])}" if f.get("actors") else ""   # the session-start report is about the person's own runs
    if f["kind"] == "WAIT":
        return f"WAIT {tag}: job \"{f['job_name']}\" [{','.join(f['labels']) or '-'}] queued {f['wait'] // 60} min; {f['note']}"
    if f["kind"] == "STUCK":
        return (f"STUCK {tag}: {f['wait'] // 60} min {f['status']} with no job; this run cannot be cancelled; "
                f"a new dispatch or push cancels any run pending in the same concurrency group, check the workflow's group first{who}")
    return f"NO-RUNNER {tag}: job \"{f['job_name']}\" [{','.join(f['labels']) or '-'}] queued {f['wait'] // 60} min without a runner{who}" + (f"; {f['note']}" if f.get("note") else "")


def inspect(repo, run, fetch, now, stuck_after=STUCK_AFTER, norunner_after=NORUNNER_AFTER, behind=None, idle_out=None, annotate=None):
    """Findings for one unfinished run: [("STUCK" | "NO-RUNNER", key, line)], [] when healthy, still within the thresholds or waiting on its
    concurrency group, None when a needed read failed (decide nothing this round). Costs no call for a run younger than both thresholds
    (a healthy run gets its job within seconds). The decisions are stuck_findings() / job_stuck(). `behind` (a dict, optional) gets
    {str(run id): "run <id> (<branch>)"} for a run that waits behind a live holder, and loses the entry otherwise. `idle_out` (a set,
    optional) gets the run's id (str) when it has a finding and run_is_idle says it is not running. `annotate(repo, finding)` (optional)
    returns the finding to print: the same one, one with a `note`, or kind "WAIT" with a `note` (the job will start by itself; a run with
    only such findings is not idle)."""
    status, created = run.get("status"), ts(run.get("created_at"))
    if behind is not None:
        behind.pop(str(run.get("id")), None)
    if status not in ("queued", "pending", "in_progress") or created is None or now - created < min(stuck_after, norunner_after):
        return []
    jobs = fetch(f"repos/{repo}/actions/runs/{run.get('id')}/jobs?per_page=100&filter=latest")
    if not isinstance(jobs, dict):
        return None

    def group_wait():
        holder = waits_on_group(repo, run, fetch, now, stuck_after)
        if holder and behind is not None:
            behind[str(run.get("id"))] = f"run {holder['id']} ({holder.get('head_branch') or '?'})"
        return holder
    found = stuck_findings(repo, run, jobs, now, stuck_after, norunner_after, group_wait)
    if found is None:
        return None
    if annotate is not None:
        found = [annotate(repo, f) for f in found]
    if idle_out is not None and found and found[0]["idle"] and any(f["kind"] != "WAIT" for f in found):
        idle_out.add(str(run.get("id")))
    return [(f["kind"], f["key"], finding_text(f)) for f in found]


def sweep(repos, fetch=api, now=time.time, stuck_after=STUCK_AFTER, norunner_after=NORUNNER_AFTER, out=lambda s: print(s, flush=True), stuck_out=None,
          actor_out=None, deadline=None, judged_out=None, dead_days=DEAD_DAYS, state=None, new_annotate=None):
    """Read-only list of the stuck runs and runner-less jobs of `repos` (queued, pending and in-progress runs). Exit code 0 / 1 / 3 (see the
    module doc). Never cancels or dispatches anything. A dead STUCK run (dead_stuck) is not listed. `stuck_out` (a set, optional) gets the id
    (str) of every run that is not running (run_is_idle), a dead one too, so an ownerless-work check does not count it as a live run of its
    item. A run with one runner-less job next to a job that runs is listed but is not in the set. `actor_out` (a dict,
    optional) gets {listed line: [logins that started the run]} (run_actors; [] = the answer names nobody), so a caller can tell
    the runs of the person from the runs of others; it never changes what is listed. `deadline` (by the clock `now`, optional): once it has
    passed the sweep stops and one ERROR line says what it did not read; a sweep with a deadline reads the newest runs of a repo first,
    because those are the ones a current item waits on. `judged_out` (a set, optional) gets the id (str) of every run it judged, so the
    caller can judge the others that matter to it. `new_annotate()` (optional) returns the `annotate` hook of this sweep; a finding it turns
    into WAIT is not listed."""
    state = state or _SELF
    annotate = new_annotate() if new_annotate else None
    listed = unreadable = False
    t = now()
    tips = {}
    repos = list(repos)
    for i, repo in enumerate(repos):
        if deadline is not None and now() >= deadline:
            out(f"ERROR stuck-run scan: time budget used, {len(repos) - i} repo(s) not read ({', '.join(repos[i:])})")
            return 3
        seen = {}
        for status in ("queued", "pending", "in_progress"):
            data = fetch(f"repos/{repo}/actions/runs?status={status}&per_page=100")
            if not isinstance(data, dict):
                out(f"ERROR {repo}: {status} runs not read ({'not found' if data == NOT_FOUND else state.last_error or 'unknown'})")
                unreadable = True
                continue
            for r in data.get("workflow_runs", []):
                seen[r.get("id")] = r
        runs = sorted(seen.values(), key=lambda x: x.get("id") or 0, reverse=deadline is not None)
        for j, r in enumerate(runs):
            if deadline is not None and now() >= deadline:
                rest = f" and {len(repos) - i - 1} repo(s) ({', '.join(repos[i + 1:])})" if repos[i + 1:] else ""
                out(f"ERROR stuck-run scan: time budget used, {len(runs) - j} older run(s) of {repo}{rest} not read")
                return 3
            found = inspect(repo, r, fetch, t, stuck_after, norunner_after, idle_out=stuck_out, annotate=annotate)
            if found is None:
                out(f"ERROR {repo} run {r.get('id')}: jobs not read ({state.last_error or 'unknown'})")
                unreadable = True
                continue
            if judged_out is not None:
                judged_out.add(str(r.get("id")))
            for kind, _key, text in found:
                if kind == "WAIT" or (kind == "STUCK" and dead_stuck(repo, r, fetch, t, tips, dead_days)):
                    continue
                out(text)
                if actor_out is not None:
                    actor_out[text] = run_actors(r)
                listed = True
    return 3 if unreadable else 1 if listed else 0


def failed_jobs(jobs):
    """Names of the jobs that did not succeed (failure, cancelled, timed_out ...); [] when the answer is empty."""
    return [j.get("name", "?") for j in (jobs or {}).get("jobs", [])
            if j.get("conclusion") not in (None, "success", "skipped", "neutral")]


def result_line(repo, run, jobs):
    ok = run.get("conclusion") == "success"
    names = failed_jobs(jobs)
    attempt = run.get("run_attempt")
    retry = f", attempt {attempt}" if isinstance(attempt, int) and attempt > 1 else ""
    dropped = run.get("conclusion") == "cancelled" and (jobs or {}).get("jobs") == []   # an unread job list stays FAIL
    return (f"{'OK' if ok else 'DROPPED' if dropped else 'FAIL'} {repo} run {run.get('id')} {run.get('name') or '?'} ({run.get('head_branch') or '?'}{retry}): "
            f"{run.get('conclusion')}; failed jobs: {', '.join(names) if names else '-'} {run.get('html_url') or ''}").rstrip()


def wait(repo, run_ids, fetch=api, sleep=time.sleep, now=time.time, interval=INTERVAL, limit=MAX_WAIT, out=lambda s: print(s, flush=True),
         stuck_after=STUCK_AFTER, norunner_after=NORUNNER_AFTER, exit_on_norunner=False, new_annotate=None, state=None):
    """Poll until every run is completed, not found, or `limit` seconds pass. Returns the exit code (0 / 1 / 2 / 3, see the module doc).
    fetch/sleep/now are injectable for tests (a fetch that fails sets `state.last_error` like api() does; without it the reason is "unknown").
    `new_annotate()` (optional) returns the `annotate` hook of one poll round."""
    state = state or _SELF
    pending, code, missing, unreadable, start = list(run_ids), 0, False, False, now()
    stuck = norunner = False
    behind = {}    # str(run id) -> "run <id> (<branch>)" it waits behind in a concurrency group (filled by inspect)
    told = set()   # (run, job, kind) of the NO-RUNNER / WAIT lines already printed: a WAIT never hides a later NO-RUNNER
    attempts, fails, reasons = {}, {}, {}
    while pending:
        annotate = new_annotate() if new_annotate else None
        for rid in list(pending):
            state.last_error = ""
            run = fetch(f"repos/{repo}/actions/runs/{rid}")
            if isinstance(run, dict) or run == NOT_FOUND:
                fails[rid] = 0
            else:
                fails[rid] = fails.get(rid, 0) + 1
                reasons[rid] = state.last_error or "unknown"
                if fails[rid] == FAIL_STREAK:
                    out(f"ERROR {repo} run {rid}: {reasons[rid]}")
            if run == NOT_FOUND:
                out(f"NOTFOUND {repo} run {rid}: GitHub answered 404 (wrong run id or repo, or no access); not waiting for it")
                missing = True
                pending.remove(rid)
                continue
            if not isinstance(run, dict):
                continue
            attempt = run.get("run_attempt") if isinstance(run.get("run_attempt"), int) else 1
            if attempt > attempts.get(rid, attempt):   # a re-run started between two polls: this is a new attempt, keep waiting
                out(f"RERUN {repo} run {rid}: attempt {attempt} started")
            attempts[rid] = attempt
            if run.get("status") == "completed":
                jobs = None if run.get("conclusion") == "success" else fetch(f"repos/{repo}/actions/runs/{rid}/jobs?per_page=100&filter=latest")
                out(result_line(repo, run, None if jobs == NOT_FOUND else jobs))
                code = code or (0 if run.get("conclusion") == "success" else 1)
                pending.remove(rid)
                continue
            for kind, key, text in inspect(repo, run, fetch, now(), stuck_after, norunner_after, behind, annotate=annotate) or []:
                if (rid, key, kind) in told:
                    continue
                told.add((rid, key, kind))
                out(text)
                if kind == "WAIT":   # the job starts by itself, keep waiting
                    continue
                if kind == "STUCK" or exit_on_norunner:
                    stuck, norunner = stuck or kind == "STUCK", norunner or kind != "STUCK"
                    pending.remove(rid)
                    break
        if not pending:
            break
        if now() - start + interval > limit:
            for rid in pending:
                minutes = int((now() - start) // 60)
                if fails.get(rid):
                    out(f"UNREADABLE {repo} run {rid}: last read failed ({reasons[rid]}) after {minutes} min, stopped waiting")
                    unreadable = True
                else:
                    why = f"; waiting behind {behind[str(rid)]}" if str(rid) in behind else ""
                    out(f"WAIT {repo} run {rid}: still running after {minutes} min, stopped waiting{why}")
            return 2 if missing else 3 if unreadable else EXIT_STUCK if stuck else EXIT_NORUNNER if norunner else 1
        sleep(interval)
    return 2 if missing else 3 if unreadable else EXIT_STUCK if stuck else EXIT_NORUNNER if norunner else code


def main(argv, prog="ci_wait.py", doc=__doc__, stuck_after=STUCK_AFTER, norunner_after=NORUNNER_AFTER, do_wait=wait, do_sweep=sweep):
    """The command line. A layer passes its own name, help text, defaults and its own wait / sweep."""
    if argv and argv[0] in ("-h", "--help"):
        print(doc)
        return 0
    argv, opts, i = list(argv), {"stuck": stuck_after, "norunner": norunner_after}, 0
    sweep_mode = exit_nr = False
    rest = []
    try:
        while i < len(argv):
            a = argv[i]
            if a in ("--stuck-after", "--no-runner-after"):
                opts["stuck" if a == "--stuck-after" else "norunner"] = int(argv[i + 1])
                i += 1
            elif a == "--sweep":
                sweep_mode = True
            elif a == "--exit-on-no-runner":
                exit_nr = True
            else:
                rest.append(a)
            i += 1
    except (IndexError, ValueError):
        rest = []
    if sweep_mode:
        if not rest or not all("/" in r for r in rest):
            print(f"usage: {prog} --sweep OWNER/REPO [OWNER/REPO ...] [--stuck-after S] [--no-runner-after S]", file=sys.stderr)
            return 2
        return do_sweep(rest, stuck_after=opts["stuck"], norunner_after=opts["norunner"])
    if len(rest) < 2 or "/" not in rest[0] or not all(a.isdigit() for a in rest[1:]):
        print(f"usage: {prog} OWNER/REPO RUN_ID [RUN_ID ...] [--stuck-after S] [--no-runner-after S] [--exit-on-no-runner]\n"
              f"       {prog} --sweep OWNER/REPO [OWNER/REPO ...]", file=sys.stderr)
        return 2
    return do_wait(rest[0], rest[1:], stuck_after=opts["stuck"], norunner_after=opts["norunner"], exit_on_norunner=exit_nr)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    sys.exit(main(sys.argv[1:]))
