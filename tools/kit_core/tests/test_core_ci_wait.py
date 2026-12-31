"""Tests for kit_core/ci_wait.py (STUCK, NO-RUNNER, the sweep) with recorded API answers: no network, no gh.

Run: python -m unittest discover -s tools/kit_core/tests -p test_core_ci_wait.py
"""
import sys
import unittest
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from kit_core import ci_wait as kb  # noqa: E402

NOW = datetime(2026, 11, 16, 20, 0, 0, tzinfo=timezone.utc).timestamp()
R = "o/r"


def iso(sec_ago):
    return datetime.fromtimestamp(NOW - sec_ago, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def run(rid, status="queued", age=600, touched=False, wf=7, branch="main"):
    return {"id": rid, "status": status, "name": "Deploy", "head_branch": branch, "workflow_id": wf, "created_at": iso(age),
            "updated_at": iso(age - 90 if touched else age), "run_attempt": 1, "html_url": f"https://x/{rid}"}


def job(jid, status="queued", runner=None, age=900, labels=("self-hosted",)):
    return {"id": jid, "name": f"build {jid}", "status": status, "runner_name": runner, "labels": list(labels), "created_at": iso(age)}


class Fake:
    """fetch(path) answering from a table; paths not in it fail (None)."""

    def __init__(self, runs=None, jobs=None, group=()):
        self.runs, self.jobs, self.group, self.calls = runs or {}, jobs or {}, group, []

    def __call__(self, path):
        self.calls.append(path)
        if "/jobs" in path:
            rid = int(path.split("/runs/")[1].split("/")[0])
            js = self.jobs.get(rid, [])
            return {"total_count": len(js), "jobs": js}
        if "/workflows/" in path:   # like GitHub: `branch=` keeps only that branch's runs (entries without head_branch match any)
            q = urllib.parse.parse_qs(path.partition("?")[2]).get("branch")
            return {"workflow_runs": [r for r in self.group if not q or r.get("head_branch", q[0]) == q[0]]}
        if "?status=" in path:
            st = path.split("?status=")[1].split("&")[0]
            return {"workflow_runs": [r for r in self.runs.values() if r["status"] == st]}
        return self.runs.get(int(path.rsplit("/", 1)[1]))


class FakeTips(Fake):
    """Fake that also answers the branch list: `tips` = the tip SHAs, None = unreadable."""

    def __init__(self, tips=None, **kw):
        super().__init__(**kw)
        self.tips = tips

    def __call__(self, path):
        if "/branches" in path:
            self.calls.append(path)
            return None if self.tips is None else [{"name": f"b{i}", "commit": {"sha": t}} for i, t in enumerate(self.tips)]
        return super().__call__(path)


class Inspect(unittest.TestCase):
    def kinds(self, r, f, **kw):
        res = kb.inspect(R, r, f, NOW, **kw)
        return None if res is None else [k for k, _, _ in res]

    def test_healthy_run_gets_its_job_and_nothing_is_reported(self):
        f = Fake(jobs={1: [job(10, "in_progress", "runner-1", age=590)]})
        self.assertEqual(self.kinds(run(1, "in_progress", age=600), f), [])

    def test_young_run_costs_no_call(self):
        f = Fake()
        self.assertEqual(self.kinds(run(1, age=60), f), [])
        self.assertEqual(f.calls, [])

    def test_stuck_run_without_jobs_is_reported(self):
        f = Fake()
        res = kb.inspect(R, run(1, age=600), f, NOW)
        self.assertEqual([k for k, _, _ in res], ["STUCK"])
        self.assertIn("STUCK o/r run 1 Deploy (main): 10 min queued with no job; this run cannot be cancelled; a new dispatch or push cancels "
                      "any run pending in the same concurrency group, check the workflow's group first", res[0][2])

    def test_pending_status_is_stuck_too(self):
        self.assertEqual(self.kinds(run(1, "pending", age=400), Fake()), ["STUCK"])

    def test_waiting_on_concurrency_group_is_not_stuck(self):
        holder = {"id": 0, "status": "in_progress"}   # older id, same workflow and branch
        self.assertEqual(self.kinds(run(5, "pending", age=600), Fake(group=[holder])), [])

    def test_newer_run_of_same_workflow_does_not_hide_a_stuck_run(self):
        newer = {"id": 99, "status": "in_progress"}   # the re-dispatch that works; the old run is still stuck
        self.assertEqual(self.kinds(run(5, age=600), Fake(group=[newer])), ["STUCK"])

    def test_run_touched_by_github_is_not_stuck(self):
        self.assertEqual(self.kinds(run(5, "pending", age=600, touched=True), Fake()), [])

    def test_run_that_starts_just_before_the_threshold(self):
        # 179 s old: below the threshold, no call and no report; 181 s old but the job exists now: healthy
        self.assertEqual(self.kinds(run(1, age=179), Fake()), [])
        f = Fake(jobs={1: [job(10, "in_progress", "runner-1", age=5)]})
        self.assertEqual(self.kinds(run(1, age=181), f), [])

    def test_threshold_option(self):
        self.assertEqual(self.kinds(run(1, age=60), Fake(), stuck_after=30, norunner_after=30), ["STUCK"])

    def test_job_without_runner_is_reported_with_its_labels(self):
        f = Fake(jobs={1: [job(10), job(11, "in_progress", "runner-2")]})
        res = kb.inspect(R, run(1, "queued", age=1000, touched=True), f, NOW)
        self.assertEqual([k for k, _, _ in res], ["NO-RUNNER"])
        self.assertIn('job "build 10" [self-hosted] queued 15 min without a runner', res[0][2])

    def test_job_queued_for_less_than_the_threshold_is_not_reported(self):
        f = Fake(jobs={1: [job(10, age=500)]})
        self.assertEqual(self.kinds(run(1, "in_progress", age=1000), f), [])

    def test_unreadable_jobs_decide_nothing(self):
        self.assertIsNone(kb.inspect(R, run(1, age=900), lambda p: None, NOW))


class Waiter(unittest.TestCase):
    def go(self, fetch, ids=(1,), **kw):
        out, t = [], [NOW]

        def sleep(s):
            t[0] += s
        code = kb.wait(R, [str(i) for i in ids], fetch=fetch, sleep=sleep, now=lambda: t[0], interval=300, limit=3600, out=out.append, **kw)
        return code, out

    def test_stuck_run_prints_one_line_and_exits_4(self):
        f = Fake(runs={1: run(1, age=600)})
        code, out = self.go(f)
        self.assertEqual(code, 4)
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0].startswith("STUCK o/r run 1 "))

    def test_no_runner_is_printed_once_and_the_wait_continues(self):
        runs = {1: run(1, "in_progress", age=1000, touched=True)}
        f = Fake(runs=runs, jobs={1: [job(10)]})
        calls = [0]
        orig = f.__call__

        def fetch(path):
            if path.endswith(f"/runs/1") and calls[0] >= 2:   # finishes on the third poll
                return dict(runs[1], status="completed", conclusion="success")
            if path.endswith("/runs/1"):
                calls[0] += 1
            return orig(path)
        code, out = self.go(fetch)
        self.assertEqual(code, 0)
        self.assertEqual([l.split()[0] for l in out], ["NO-RUNNER", "OK"])

    def test_exit_on_no_runner(self):
        f = Fake(runs={1: run(1, "in_progress", age=1000, touched=True)}, jobs={1: [job(10)]})
        code, out = self.go(f, exit_on_norunner=True)
        self.assertEqual(code, 5)
        self.assertEqual(len(out), 1)

    def test_group_waiting_run_keeps_waiting_until_the_limit(self):
        f = Fake(runs={5: run(5, "pending", age=600)}, group=[{"id": 1, "status": "in_progress"}])
        code, out = self.go(f, ids=(5,))
        self.assertEqual(code, 1)
        self.assertTrue(out[-1].startswith("WAIT "))

    def test_healthy_young_run_costs_one_call_per_poll(self):
        runs = {1: run(1, "queued", age=10)}
        f = Fake(runs=runs)
        n = [0]

        def fetch(path):
            n[0] += 1
            return dict(runs[1], status="completed", conclusion="success") if n[0] > 1 else f(path)
        code, out = self.go(fetch)
        self.assertEqual(code, 0)
        self.assertEqual([c for c in f.calls if "/jobs" in c], [])


class WaiterCalls(unittest.TestCase):
    """What one poll costs (the README and the module doc say so): one call for the run itself; a run older than --stuck-after /
    --no-runner-after (180 s by default) costs one more call per poll, the job list (inspect); a job-less queued run also reads its workflow's runs."""

    def polls(self, first_age, status="in_progress", jobs=None, group=(), finish_at=3, touched=True):
        """The paths the waiter read (without query), for a run that is `first_age` seconds old at poll 1 and finished at poll `finish_at`."""
        runs = {1: run(1, status, age=first_age, touched=touched)}
        f = Fake(runs=runs, jobs=jobs or {1: [job(10, "in_progress", "runner-1", age=60)]}, group=group)
        t, seen, reads = [NOW], [], [0]

        def fetch(path):
            seen.append(path)
            if path.endswith("/runs/1"):
                reads[0] += 1
                if reads[0] >= finish_at:
                    return dict(runs[1], status="completed", conclusion="success")
            return f(path)

        def sleep(s):
            t[0] += s
        kb.wait(R, ["1"], fetch=fetch, sleep=sleep, now=lambda: t[0], interval=300, limit=3600, out=lambda s: None)
        return [p.split("?")[0].replace("repos/o/r/actions/", "") for p in seen]

    def test_a_run_older_than_the_threshold_costs_a_jobs_call_per_poll(self):
        # the run is 200 s old at poll 1 (older than 180 s): [run, jobs], [run, jobs], then [run] finds it completed (success: no jobs call)
        self.assertEqual(self.polls(200), ["runs/1", "runs/1/jobs", "runs/1", "runs/1/jobs", "runs/1"])

    def test_a_younger_run_costs_one_call_until_it_passes_the_threshold(self):
        # 100 s old at poll 1: [run]; 300 s later it is 400 s old: [run, jobs]; then [run] completed
        self.assertEqual(self.polls(100), ["runs/1", "runs/1", "runs/1/jobs", "runs/1"])

    def test_a_job_less_queued_run_also_reads_its_workflow_runs(self):
        calls = self.polls(400, status="queued", jobs={1: []}, group=[{"id": 0, "status": "in_progress"}], touched=False)   # waits in its group: never STUCK
        self.assertEqual(calls[:3], ["runs/1", "runs/1/jobs", "workflows/7/runs"])


class GroupAcrossBranches(unittest.TestCase):
    """A workflow-level concurrency group (`concurrency: group: ci`) spans branches. A run of a
    feature branch (workflow_dispatch) is pending with no job behind an older run on dev (in progress):
    it waits its turn and must not be reported STUCK (a re-dispatch there would cancel the pending run of someone else)."""

    def case(self, holder_status="in_progress", holder_id=201):
        waiting = run(202, "pending", age=600, wf=4, branch="feature/x")
        holder = dict(run(holder_id, holder_status, age=621, touched=True, wf=4, branch="dev"))
        return waiting, Fake(runs={waiting["id"]: waiting}, group=[holder, dict(waiting)])

    def test_pending_run_behind_an_older_run_of_another_branch_is_not_stuck(self):
        waiting, f = self.case()
        self.assertEqual(kb.inspect(R, waiting, f, NOW), [])

    def test_queued_holder_on_another_branch_counts_too(self):
        waiting, f = self.case("queued")
        self.assertEqual(kb.inspect(R, waiting, f, NOW), [])

    def test_the_waiter_keeps_waiting_instead_of_exit_4(self):
        waiting, f = self.case()
        out, t = [], [NOW]

        def sleep(s):
            t[0] += s
        code = kb.wait(R, [str(waiting["id"])], fetch=f, sleep=sleep, now=lambda: t[0], interval=300, limit=3600, out=out.append)
        self.assertEqual(code, 1)
        self.assertEqual([l.split()[0] for l in out], ["WAIT"])

    def test_still_stuck_when_the_other_branch_run_has_finished_or_is_newer(self):
        for status, hid in (("completed", 201), ("in_progress", 300)):
            with self.subTest(status=status, holder=hid):
                waiting, f = self.case(status, hid)
                self.assertEqual([k for k, _, _ in kb.inspect(R, waiting, f, NOW)], ["STUCK"])


class GroupReasonOnTheLine(unittest.TestCase):
    """The WAIT line of a run that waits in a concurrency group names the run it waits behind (any branch); a run with no live holder is STUCK."""

    def test_wait_line_names_the_run_and_branch_it_waits_behind(self):
        waiting = run(202, "pending", age=600, wf=4, branch="A")
        holder = dict(run(201, "in_progress", age=621, touched=True, wf=4, branch="B"))
        f = Fake(runs={waiting["id"]: waiting}, group=[holder, dict(waiting)])
        out, t = [], [NOW]

        def sleep(s):
            t[0] += s
        code = kb.wait(R, [str(waiting["id"])], fetch=f, sleep=sleep, now=lambda: t[0], interval=300, limit=3600, out=out.append)
        self.assertEqual(code, 1)
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0].startswith("WAIT "), out[0])
        self.assertIn("waiting behind run 201 (B)", out[0])

    def test_nothing_active_anywhere_is_still_stuck(self):
        waiting = run(202, "pending", age=600, wf=4, branch="A")
        f = Fake(runs={waiting["id"]: waiting}, group=[dict(waiting)])
        out = []
        code = kb.wait(R, [str(waiting["id"])], fetch=f, sleep=lambda s: None, now=lambda: NOW, interval=300, limit=3600, out=out.append)
        self.assertEqual(code, kb.EXIT_STUCK)
        self.assertTrue(out[0].startswith("STUCK "), out[0])


class GroupHolderAlive(unittest.TestCase):
    """An older run holds the group only while it is alive (in progress / waiting, or queued / pending and not what
    stuck_findings calls job-less and untouched). A dead queued run of any branch must not hide a stuck run for the waiter's 6 h."""

    def wait(self, f, rid):
        out, t = [], [NOW]

        def sleep(s):
            t[0] += s
        code = kb.wait(R, [str(rid)], fetch=f, sleep=sleep, now=lambda: t[0], interval=300, limit=3600, out=out.append)
        return code, out

    def test_a_dead_queued_run_of_another_branch_holds_nothing(self):
        dead = run(1, "queued", age=20 * 86400, branch="deleted-branch")
        stuck = run(2, "pending", age=600, branch="dev")
        code, out = self.wait(Fake(runs={2: stuck}, group=[dead, stuck]), 2)
        self.assertEqual(code, 4)
        self.assertEqual([l.split()[:4] for l in out], [["STUCK", R, "run", "2"]])

    def test_an_untouched_queued_holder_with_a_job_waiting_for_a_runner_counts(self):
        holder = run(1, "queued", age=3600, branch="dev")   # GitHub may leave updated_at at creation while its job waits for a runner
        waiting = run(2, "pending", age=600, branch="x")
        self.assertEqual(kb.inspect(R, waiting, Fake(jobs={1: [job(10, age=3600)]}, group=[holder, waiting]), NOW), [])

    def test_a_holder_waiting_for_an_environment_approval_counts(self):
        holder = run(1, "waiting", age=3600, touched=True, branch="dev")
        waiting = run(2, "pending", age=600, branch="x")
        self.assertEqual(kb.inspect(R, waiting, Fake(group=[holder, waiting]), NOW), [])

    def test_holder_job_reads_are_capped(self):
        ghosts = [run(i, "queued", age=5000 + i, branch=f"b{i}") for i in range(1, 7)]   # job-less, untouched, all older than run 10
        waiting = run(10, "pending", age=600, branch="x")
        f = Fake(group=ghosts + [waiting])
        self.assertEqual([k for k, _, _ in kb.inspect(R, waiting, f, NOW)], ["STUCK"])
        other_jobs = [c for c in f.calls if "/jobs" in c and "/runs/10/" not in c]
        self.assertEqual(len(other_jobs), kb.HOLDER_READS)

    def test_an_unreadable_holder_job_list_decides_nothing(self):
        holder = run(1, "queued", age=3600, branch="dev")
        waiting = run(2, "pending", age=600, branch="x")
        base = Fake(group=[holder, waiting])
        self.assertIsNone(kb.inspect(R, waiting, lambda p: None if "/runs/1/jobs" in p else base(p), NOW))


class Sweep(unittest.TestCase):
    def test_lists_stuck_and_no_runner_and_exits_1(self):
        runs = {1: run(1, age=7000), 2: run(2, "in_progress", age=1000, touched=True), 3: run(3, "in_progress", age=1000, touched=True)}
        f = Fake(runs=runs, jobs={2: [job(20)], 3: [job(30, "in_progress", "r1", age=900)]})
        out = []
        self.assertEqual(kb.sweep([R], fetch=f, now=lambda: NOW, out=out.append), 1)
        self.assertEqual([l.split()[0] for l in out], ["STUCK", "NO-RUNNER"])

    def test_clean_repo_exits_0(self):
        out = []
        self.assertEqual(kb.sweep([R], fetch=Fake(), now=lambda: NOW, out=out.append), 0)
        self.assertEqual(out, [])

    def test_unreadable_repo_exits_3(self):
        out = []
        self.assertEqual(kb.sweep([R], fetch=lambda p: None, now=lambda: NOW, out=out.append), 3)
        self.assertTrue(out[0].startswith("ERROR o/r"))

    def test_sweep_only_reads(self):
        f = Fake(runs={1: run(1, age=7000)})
        kb.sweep([R], fetch=f, now=lambda: NOW, out=lambda s: None)
        self.assertTrue(all(c.startswith("repos/") and "cancel" not in c and "dispatch" not in c for c in f.calls))

    def test_a_stuck_run_older_than_the_limit_whose_commit_is_no_branch_tip_is_dead_and_not_listed(self):
        """Two runs queued with no job for days cannot be cancelled and their commits are
        no branch tip any more (main moved on, the other branch is deleted): listed every day as STUCK, nothing could ever clear them."""
        dead = dict(run(1, age=(kb.DEAD_DAYS + 1) * 86400), head_sha="dead")
        f = FakeTips(tips=["new1", "new2"], runs={1: dead})
        out = []
        self.assertEqual(kb.sweep([R], fetch=f, now=lambda: NOW, out=out.append), 0)
        self.assertEqual(out, [])
        self.assertEqual(len([c for c in f.calls if "/branches" in c]), 1)   # one branch list for the repo

    def test_a_stuck_run_stays_listed_when_its_commit_is_a_tip_or_it_is_young_or_the_branches_are_unreadable(self):
        """No false negative: a run that a push or a dispatch could still replace, or one we cannot judge, is reported."""
        old = (kb.DEAD_DAYS + 1) * 86400
        cases = {"commit is still a tip": (dict(run(1, age=old), head_sha="new1"), ["new1"]),
                 "younger than the limit": (dict(run(1, age=(kb.DEAD_DAYS - 1) * 86400), head_sha="dead"), ["new1"]),
                 "branch list unreadable": (dict(run(1, age=old), head_sha="dead"), None),
                 "no head SHA": (run(1, age=old), ["new1"])}
        for why, (r, tips) in cases.items():
            with self.subTest(why):
                out = []
                self.assertEqual(kb.sweep([R], fetch=FakeTips(tips=tips, runs={1: r}), now=lambda: NOW, out=out.append), 1, why)
                self.assertEqual([l.split()[0] for l in out], ["STUCK"], why)

    def test_a_newer_run_behind_a_dead_run_is_listed_on_its_own(self):
        """A dead run (job-less, untouched, commit no branch tip) holds no group, so a newer job-less run of the
        same workflow, on its branch or another, is STUCK on its own line: the blocked CI stays visible and the dead run is dropped."""
        old = (kb.DEAD_DAYS + 1) * 86400
        for branch in ("main", "dev"):
            with self.subTest(branch=branch):
                r1 = dict(run(1, age=old), head_sha="dead")
                r2 = dict(run(2, status="pending", age=3600, branch=branch), head_sha="new1")
                f = FakeTips(tips=["new1"], runs={1: r1, 2: r2}, group=[dict(r1), dict(r2)])
                out = []
                self.assertEqual(kb.sweep([R], fetch=f, now=lambda: NOW, out=out.append), 1)
                self.assertEqual([l.split()[:4] for l in out], [["STUCK", R, "run", "2"]])

    def test_a_healthy_newer_run_does_not_keep_a_dead_run_listed(self):
        """A newer run with a job that waits for a runner (queued, touched) is no reason to list a dead run every day."""
        old = (kb.DEAD_DAYS + 1) * 86400
        r1 = dict(run(1, age=old), head_sha="dead")
        r2 = dict(run(2, status="queued", age=120, touched=True, branch="dev"), head_sha="new1")
        f = FakeTips(tips=["new1"], runs={1: r1, 2: r2}, jobs={2: [job(20, age=60)]}, group=[dict(r1), dict(r2)])
        out = []
        self.assertEqual(kb.sweep([R], fetch=f, now=lambda: NOW, out=out.append), 0)
        self.assertEqual(out, [])

    def sweep_ids(self, f):
        ids, out = set(), []
        code = kb.sweep([R], fetch=f, now=lambda: NOW, out=out.append, stuck_out=ids)
        return ids, out, code

    def test_stuck_out_gets_the_runs_that_are_not_running_and_no_other_run(self):
        """An ownerless-work check judges an item as if a run that is not running did not exist. A run that is not running
        is one with a STUCK finding (queued / pending, no job, past the limit, not behind a live holder of its group) or whose jobs all
        wait for a runner (run_is_idle). Everything else is running or still young: never in the set."""
        runs = {1: run(1, age=7000),                                              # STUCK: queued, no job, past the limit
                2: run(2, age=60),                                                # job-less but young: GitHub is still starting it
                3: run(3, "in_progress", age=1000, touched=True),                 # healthy: its job runs on a runner
                4: run(4, "in_progress", age=1000, touched=True),                 # RUNNING: one job runs, another waits for a runner
                5: run(5, "queued", age=1000, touched=True),                      # its one job waits for a runner, nothing runs
                6: run(6, "in_progress", age=1000, touched=True)}                 # a finished job, the next one waits for a runner
        jobs = {3: [job(30, "in_progress", "r1", age=900)],
                4: [job(40, "in_progress", "r1", age=900), job(41, "queued", None, age=900)],
                5: [job(50, "queued", None, age=900)],
                6: [job(60, "completed", "r1", age=900), job(61, "queued", None, age=900)]}
        ids, out, code = self.sweep_ids(Fake(runs=runs, jobs=jobs))
        self.assertEqual(ids, {"1", "5"})
        self.assertEqual(code, 1)
        self.assertEqual([(l.split()[0], l.split()[3]) for l in out],           # every finding is still listed: the output did not change
                         [("STUCK", "1"), ("NO-RUNNER", "4"), ("NO-RUNNER", "5"), ("NO-RUNNER", "6")])

    def test_a_finding_the_hook_turns_into_wait_is_not_listed_and_its_run_is_not_idle(self):
        """A layer that can read the runners says "all busy": the job starts by itself, so it is no news and its run is a live one."""
        hooks = []

        def new_annotate():
            hooks.append(1)
            return lambda repo, f: dict(f, kind="WAIT", note="all busy") if f["run"] == 1 else f
        runs = {i: run(i, "queued", age=1000, touched=True) for i in (1, 2)}
        ids, out = set(), []
        code = kb.sweep([R], fetch=Fake(runs=runs, jobs={i: [job(i * 10, "queued", None, age=900)] for i in (1, 2)}), now=lambda: NOW,
                        out=out.append, stuck_out=ids, new_annotate=new_annotate)
        self.assertEqual(([l.split()[:4] for l in out], ids, code, len(hooks)), ([["NO-RUNNER", R, "run", "2"]], {"2"}, 1, 1))

    def test_stuck_out_is_empty_for_a_healthy_repo_and_the_listing_does_not_depend_on_it(self):
        self.assertEqual(self.sweep_ids(Fake())[:3], (set(), [], 0))
        runs = {1: run(1, age=7000)}
        out_with, out_without = [], []
        kb.sweep([R], fetch=Fake(runs=runs), now=lambda: NOW, out=out_with.append, stuck_out=set())
        kb.sweep([R], fetch=Fake(runs=runs), now=lambda: NOW, out=out_without.append)
        self.assertEqual(out_with, out_without)

    def test_stuck_out_keeps_the_id_of_a_dead_stuck_run_that_is_not_listed(self):
        dead = dict(run(1, age=(kb.DEAD_DAYS + 1) * 86400), head_sha="dead")
        ids, out, code = self.sweep_ids(FakeTips(tips=["new1"], runs={1: dead}))
        self.assertEqual((ids, out, code), ({"1"}, [], 0))

    def test_a_run_behind_a_live_holder_of_its_group_is_not_in_stuck_out(self):
        holder = run(1, "in_progress", age=3600, branch="dev")
        waiting = run(2, "pending", age=600, branch="x")
        ids, out, _ = self.sweep_ids(Fake(runs={1: holder, 2: waiting}, jobs={1: [job(10, "in_progress", "r1", age=3000)]}, group=[holder, waiting]))
        self.assertEqual((ids, out), (set(), []))

    def test_a_listed_line_names_who_started_the_run_and_actor_out_gets_the_logins(self):
        """The session-start report announces only the runs the session person started; for that the sweep says
        who started each listed run (actor and triggering_actor of the run) next to the line, and a line of another person names them."""
        runs = {1: dict(run(1, age=7000), actor={"login": "Alice"}, triggering_actor={"login": "Alice"}),
                2: dict(run(2, age=7000), actor={"login": "Alice"}, triggering_actor={"login": "Bob"}),
                3: run(3, age=7000)}                                              # no actor in the answer: unknown
        out, actors = [], {}
        kb.sweep([R], fetch=Fake(runs=runs), now=lambda: NOW, out=out.append, actor_out=actors)
        self.assertEqual([l.split()[3] for l in out], ["1", "2", "3"])
        self.assertIn("started by Alice", out[0])
        self.assertNotIn("Bob", out[0])
        self.assertIn("started by Alice, Bob", out[1])
        self.assertNotIn("started by", out[2])
        self.assertEqual([actors[l] for l in out], [["Alice"], ["Alice", "Bob"], []])   # [] = unknown: the caller announces it

    def test_actor_out_never_changes_what_is_listed(self):
        runs = {1: dict(run(1, age=7000), actor={"login": "Alice"}, triggering_actor={"login": "Alice"})}
        with_out, without = [], []
        kb.sweep([R], fetch=Fake(runs=runs), now=lambda: NOW, out=with_out.append, actor_out={})
        kb.sweep([R], fetch=Fake(runs=runs), now=lambda: NOW, out=without.append)
        self.assertEqual(with_out, without)

    def test_a_dead_run_of_another_person_is_dropped_like_any_dead_run_and_a_young_one_on_a_dead_ref_stays_listed(self):
        """Two stuck runs younger than DEAD_DAYS on a deleted branch are listed by
        design (dead_stuck) until DEAD_DAYS has passed; this is the limit the report text has to state."""
        young = dict(run(1, age=(kb.DEAD_DAYS - 1) * 86400), head_sha="dead", actor={"login": "Bob"}, triggering_actor={"login": "Bob"})
        old = dict(run(2, age=(kb.DEAD_DAYS + 1) * 86400), head_sha="dead2", actor={"login": "Bob"}, triggering_actor={"login": "Bob"})
        out, actors = [], {}
        kb.sweep([R], fetch=FakeTips(tips=["new1"], runs={1: young, 2: old}), now=lambda: NOW, out=out.append, actor_out=actors)
        self.assertEqual([l.split()[3] for l in out], ["1"])
        self.assertEqual(list(actors.values()), [["Bob"]])

    def test_main_usage(self):
        self.assertEqual(kb.main(["--sweep"]), 2)
        self.assertEqual(kb.main(["o/r", "1", "--stuck-after"]), 2)


class Merged(unittest.TestCase):
    """What came into the core when the two sides' versions were merged."""

    def test_a_sweep_past_its_deadline_stops_and_says_what_it_did_not_read(self):
        clock = [NOW]
        base = Fake(runs={1: run(1, age=7000), 2: run(2, age=6000), 3: run(3, age=5000)})

        def fetch(path):
            clock[0] += 10
            return base(path)
        out = []
        self.assertEqual(kb.sweep([R, "o/other"], fetch=fetch, now=lambda: clock[0], out=out.append, deadline=NOW + 35), 3)
        self.assertEqual([line.split()[3] for line in out if line.startswith("STUCK")], ["3"])   # the newest run first
        self.assertIn("2 older run(s) of o/r and 1 repo(s) (o/other) not read", out[-1])
        out = []
        self.assertEqual(kb.sweep([R, "o/other"], fetch=fetch, now=lambda: clock[0], out=out.append, deadline=clock[0]), 3)
        self.assertEqual(out, ["ERROR stuck-run scan: time budget used, 2 repo(s) not read (o/r, o/other)"])

    def test_the_sweep_names_every_run_it_judged(self):
        judged = set()
        kb.sweep([R], fetch=Fake(runs={1: run(1, age=10), 2: run(2, age=9000)}), now=lambda: NOW, out=lambda s: None, judged_out=judged)
        self.assertEqual(judged, {"1", "2"})

    def test_a_run_cancelled_before_any_job_is_dropped_not_failed(self):
        r = dict(run(5, "completed"), conclusion="cancelled")
        self.assertTrue(kb.result_line(R, r, {"jobs": []}).startswith("DROPPED o/r run 5"))
        self.assertTrue(kb.result_line(R, r, {"jobs": [{"name": "a", "conclusion": "cancelled"}]}).startswith("FAIL"))
        self.assertTrue(kb.result_line(R, r, None).startswith("FAIL"))   # an unread job list decides nothing

    def waiting(self, kinds):
        """wait() on a run whose one job has no runner; the hook answers `kinds` round by round."""
        clock, rounds, out = [NOW], [], []
        base = Fake(runs={9: run(9, "in_progress", age=5000, touched=True)}, jobs={9: [job(90, age=4000)]})

        def new_annotate():
            rounds.append(1)
            kind = kinds[min(len(rounds), len(kinds)) - 1]
            return lambda repo, f: dict(f, kind=kind, note="all matching runners " + ("busy" if kind == "WAIT" else "offline"))
        code = kb.wait(R, ["9"], fetch=base, sleep=lambda s: clock.__setitem__(0, clock[0] + s), now=lambda: clock[0], interval=300,
                       limit=1000, out=out.append, exit_on_norunner=True, new_annotate=new_annotate)
        return code, out, len(rounds)

    def test_a_job_that_only_waits_for_a_busy_runner_never_ends_the_wait(self):
        code, out, rounds = self.waiting(["WAIT"])
        self.assertEqual((code, len(out)), (1, 2), out)   # one WAIT line for the job, one at the limit
        self.assertIn("all matching runners busy", out[0])
        self.assertGreater(rounds, 1)   # a fresh hook per round

    def test_a_wait_line_does_not_hide_a_later_no_runner_line(self):
        code, out, _ = self.waiting(["WAIT", "NO-RUNNER"])
        self.assertEqual([line.split()[0] for line in out], ["WAIT", "NO-RUNNER"])
        self.assertTrue(out[1].endswith("; all matching runners offline"), out[1])
        self.assertEqual(code, kb.EXIT_NORUNNER)

    def test_a_layer_keeps_the_error_reason_in_its_own_module(self):
        class Layer:
            last_error = ""

        def fetch(path):
            Layer.last_error = "expired token"
        out = []
        self.assertEqual(kb.sweep([R], fetch=fetch, now=lambda: NOW, out=out.append, state=Layer), 3)
        self.assertIn("runs not read (expired token)", out[0])
        self.assertIsNone(kb.api("x", run=lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError("gh")), state=Layer))
        self.assertIn("FileNotFoundError", Layer.last_error)


if __name__ == "__main__":
    unittest.main()
