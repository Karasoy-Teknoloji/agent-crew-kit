"""The thin layers over tools/kit_core: a copy install brings every module, above the file that imports it, and a removal takes them away again.
What the modules themselves do is tested in tools/kit_core/tests.
Run: python3 -I -m unittest discover -s plugins/quota-pace/tests -p 'test_core_layers.py'"""
import ast
import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

PLUG = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path[:0] = [PLUG, os.path.join(PLUG, "bin"), os.path.join(PLUG, "tests")]
from copy_install import copy_bin  # noqa: E402
import cost  # noqa: E402
import cost_core as CC  # noqa: E402
import cost_efficiency as CE  # noqa: E402
import cost_fx as FX  # noqa: E402
import cost_incremental as CI  # noqa: E402
import cost_parse as CP  # noqa: E402
import cost_ratio as CR  # noqa: E402
import cost_share as CS  # noqa: E402
import install_common  # noqa: E402
import last_window as LW  # noqa: E402
import pace_forecast as PF  # noqa: E402


def core_imports(path):
    """Names of the kit_core modules a file imports."""
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom) and n.module == "kit_core":
            out |= {a.name for a in n.names}
        elif isinstance(n, ast.ImportFrom) and (n.module or "").startswith("kit_core."):
            out.add(n.module.split(".")[1])
    return out


def own_imports(path):
    """Names of the modules of this repo (plugins/quota-pace/bin, tools) a file imports, also inside a function."""
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    names = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    names |= {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module and not n.level}
    return {n for n in names if any(os.path.isfile(os.path.join(d, n + ".py")) for d in (os.path.join(PLUG, "bin"), os.path.join(PLUG, "..", "..", "tools")))}


class CopyInstall(unittest.TestCase):
    def copy(self):
        """The bin folder of a copy install, from the installer's own lists, in a scratch home."""
        root = tempfile.mkdtemp(prefix="core-copy-")
        self.addCleanup(shutil.rmtree, root, True)
        claude = os.path.join(root, ".claude")
        copy_bin(claude)
        return claude

    def run_copy(self, claude, *args):
        home = os.path.dirname(claude)
        env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_CONFIG_DIR", "COST_PRICES", "PACE_TARGET_HOURS", "PACE_TARGET_PERCENT")}
        r = subprocess.run([sys.executable, *args], capture_output=True, text=True, encoding="utf-8", cwd=home, timeout=60,
                           env={**env, "HOME": home, "USERPROFILE": home})
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        return r.stdout

    def test_a_copied_layer_takes_the_copied_modules(self):
        claude = self.copy()
        folder = os.path.join(claude, "bin")
        for name in sorted(n for n in os.listdir(folder) if n.endswith(".py") and core_imports(os.path.join(folder, n))):
            code = ("import sys; sys.path.insert(0, %r); import %s\n"
                    "print(*(m.__file__ for n, m in sys.modules.items() if n.startswith('kit_core.')), sep='\\n')" % (folder, name[:-3]))
            for flag in ("-I", "-E"):
                with self.subTest(file=name, flag=flag):
                    found = self.run_copy(claude, flag, "-c", code).split("\n")[:-1]
                    self.assertTrue(found)
                    self.assertEqual([p for p in found if not os.path.samefile(os.path.dirname(p), os.path.join(folder, "kit_core"))], [])

    def test_the_copied_forecast_runs(self):
        claude = self.copy()
        now = int(time.time())
        PF._write_pace(claude, 40.0, 10.0, now + 3 * 86400, now)
        d = json.loads(self.run_copy(claude, os.path.join(claude, "bin", "pace_forecast.py"), "--print"))
        self.assertEqual((d["week_used"], d["rate"], d["rate_source"], d["target_hours"]), (40.0, 2.0, "default", 5.0))

    def test_a_core_module_is_written_above_the_file_that_imports_it(self):
        lists = {"--free": install_common.FILES, "default": install_common.FILES + install_common.COST_FILES,
                 "--last-window": install_common.FILES + install_common.COST_FILES + install_common.LAST_WINDOW_FILES}
        for option, files in lists.items():
            for platform in ("win", "posix"):
                written = []
                for src, dst, plat in files:
                    if plat not in (platform, "both"):
                        continue
                    if dst.endswith(".py"):
                        for name in core_imports(os.path.join(PLUG, src)):
                            with self.subTest(option=option, platform=platform, file=dst, module=name):
                                self.assertIn("bin/kit_core/__init__.py", written)
                                self.assertIn("bin/kit_core/%s.py" % name, written)
                    written.append(dst)

    def test_a_copy_install_has_every_module_its_scripts_import(self):
        cost = install_common.FILES + install_common.COST_FILES
        for option, files in (("default", cost), ("--last-window", cost + install_common.LAST_WINDOW_FILES)):
            written = {os.path.basename(dst)[:-3] for _, dst, _ in files if dst.startswith("bin/") and dst.endswith(".py")}
            for src, dst, _ in files:
                if dst.startswith("bin/") and dst.endswith(".py"):
                    with self.subTest(option=option, file=dst):
                        self.assertEqual(own_imports(os.path.join(PLUG, src)) - written, set())

    def test_every_installed_core_module_is_imported_by_an_installed_file(self):
        files = install_common.FILES + install_common.COST_FILES + install_common.LAST_WINDOW_FILES
        used = set().union(*(core_imports(os.path.join(PLUG, src)) for src, dst, _ in files if dst.endswith(".py")))
        self.assertEqual({os.path.basename(dst)[:-3] for _, dst, _ in files if "/kit_core/" in dst}, used | {"__init__"})

    def test_the_update_watch_names_the_installed_core_files(self):
        sys.path.insert(0, os.path.join(PLUG, "..", "..", "tools"))
        self.addCleanup(sys.path.pop, 0)
        import rules_watch
        files = install_common.FILES + install_common.COST_FILES + install_common.LAST_WINDOW_FILES
        used = {os.path.basename(dst) for _, dst, _ in files if "/kit_core/" in dst} | {n + ".py" for n in core_imports(os.path.join(PLUG, "install_common.py"))}
        self.assertEqual(sorted(rules_watch.CORE_FILES), sorted("tools/kit_core/" + n for n in used))

    def test_removal_deletes_the_folder_but_never_a_file_of_the_user(self):
        root = tempfile.mkdtemp(prefix="core-folder-")
        self.addCleanup(shutil.rmtree, root, True)
        folder = Path(root) / "bin" / "kit_core"
        (folder / "__pycache__").mkdir(parents=True)
        (folder / "__pycache__" / "line_wrap.cpython-312.pyc").write_bytes(b"")
        install_common.clean_core_folder(Path(root), "[-WhatIf] ")
        self.assertTrue((folder / "__pycache__" / "line_wrap.cpython-312.pyc").is_file())
        (folder / "own.txt").write_bytes(b"")
        install_common.clean_core_folder(Path(root), "")
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["own.txt"])
        (folder / "own.txt").unlink()
        install_common.clean_core_folder(Path(root), "")
        self.assertFalse(folder.exists())


class ForecastValues(unittest.TestCase):
    """The names and values of the plugin reach kit_core/pace_math.py."""

    def test_mode_names(self):
        self.assertEqual([PF.decide_mode(None, p, p)[0] for p in (50, 90, 130)], ["PLENTY", "NORMAL", "TIGHT"])
        self.assertEqual(PF.decide_mode("PLENTY", 82.0, 90.0), ("PLENTY", "PLENTY held: p50 82.0<85, p90 90.0<105"))

    def test_day_names_and_units_of_the_idle_label(self):
        now = time.mktime((2027, 1, 3, 19, 0, 0, 0, 0, -1))                   # a Sunday
        for day, name in enumerate(("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"), 1):
            runout = now + day * 86400
            f = PF.runout_fields(runout, runout + 5400, PF.to_local(now))
            self.assertEqual((f["runout_label"], f["idle_label"]), (name + " 19:00", "1h30m"))

    def test_the_plan_reaches_the_forecast_by_weekday(self):
        self.assertEqual(PF.plan_hours({"hours_per_weekday": {"sun": 0, "mon": "x", "Sunday": 3}, "weekday_prior": {"sat": 0.3, "tue": None},
                                        "dates": {"2027-01-03": "2"}}),
                         {"dates": {"2027-01-03": 2.0}, "weekday_hours": {0: 6.0, 6: 0.0}, "weekday_prior": {1: 1.0, 5: 0.3}})
        self.assertEqual(PF.plan_hours({"dates": [1]}), {"dates": {}, "weekday_hours": {}, "weekday_prior": {}})

    def test_the_built_in_selftest_passes(self):
        keep = {k: v for k, v in os.environ.items() if k not in ("PACE_TARGET_HOURS", "PACE_TARGET_PERCENT")}
        with mock.patch.dict(os.environ, keep, clear=True), mock.patch("builtins.print") as out:
            self.assertTrue(PF.run_selftest(), out.call_args_list)


class InputValues(unittest.TestCase):
    """The paths, variables and defaults of the plugin reach kit_core/pace_inputs.py."""

    def setUp(self):
        self.base = tempfile.mkdtemp(prefix="core-inputs-")
        self.addCleanup(shutil.rmtree, self.base, True)
        keep = {k: v for k, v in os.environ.items() if k not in ("PACE_TARGET_HOURS", "PACE_TARGET_PERCENT")}
        p = mock.patch.dict(os.environ, keep, clear=True)
        p.start()
        self.addCleanup(p.stop)

    def write(self, name, text):
        path = os.path.join(self.base, *name.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def test_the_defaults_and_limits_of_the_targets(self):
        self.assertEqual([PF.target_hours_setting(p) for p in ({}, {"target_hours": 80}, {"target_hours": 200, "max_target_hours": 500})], [5.0, 72.0, 96.0])
        self.assertEqual([PF.target_percent_setting(p) for p in ({}, {"target_percent": 1}, {"target_percent": 200})],
                         [(100.0, False), (50.0, True), (100.0, True)])

    def test_the_variables_come_before_the_plan(self):
        os.environ.update({"PACE_TARGET_HOURS": "3", "PACE_TARGET_PERCENT": "80"})
        self.assertEqual((PF.target_hours_setting({"target_hours": 4}), PF.target_percent_setting({"target_percent": 90})), (3.0, (80.0, True)))

    def test_the_files_of_the_claude_folder(self):
        now = 1_800_000_000
        self.write("pace-history.csv", "ts,week_used,five_hour_used,week_resets_at,five_hour_resets_at,host\n%d,10,,%d,,h\n" % (now - 9000, now + 86400))
        self.write("pace-plan.json", '{"target_hours": 2}')
        self.write("pace.json", '{"week_used": 12, "week_resets_at": %d}' % (now + 86400))
        self.write("pace-activity-peer.json", '{"bins": [%d], "weeks": {"%d": 70}}' % (now // 600, now - 6 * 86400))
        log = self.write("projects/p/s.jsonl", '{"type": "assistant", "timestamp": "2027-01-15T07:00:00Z", "message": {"usage": {}}}\n')
        d = PF.compute_forecast(self.base, now=now)
        self.assertEqual((d["week_used"], d["target_hours"], d["data"]["history_rows"], d["data"]["peer_only_bins"], d["data"]["last_week_used"]), (12.0, 2.0, 1, 1, 70.0))
        with open(os.path.join(self.base, "pace-activity.json"), encoding="utf-8") as f:
            index = json.load(f)
        self.assertEqual((list(index["files"]), index["bins"]), ([log], [1_799_996_400 // 600]))
        self.assertEqual(PF.lock_path(self.base), os.path.join(self.base, "pace-forecast.lock"))

    def test_the_lock_is_gone_after_a_failed_run_too(self):
        home = os.path.join(self.base, ".claude")
        os.makedirs(home)
        with mock.patch.dict(os.environ, {"HOME": self.base, "USERPROFILE": self.base}), mock.patch.object(PF, "compute_forecast", side_effect=ValueError):
            with self.assertRaises(SystemExit):
                PF.main([])
        self.assertEqual(os.listdir(home), ["pace-forecast.log"])


class RateValues(unittest.TestCase):
    """The cache path, its field names and the user agent of the plugin reach kit_core/fx.py."""
    XML = '<Tarih_Date Tarih="02.01.2027"><Currency CurrencyCode="USD"><ForexSelling>%s</ForexSelling></Currency></Tarih_Date>'

    def setUp(self):
        root = tempfile.mkdtemp(prefix="core-fx-")
        self.addCleanup(shutil.rmtree, root, True)
        self.file = os.path.join(root, "cost", "fx.json")
        p = mock.patch.object(FX, "FILE", self.file)
        p.start()
        self.addCleanup(p.stop)

    def test_the_cache_file_keeps_its_fields(self):
        FX.refresh(now=1_800_000_000, fetch=lambda: self.XML % "43.5")
        with open(self.file, encoding="utf-8") as f:
            self.assertEqual(f.read(), '{"tried":1800000000,"rate":43.5,"date":"2027-01-02","t":1800000000}')
        for age, fetched in (({"rate": 40.0, "t": 1_800_000_000, "tried": 0}, False), ({"rate": 40.0, "t": 0, "tried": 1_800_000_000}, False),
                             ({"rate": 40.0, "t": 0, "tried": 0}, True)):
            with self.subTest(cache=age):
                with open(self.file, "w", encoding="utf-8") as f:
                    json.dump(age, f)
                self.assertEqual(FX.refresh(now=1_800_000_060, fetch=lambda: self.XML % "44")["rate"], 44.0 if fetched else 40.0)

    def test_the_default_download_names_this_tool(self):
        with mock.patch("urllib.request.urlopen", side_effect=OSError) as get:
            self.assertNotIn("rate", FX.refresh(now=1_800_000_000))
        self.assertEqual(get.call_args.args[0].get_header("User-agent"), "cost/1")

    def test_the_path(self):
        code = "import sys; sys.path.insert(0, %r); import cost_fx; print(cost_fx.FILE)" % os.path.join(PLUG, "bin")
        r = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, env={**os.environ, "CLAUDE_CONFIG_DIR": "cfg"}, timeout=60)
        self.assertEqual(r.stdout.strip(), os.path.join("cfg", "cost", "fx.json"), r.stderr)


class TailValues(unittest.TestCase):
    """The folder, field names and version of the plugin's state files reach kit_core/cost_tail.py."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="core-tail-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.file = os.path.join(self.root, "t.jsonl")
        price = CP.Price({"models": {"m": {"in": 1.0, "out": 1e6, "read": 1.0}}})
        for name, value in (("DIR", os.path.join(self.root, "agent")), ("_price", price)):
            p = mock.patch.object(CI, name, value)
            p.start()
            self.addCleanup(p.stop)
        rows = [{"type": "assistant", "effort": "high", "message": {"id": k, "model": "m", "usage": {"output_tokens": n}}} for k, n in (("a", 2), ("b", 3))]
        with open(self.file, "w", encoding="utf-8") as f:
            f.write("".join(json.dumps(x) + "\n" for x in (rows[0], {"type": "user", "message": {"content": "go"}}, rows[1])))

    def test_the_state_files_keep_their_names_and_fields(self):
        self.assertEqual((CI.total(self.file, "one"), CI.turn_total(self.file, "one")), (5.0, 3.0))
        self.assertEqual(sorted(os.listdir(CI.DIR)), ["main-one.json", "one.json"])
        with open(os.path.join(CI.DIR, "main-one.json"), encoding="utf-8") as f:
            self.assertEqual(f.read(), '{"v":2,"off":%d,"usd":2.0,"open":{"ts":0.0,"model":"m","k":"%s","in":0,"out":3,"cr":0,"_cc":0,"_w1":0,"_w5":0,"adv":[]},'
                                       '"closed":["%s"],"unpriced":0,"turn0":2.0}' % (os.path.getsize(self.file), CP.key_summary("b"), CP.key_summary("a")))

    def test_a_state_on_disk_is_read_on(self):
        os.makedirs(CI.DIR)
        with open(CI._status_path("one"), "w", encoding="utf-8") as f:
            json.dump({"v": 2, "off": os.path.getsize(self.file), "usd": 40.0, "open": None, "closed": [], "unpriced": 0, "turn0": 30.0}, f)
        self.assertEqual(CI.total(self.file, "one"), 40.0)

    def test_the_folder(self):
        code = "import sys; sys.path.insert(0, %r); import cost_incremental as c; print(c.DIR)" % os.path.join(PLUG, "bin")
        r = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, env={**os.environ, "CLAUDE_CONFIG_DIR": "cfg"}, timeout=60)
        self.assertEqual(r.stdout.strip(), os.path.join("cfg", "cost", "agent"), r.stderr)


class CostValues(unittest.TestCase):
    """The paths, key names and texts of the plugin reach kit_core/usage_price.py and transcripts.py, and their effort field stays out."""
    FIELDS = ["ts", "model", "k", "in", "out", "cr", "_cc", "_w1", "_w5", "adv"]

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="core-cost-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.package, self.override = os.path.join(self.root, "package.json"), os.path.join(self.root, "local.json")
        for name, value in (("PRICE_PACKAGE", self.package), ("PRICE_LOCAL", self.override)):
            p = mock.patch.object(CP, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.dict(os.environ)
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop("COST_PRICES", None)

    def write(self, path, d):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(d, f)
        return path

    def test_the_key_names_of_the_price_files(self):
        tier = {"in": 1.0, "out": 1.0, "read": 1.0, "long_prompt_threshold": 10, "long_prompt_multiplier": 5}
        self.write(self.package, {"models": {"a": {"in": 9.0, "out": 9.0, "read": 9.0}, "b": tier}, "writing_multiplier": {"5m": 2, "1h": 3}})
        self.write(self.override, {"models": {"a": tier}, "writing_multiplier": {"1h": 4}})
        d = CP.load_price()
        self.assertEqual(d, {"models": {"a": tier, "b": tier}, "writing_multiplier": {"5m": 2, "1h": 4}, "local_file": self.override})
        r = {"model": "a-1", "in": 10, "out": 0, "cr": 0, "cw5": 10, "cw1h": 10}
        self.assertAlmostEqual(CP.request_cost(CP.Price(d), r)[0], (10 + 10 * 2 + 10 * 4) / 1e6 * 5)

    def test_the_variable_and_the_error_texts(self):
        with self.assertRaisesRegex(CP.PriceError, "^Could not read the price table: .*package.json "):
            CP.load_price()
        self.write(self.package, {"models": {}})
        os.environ["COST_PRICES"] = self.write(os.path.join(self.root, "env.json"), [])
        with self.assertRaises(CP.PriceError) as e:
            CP.load_price()
        self.assertEqual(str(e.exception), "Invalid local price file: %s (root is not an object)" % os.environ["COST_PRICES"])

    def test_an_open_response_has_the_fields_of_the_state_files(self):
        self.assertEqual(list(CP.new_request(0.0, "m", "k")), self.FIELDS)

    def test_the_transcripts_of_the_projects_folder(self):
        agents = os.path.join(self.root, "projects", "p", "s", "subagents")
        os.makedirs(agents)
        row = {"type": "assistant", "effort": "high", "timestamp": "2027-01-02T00:00:00Z", "message": {"id": "a", "model": "m", "usage": {"input_tokens": 3}}}
        main, agent = self.write(os.path.join(self.root, "projects", "p", "s.jsonl"), row), self.write(os.path.join(agents, "agent-1.jsonl"), row)
        with mock.patch.object(CP, "PROJ", os.path.join(self.root, "projects")):
            self.assertEqual(sorted(CP.list_files()), [("agent", agent, "p", "s"), ("main", main, "p", "s")])
        reqs = CP.parse(main)["reqs"]
        self.assertEqual([list(r) for r in reqs], [["ts", "model", "k", "in", "out", "cr", "adv", "cw5", "cw1h"]])
        self.assertEqual(CP.parse(main, {reqs[0]["k"]})["reqs"], [])

    def test_the_default_paths(self):
        code = "import sys; sys.path.insert(0, %r); import cost_parse as c; print(c.PRICE_LOCAL, c.PROJ)" % os.path.join(PLUG, "bin")
        r = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, env={**os.environ, "CLAUDE_CONFIG_DIR": "cfg"}, timeout=60)
        self.assertEqual(r.stdout.split(), [os.path.join("cfg", "cost", "prices.json"), os.path.join("cfg", "projects")], r.stderr)

    def test_the_parser_version_is_that_of_the_caches_on_disk(self):
        self.assertEqual(CP.VERSION, 2)


class CoreValues(unittest.TestCase):
    """The names, words, versions and paths of the plugin reach kit_core/cost_scan.py, cost_records.py and cost_views.py. Files with them are on
    disk: the texts below are those of version 2 of the records and version 6 of the cache, and a changed name would lose the history."""
    NOW = 1_800_000_000   # 2027-01-15 08:00 UTC
    RESULT = {
        "cache": [
            {
                "key": "6|bd8834ac66ce45572319dac094f81618|ao2",
                "files": {
                    "p/s1/subagents/agent-1.jsonl": {
                        "main": False, "proj": "p", "sid": "s1", "type": "unknown", "first": "2027-01-15",
                        "day": {"2027-01-15": {"model": {"claude-a-1": [1, 4, 0, 0, 0, 0, 4.0]}, "adv": {}}}, "hour": {"499998": [{"claude-a-1": 4.0}, 0.0]},
                        "min": {"29999880": 4.0}, "unpriced": 0, "hx": "", "t0": 1799992800.0, "t1": 1799992800.0, "fork": False, "ids": ["44f258323334"],
                    },
                    "p/s1.jsonl": {
                        "main": True, "proj": "p", "sid": "s1", "type": "", "first": "2027-01-13",
                        "day": {
                            "2027-01-15": {"model": {"claude-a-1": [1, 2, 0, 0, 0, 0, 2.0]}, "adv": {"claude-a-2": [1, 3.0, 3, 0, 0, 0, 0]}},
                            "2027-01-13": {"model": {"other": [1, 5, 0, 0, 0, 0, 0.0]}, "adv": {}},
                        },
                        "hour": {"499999": [{"claude-a-1": 2.0, "claude-a-2": 3.0}, 3.0], "499951": [{}, 0.0]}, "min": {"29999940": 5.0}, "unpriced": 5, "hx": "",
                        "t0": 1799823600.0, "t1": 1799996400.0, "fork": False, "ids": ["923192dea76b", "d588d51b6c2c"],
                    },
                },
            },
        ],
        "daily": [
            {
                "n": 1, "in": 5, "v": 2, "day": "2027-01-13", "main": {"n": 1, "in": 5}, "model": {"other": {"n": 1, "in": 5}}, "type": {"main": {"n": 1, "in": 5}},
                "project": {"p": {"n": 1, "in": 5}}, "unpriced": 5,
            },
            {
                "usd": 9.0, "n": 2, "in": 6, "v": 2, "day": "2027-01-15", "adv": {"usd": 3.0, "n": 1}, "main": {"usd": 5.0, "n": 1, "in": 2},
                "sub": {"usd": 4.0, "n": 1, "in": 4}, "model": {"claude-a-1": {"usd": 6.0, "n": 2, "in": 6}, "claude-a-2": {"usd": 3.0, "in": 3}},
                "type": {"unknown": {"usd": 4.0, "n": 1, "in": 4, "runs": 1}, "main": {"usd": 5.0, "n": 1, "in": 2}}, "project": {"p": {"usd": 9.0, "n": 2, "in": 6}},
                "session": {"s1": 9.0}, "agent_runs": 1,
            },
        ],
        "hourly": [
            {"model": {}, "h": 499951, "hour": "2027-01-13T10"}, {"usd": 4.0, "sub": 4.0, "model": {"claude-a-1": 4.0}, "h": 499998, "hour": "2027-01-15T09"},
            {"usd": 5.0, "main": 5.0, "adv": 3.0, "model": {"claude-a-1": 2.0, "claude-a-2": 3.0}, "h": 499999, "hour": "2027-01-15T10"},
        ],
        "status": [{"t": 1800000000, "days": {"2027-01-15": 9.0, "2027-01-13": 0.0}, "e": 499951, "hour": {"499998": 4.0, "499999": 5.0}}],
        "views": {
            "created": "2027-01-15T11:00:00+03:00", "time_zone": "Europe/Istanbul", "today": "2027-01-15",
            "note": "API list-price equivalent (USD), not a subscription bill. Advisor calls included. No prompt or title text.",
            "scope": {"first_day": "2027-01-13", "last_day": "2027-01-15", "active_days": 2}, "top_sessions": [{"id": "s1", "date": "2027-01-15", "usd": 9.0}],
            "day": {
                "period": "day",
                "lines": [
                    {
                        "key": "2027-01-13", "label": "13.01 Wed", "start": "2027-01-13", "end": "2027-01-13", "active_days": 1, "partial": False, "usd": 0.0,
                        "usd_day": 0.0, "request": 1, "tok": {"in": 5, "out": 0, "cr": 0, "cw5": 0, "cw1h": 0}, "hit": 0.0, "session_count": 0, "agent_runs": 0,
                        "advisor": {"usd": 0.0, "n": 0}, "main": {"usd": 0.0, "n": 1}, "sub": {"usd": 0.0, "n": 0},
                        "model": {"other": {"usd": 0.0, "n": 1, "in": 5, "out": 0, "cr": 0, "cw5": 0, "cw1h": 0, "hit": 0.0}}, "project": {"p": {"usd": 0.0, "n": 1}},
                        "top_sessions": [], "unpriced_token": 5, "type": {"main": {"usd": 0.0, "n": 1}},
                    },
                    {
                        "key": "2027-01-15", "label": "15.01 Fri", "start": "2027-01-15", "end": "2027-01-15", "active_days": 1, "partial": True, "usd": 9.0,
                        "usd_day": 9.0, "request": 2, "tok": {"in": 6, "out": 0, "cr": 0, "cw5": 0, "cw1h": 0}, "hit": 0.0, "session_count": 1, "agent_runs": 1,
                        "advisor": {"usd": 3.0, "n": 1}, "main": {"usd": 5.0, "n": 1}, "sub": {"usd": 4.0, "n": 1},
                        "model": {
                            "claude-a-1": {"usd": 6.0, "n": 2, "in": 6, "out": 0, "cr": 0, "cw5": 0, "cw1h": 0, "hit": 0.0},
                            "claude-a-2": {"usd": 3.0, "n": 0, "in": 3, "out": 0, "cr": 0, "cw5": 0, "cw1h": 0, "hit": 0.0},
                        },
                        "project": {"p": {"usd": 9.0, "n": 2}}, "top_sessions": [{"id": "s1", "date": "2027-01-15", "usd": 9.0}],
                        "type": {"main": {"usd": 5.0, "n": 1}, "unknown": {"usd": 4.0, "n": 1, "runs": 1}},
                    },
                ],
                "summary": {
                    "period_count": 2, "full_period_count": 1, "no_full_period": False, "total_usd": 9.0, "active_days": 2, "avg_active_day_usd": 4.5,
                    "avg_period_usd": 0.0, "avg_period_note": "today excluded", "busiest": {"label": "13.01 Wed", "usd": 0.0},
                    "cheapest": {"label": "13.01 Wed", "usd": 0.0}, "cheapest_note": "today excluded", "pool_count": 1,
                },
            },
            "week": {
                "period": "week",
                "lines": [
                    {
                        "key": "2027-W02", "label": "2027-W02 (11.01–17.01)", "start": "2027-01-11", "end": "2027-01-17", "active_days": 2, "partial": True,
                        "usd": 9.0, "usd_day": 4.5, "request": 3, "tok": {"in": 11, "out": 0, "cr": 0, "cw5": 0, "cw1h": 0}, "hit": 0.0, "session_count": 1,
                        "agent_runs": 1, "advisor": {"usd": 3.0, "n": 1}, "main": {"usd": 5.0, "n": 2}, "sub": {"usd": 4.0, "n": 1},
                        "model": {
                            "claude-a-1": {"usd": 6.0, "n": 2, "in": 6, "out": 0, "cr": 0, "cw5": 0, "cw1h": 0, "hit": 0.0},
                            "claude-a-2": {"usd": 3.0, "n": 0, "in": 3, "out": 0, "cr": 0, "cw5": 0, "cw1h": 0, "hit": 0.0},
                            "other": {"usd": 0.0, "n": 1, "in": 5, "out": 0, "cr": 0, "cw5": 0, "cw1h": 0, "hit": 0.0},
                        },
                        "project": {"p": {"usd": 9.0, "n": 3}}, "top_sessions": [{"id": "s1", "date": "2027-01-15", "usd": 9.0}], "unpriced_token": 5,
                        "type": {"main": {"usd": 5.0, "n": 2}, "unknown": {"usd": 4.0, "n": 1, "runs": 1}},
                    },
                ],
                "summary": {
                    "period_count": 1, "full_period_count": 0, "no_full_period": True, "total_usd": 9.0, "active_days": 2, "avg_active_day_usd": 4.5,
                    "avg_period_usd": 9.0, "avg_period_note": "no full period, partial periods included", "busiest": {"label": "2027-W02 (11.01–17.01)", "usd": 9.0},
                    "cheapest": {"label": "2027-W02 (11.01–17.01)", "usd": 9.0}, "cheapest_note": "no full period, partial periods included", "pool_count": 1,
                },
            },
        },
        "window": {
            "label": "7d", "days": 7, "usd": 9.0, "main": {"usd": 5.0}, "sub": {"usd": 4.0}, "advisor": {"usd": 3.0, "n": 0},
            "model": {"claude-a-1": {"usd": 6.0}, "claude-a-2": {"usd": 3.0}}, "hour_count": 3, "completed_usd": 0.0,
        },
    }

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="core-cost-core-")
        self.addCleanup(shutil.rmtree, self.root, True)
        now = self.NOW

        class Fixed(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls.fromtimestamp(now, tz)
        price = os.path.join(self.root, "price.json")
        with open(price, "w", encoding="utf-8") as f:
            json.dump({"models": {"claude-a": {"in": 1e6, "out": 0, "read": 0}}}, f)
        out = os.path.join(self.root, "cost")
        zone = datetime.timezone(datetime.timedelta(hours=3))   # the texts below are in this zone; another test file of the same process may have set $COST_TZ before the import
        for p in [mock.patch.object(CP, "PROJ", os.path.join(self.root, "projects")), mock.patch.object(CP, "PRICE_PACKAGE", price), mock.patch.object(CP, "PRICE_LOCAL", price + "x"),
                  mock.patch("time.time", return_value=now), mock.patch("datetime.datetime", Fixed), mock.patch.dict(os.environ),
                  mock.patch.object(CC, "TZ", zone), mock.patch.object(CC, "TZ_NAME", "Europe/Istanbul"), mock.patch.object(CC, "local_day", CC.cost_scan.day_of(zone))] + [
                      mock.patch.object(CC, n, os.path.join(out, f)) for n, f in (("DAILY", "daily"), ("HOURLY", "hourly"), ("CACHE", "cache"), ("STATUS", "status"))]:
            p.start()
            self.addCleanup(p.stop)
        os.environ.pop("COST_PRICES", None)

    def transcript(self, name, *responses):
        path = os.path.join(self.root, "projects", *name.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            for key, at, model, usd, *advisor in responses:
                usage = {"input_tokens": usd, "iterations": [{"type": "advisor_message", "model": m, "input_tokens": n} for m, n in advisor]}
                f.write(json.dumps({"type": "assistant", "timestamp": at, "effort": "high", "message": {"id": key, "model": model, "usage": usage}}) + "\n")

    def written(self, *names):
        got = {}
        for name in names:
            with open(os.path.join(self.root, "cost", name), encoding="utf-8") as f:
                got[name] = [json.loads(x) for x in f]
        return got

    def test_the_files_and_the_views(self):
        self.transcript("p/s1.jsonl", ("k1", "2027-01-15T07:00:00Z", "claude-a-1", 2, ("claude-a-2", 3)), ("k2", "2027-01-13T07:00:00Z", "other", 5))
        self.transcript("p/s1/subagents/agent-1.jsonl", ("k3", "2027-01-15T06:00:00Z", "claude-a-1", 4))
        with mock.patch("builtins.print"):
            self.assertEqual((CC.save(), CC.save()), (0, 0))
        self.assertEqual(sorted(os.listdir(os.path.join(self.root, "cost"))), ["cache", "daily", "daily.backup", "hourly", "status"])
        got = self.written("cache", "daily", "hourly", "status")
        for F in got["cache"][0]["files"].values():
            self.assertEqual(len(F.pop("signature")), 2)
        got["cache"][0]["files"] = {k.replace(os.sep, "/"): v for k, v in got["cache"][0]["files"].items()}
        V = CC.every_data(CC.daily_read(), CC.today_str())
        got["views"] = {k: V[k] for k in V if k not in ("month", "year")}
        got["window"] = CC.compute_window(CC.daily_read(), CC.read_hourly())[1]
        self.maxDiff = None
        for part, want in self.RESULT.items():
            with self.subTest(part=part):
                self.assertEqual(json.dumps(got[part]), json.dumps(want))      # the order of the fields too

    def test_the_default_time_zone(self):
        code = "import sys; sys.path.insert(0, %r); import cost_core as c; print(c.TZ_NAME)" % os.path.join(PLUG, "bin")
        env = {k: v for k, v in os.environ.items() if k != "COST_TZ"}
        r = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(r.stdout.strip(), "Europe/Istanbul", r.stderr)

    def test_the_words_of_the_views(self):
        days = {"2027-01-%02d" % d: {"usd": 1.0, "n": 1} for d in range(4, 16)}
        V = CC.every_data(days, "2027-01-15")
        self.assertEqual([line["label"][-3:] for line in V["day"]["lines"][:7]], ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"])
        self.assertEqual([V[p]["summary"]["avg_period_note"] for p in ("day", "week", "month", "year")],
                         ["today excluded", "full periods only", "no full period, partial periods included", "no full period, partial periods included"])
        self.assertEqual(CC.every_data({"2027-01-15": {"usd": 1.0}}, "2027-01-15")["day"]["summary"]["avg_period_note"], "today only")

    def test_a_cache_on_disk_is_not_read_again(self):
        self.transcript("p/s1.jsonl", ("k1", "2027-01-15T07:00:00Z", "claude-a-1", 2))
        CC.scan()
        self.assertEqual(CC.scan.processed, 1)
        cache = self.written("cache")["cache"][0]
        self.assertRegex(cache["key"], r"^6\|[0-9a-f]{32}\|ao2$")
        CC.scan()
        self.assertEqual(CC.scan.processed, 0)

    def test_an_old_row_is_replaced_and_hours_are_kept_45_days(self):
        self.assertEqual(CC.merge({"a": {"v": 1, "usd": 9}, "b": {"v": 2, "usd": 9}}, {"a": {"usd": 1}, "b": {"usd": 1}}, "c")[0], {"a": {"usd": 1}, "b": {"v": 2, "usd": 9}})
        self.assertEqual(sorted(CC.merge_hourly({h: {"usd": 1} for h in (9_999 - 45 * 24, 10_000 - 45 * 24)}, {}, 10_000)), [10_000 - 45 * 24])
        self.transcript("p/s1.jsonl")
        self.assertEqual(CC.missing_days({"a": {"session": {"s1": 1}}, "b": {"session": {"s2": 1}}}), {"b"})

    def test_the_warnings(self):
        seen = []
        with mock.patch.object(CC.cost_scan, "warn", lambda text, logger: seen.append((text, logger))):
            CC._warning("x")
            os.makedirs(CC.CACHE)
            self.transcript("p/s1.jsonl", ("k1", "2027-01-15T07:00:00Z", "claude-a-1", 2))
            CC.scan()
        self.assertEqual((seen[0], seen[1][0][:28], len(seen)), (("x", "cost"), "could not write the cache: [", 2))


class RatioValues(unittest.TestCase):
    """The paths, field names and words of the plugin's ratio.json reach kit_core/cost_ratio.py. The file is on disk and cost.py and the agent rows read it."""
    NOW = 1_800_000_000

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="core-ratio-")
        self.addCleanup(shutil.rmtree, self.root, True)
        at = [self.NOW - 3600 * (5 - i) for i in range(6)]
        self.history = "".join("%d,%d,,%d\n" % (t, 4 * i, self.NOW + 86400) for i, t in enumerate(at))
        self.files = {"p/a.jsonl": {"min": {str(t // 60): 8.0 for t in at[1:]}}}
        for p in [mock.patch.object(CR, n, os.path.join(self.root, *f)) for n, f in (("CLAUDE", ()), ("HISTORY", ("h.csv",)), ("RATIO", ("cost", "r.json")))] + [
                mock.patch.object(CR, "_keychain_tier", return_value=""), mock.patch.dict(os.environ, {"HOME": self.root, "USERPROFILE": self.root})]:
            p.start()
            self.addCleanup(p.stop)
        os.environ.pop("CLAUDE_SHARED_PLAN", None)

    def refreshed(self):
        CR.refresh(self.files, self.NOW)
        with open(CR.RATIO, encoding="utf-8") as f:
            return f.read()

    def test_the_result_file_keeps_its_fields(self):
        self.assertEqual(self.refreshed(), '{"t":1800000000,"missing":"data"}')
        with open(CR.HISTORY, "w", encoding="utf-8") as f:
            f.write(self.history)
        numbers = '"usd_per_pct":2.0,"n":4,"dropped":0,"step":4,"median":2.0,"window_days":7'
        self.assertEqual(self.refreshed(), '{"t":1800000000,"missing":"plan",%s}' % numbers)
        os.environ["CLAUDE_SHARED_PLAN"] = "200"
        self.assertEqual(json.loads(self.refreshed()), {**json.loads("{%s}" % numbers), "t": self.NOW, "plan": 200.0, "week_usd": 200 * 12 / 52,
                                                        "coefficient": 200 * 12 / 52 / 200})
        with open(os.path.join(self.root, "pace-plan.json"), "w", encoding="utf-8") as f:
            f.write('{"plan_usd_monthly": 260}')
        self.assertEqual(self.refreshed(), '{%s,"t":1800000000,"plan":260.0,"week_usd":60.0,"coefficient":0.3}' % numbers)
        self.assertEqual((CR.read_coefficient(self.NOW + 3 * 86400), CR.read_coefficient(self.NOW + 3 * 86400 + 1)), (0.3, None))

    def test_the_paths(self):
        code = "import sys; sys.path.insert(0, %r); import cost_ratio as c; print(c.RATIO, c.HISTORY)" % os.path.join(PLUG, "bin")
        r = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, env={**os.environ, "CLAUDE_CONFIG_DIR": "cfg"}, timeout=60)
        self.assertEqual(r.stdout.split(), [os.path.join("cfg", "cost", "ratio.json"), os.path.join("cfg", "pace-history.csv")], r.stderr)


class EfficiencyValues(unittest.TestCase):
    """The field names, words and version of the weekly files reach kit_core/cost_efficiency.py: the files of all machines are read by all of them."""

    def test_a_summary_and_its_text(self):
        figures = {"usd_total": 2.0, "tl": 80.0, "quota_share_tl": 1.0, "week_percent": 0.5, "in": 3}
        report = {"fx_rate": 40.0, "projects": [{"project": None, "jobs": [dict(figures, session="s1")]}], "sessions": [dict(figures, session="s1"), dict(figures, session="s2")]}
        got = CE.build_summary(report, "A", "2026-11-04", 3)
        one = '{"tok": {"in": %d, "out": 0, "cr": 0, "cw5": 0, "cw1h": 0}, "usd": %s, "tl_api": %s, "tl_subscription": %s, "quota_percent": %s}'
        self.assertEqual(json.dumps(got), '{"version": 1, "person": "A", "week": "2026-W45", "start": "2026-11-02", "end": "2026-11-08", "fx_rate": 40.0, "done": 3, "total": %s, "projects": {"unknown": %s, "main-session": %s}}'
                         % (one % (9, 4.0, 160.0, 2.0, 1.0), one % (6, 2.0, 80.0, 1.0, 0.5), one % (3, 2.0, 80.0, 1.0, 0.5)))
        self.assertEqual(CE.efficiency_rank({"A": got}, "2026-11-04"), [("A", 160 / 3)])
        self.assertEqual(CE.efficiency_key({"A": got}, "2026-11-04"), [("A", 3, 0)])
        self.assertEqual(CE.project_distribution(got), "unknown 50% · main-session 50%")

    def test_the_count_comes_from_the_done_column_and_is_kept(self):
        done = {"fields": {"Status": {"options": {"Done": "x"}}}}
        board = mock.Mock(MIN_GQL=50, norm_name=str.lower)
        board.load_ids.return_value = {"boards": {"12": done, "47": done, "3": {"fields": {}}}}
        board.rates.return_value = ({"remaining": 50}, None)
        board.list_items.side_effect = lambda ids, k, status: [{"assignees": ["a"], "status_at": "2026-11-04T10:00:00Z", "url": k + status}]
        with tempfile.TemporaryDirectory() as root, mock.patch.object(CE, "_cache_path", return_value=os.path.join(root, "d.json")), \
                mock.patch.object(CE, "_tools_module", return_value=board), mock.patch.object(CE, "SEPARATE_BOARDS", ("47",)), mock.patch.object(CE, "_log") as log:
            self.assertEqual([CE.done_count("A", "2026-11-04", t) for t in (1000, 1000 + 6 * 3600 - 1)], [1, 1])
            self.assertEqual([c.args[1:] for c in board.list_items.call_args_list], [("12", "Done")])
            board.rates.return_value = ({"remaining": 49}, None)
            self.assertIsNone(CE.done_count("A", "2026-11-04", 1000 + 6 * 3600))
            self.assertEqual(log.call_args.args, ("no finished count: RuntimeError: GraphQL budget low (49)",))


class RankingValues(unittest.TestCase):
    """The field names, words, titles and number format of the daily row reach kit_core/ranking.py: the files of all machines are read by all of them."""
    NUMBERS = {"d24": 1, "d7": 20, "d30": 300, "quota": 45, "plan": 200, "week_usd": 90, "commit": 4, "add": 1500, "delete": 6, "forecast": 80}
    REST = {"date": "2026-12-20", "week": "2026-12-18", "reset": "2026-12-25 10:00", "mode": "PLENTY", "end_at": "enough", "forecast_time": "2026-12-20 09:00",
            "slack": "open", "slack_last": "2026-12-20 09:30"}
    ROW = ("| 2026-12-20 | 1 | 20 | 300 | 45 | $200 | 2026-12-18 | 90 | 1.0 | 2.0 | 3.0 | 4.0 | 5.0 | 5.0 | 4.0 | 3.0 | 2.0 | 1.0 | 4 | 1500 | 6 | 80 | "
           "2026-12-25 10:00 | PLENTY | enough | 2026-12-20 09:00 | open | 2026-12-20 09:30 |")

    FILLED = ROW

    def record(self, **more):
        fam = ("opus", "sonnet", "haiku", "fable", "other")
        return {**self.NUMBERS, **self.REST, "usd": dict(zip(fam, (1.0, 2.0, 3.0, 4.0, 5.0))), "tok": dict(zip(fam, (5.0, 4.0, 3.0, 2.0, 1.0))), **more}

    def test_a_row_keeps_its_cells_and_a_record_its_fields(self):
        self.assertEqual(CS.build_line(self.record()), self.ROW)
        got = CS.line_parse(self.ROW)
        self.assertEqual({k: got[k] for k in self.record()}, self.record())
        self.assertEqual([CS.line_parse(self.ROW.replace("| open |", "| %s |" % w))["slack"] for w in ['open', 'error', 'closed', 'missing'] + ["x"]], ['open', 'error', 'closed', 'missing'] + [None])
        self.assertEqual([CS.line_parse(self.ROW.replace("$200", p))["plan"] for p in ("$100", "$20")], [100, None])
        self.assertEqual(CS.line_parse(self.ROW + " later |") is not None, False)

    def test_every_title_line_of_the_past_is_read(self):
        cells = self.ROW.strip("|").split("|")
        for width in (19, 21, 24, 26, 28):
            with self.subTest(width=width):
                self.assertIsNotNone(CS.line_parse("|" + "|".join(cells[:width]) + "|"))
        self.assertIsNone(CS.line_parse("|" + "|".join(cells[:20]) + "|"))

    def test_a_ranked_person(self):
        rows = [self.record(date="2026-12-13", d7=10), self.record()]
        got = CS.compute_ranking({"A": rows}, "2026-12-20")[0]
        self.assertEqual({k: got[k] for k in ("person", "previous_d7", "last_date", "quota", "mode", "week_usd", "commit", "add")},
                         {"person": "A", "previous_d7": 10, "last_date": "2026-12-20", "quota": 45, "mode": "PLENTY", "week_usd": 90, "commit": 4, "add": 1500})
        self.assertEqual(CS.important_key(got)[:6], (45, 200, "PLENTY", 80, "enough", "open"))
        before, after = [("B", CS.important_key(got)), ("A", CS.important_key(got))], [("A", CS.important_key({**got, "quota": 46, "mode": "TIGHT", "slack": "closed"}))]
        self.assertEqual(CS.change_summary(before, after, "A"), ("rank 2→1 · mode PLENTY→TIGHT · quota 45%→46% · slack open→closed", True))
        self.assertEqual(CS.change_summary(before, before, "nobody"), ("update", False))
        plan = {"person": 1, "week": 1, "ratio": 2.0, "capacity": 200.0, "monthly": 6000 / 7.0, "plan_head": 30 / 7.0}
        self.assertEqual(CS.compare_plan({"A": [self.record()]}), {200: plan})

    def test_the_texts(self):
        self.assertEqual((CS.line_text(1500, 6), CS.usd_bin_line(5, 1000, 1000)), ('+1.5K / −6', '$2.50'))
        self.assertEqual([CS.trend_text(*x) for x in ((1, None), (100, 100), (110, 100))], ["new", "≈ same", "▲ +10%"])
        self.assertEqual(CS.time_text(1_800_000_000), "15.01 11:00")

    def test_a_first_row_covers_seven_days(self):
        r = self.record(model_days={"2026-12-13": ({"opus": 7.0}, {}), "2026-12-12": ({"opus": 9.0}, {})}, mail="m", root="r")
        with mock.patch.object(CS, "commits_and_lines", return_value=(1, 2, 3)) as git:
            CS.apply_scope(r, [])
        self.assertEqual((git.call_args.args, r["usd"], r["commit"], r["add"], r["delete"]), (("m", "r", 168), {"opus": 7.0}, 1, 2, 3))

    def test_a_later_run_fills_in_what_the_row_of_the_day_lacks(self):
        empty = CS.add_to_file("", "A", CS.build_line(self.record(commit=None)), "2026-12-20")
        self.assertEqual(CS.add_to_file(empty, "A", self.FILLED, "2026-12-20"), empty.replace(CS.build_line(self.record(commit=None)), self.FILLED))
        self.assertIn("A\n\n", empty)


class SessionLayer(unittest.TestCase):
    """The names, words, paths and limits of the last window reach kit_core/run_state.py, sessions.py and session_run.py. An older version may hold the lock
    or have written the resume record on the same machine, so their files keep their names, keys and times. No process is started, asked or ended."""
    NOW = 1_800_000_000
    SID = "12345678-1234-1234-1234-123456789abc"

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="core-session-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.dir, self.t, self.alive, self.sent = os.path.join(self.root, "last-window"), self.NOW, {77: "100", os.getpid(): "5"}, []
        os.makedirs(os.path.join(self.root, "sessions"))
        os.makedirs(self.dir)
        env = {k: v for k, v in os.environ.items() if not k.startswith("LAST_WINDOW")}
        for p in [mock.patch.object(LW, n, v) for n, v in (("CLAUDE", self.root), ("DIR", self.dir), ("LOCK", os.path.join(self.dir, "coordinator.lock")), ("TIME", lambda: self.t), ("HOME", self.root),
                                                           ("pid_live", self.alive.__contains__), ("process_begin", self.alive.get), ("machine_name", lambda: "box"))] + [
                mock.patch.dict(os.environ, env, clear=True), mock.patch.object(LW.time, "sleep", self.sleep), mock.patch.object(LW.hidden, "run", self.run_), mock.patch.object(LW.hidden, "popen", self.run_)]:
            p.start()
            self.addCleanup(p.stop)
        self.calls, self.out = [], (0, "")

    def sleep(self, secs):
        self.t += secs

    def run_(self, command, **k):
        self.calls.append((command, k))
        return mock.Mock(returncode=self.out[0], stdout=self.out[1], stderr="")

    def write(self, text, *name):
        path = os.path.join(self.root, *name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text if isinstance(text, str) else json.dumps(text))
        return path

    def read(self, *name):
        with open(os.path.join(self.root, *name), encoding="utf-8") as f:
            return f.read()

    def register(self, pid=77, name="Alpha", sid=SID, model="claude-opus-5-5", error=None, **more):
        self.write({"pid": pid, "sessionId": sid, "name": name, "cwd": "/w", "startedAt": (self.NOW - 3600) * 1000, "status": "idle", "kind": "interactive", "entrypoint": "cli", "procStart": "100", **more}, "sessions", name + ".json")
        at = datetime.datetime.fromtimestamp(self.NOW - 6 * 3600, datetime.timezone.utc).isoformat()
        self.alive.setdefault(pid, "100")
        return self.write(json.dumps({"type": "assistant", "error": error, "uuid": "u-" + name, "timestamp": at, "message": {"model": model, "content": "session limit"}}) + "\n", "projects", "-w", sid + ".jsonl")

    # --- what is on disk
    def test_the_lock_keeps_its_name_record_and_age(self):
        self.assertTrue(LW.get_lock(self.NOW + 0.5))
        self.assertEqual(self.read("last-window", "coordinator.lock"), '{"pid": %d, "t": %d}' % (os.getpid(), self.NOW))
        LW.update_lock(session="Alpha", via="tmux")
        self.assertEqual(LW.read_lock(), {"pid": os.getpid(), "t": self.NOW, "session": "Alpha", "via": "tmux"})
        LW.lock_release()
        self.assertEqual(os.listdir(self.dir), [])
        self.write('{"pid": 77, "t": %d}' % self.NOW, "last-window", "coordinator.lock")                # as an older version writes it
        self.assertEqual([LW.lock_live(self.NOW + s) for s in (97 * 3600 - 1, 97 * 3600)], [True, False])
        self.assertFalse(LW.get_lock(self.NOW))
        LW.update_lock(session="x")
        LW.lock_release()
        self.assertEqual(LW.read_lock(), {"pid": 77, "t": self.NOW})                                  # another process's: left as it is
        del self.alive[77]
        self.assertTrue(LW.get_lock(self.NOW))

    def test_the_resume_lock_and_record(self):
        lock = LW.get_resume_lock(self.NOW)
        self.assertEqual((lock, os.path.getsize(lock)), (os.path.join(self.dir, "resume.lock"), 0))
        os.utime(lock, (self.NOW, self.NOW))
        self.assertEqual([LW.get_resume_lock(self.NOW + s) for s in (3599, 3600)], [None, lock])
        self.write('{"key": %d, "warned": ["old"]}' % (self.NOW - 700), "last-window", "resume.json")     # as an older version writes it
        state = LW.read_resume()
        pace = {"five_hour_used": 100, "five_hour_resets_at": self.NOW - 700}
        self.assertEqual(LW.resume_status(pace, {}, self.NOW), {"ready": True, "key": self.NOW - 700, "reason": "resume", "detail": "the 5-hour window reset at " + LW.local_time(self.NOW - 700), "r5": self.NOW - 700})
        self.assertEqual(LW.resume_status(pace, state, self.NOW), {"ready": None, "key": None, "reason": "resume-sessions", "detail": "the limit stops are read from the transcripts", "r5": self.NOW - 700})
        self.assertEqual(LW.resume_status(pace, {}, self.NOW - 200)["reason"], "resume-waiting")
        self.register(error="rate_limit")
        stopped = LW.limit_stopped(LW.read_sessions(model=False), None, self.NOW, state["warned"])
        self.assertEqual([(o["name"], o["halt"]["text"], o["reset"]) for o in stopped], [("Alpha", "session limit", self.NOW - 3600)])
        self.assertEqual(LW.limit_stopped(LW.read_sessions(), None, self.NOW, [], ["Alpha"]), [])
        self.assertEqual(LW.limit_stopped(LW.read_sessions(), None, self.NOW - 3600), [])
        self.assertEqual(len(LW.limit_stopped(LW.read_sessions(), None, self.NOW - 3600, all_=True)), 1)
        on_disk = '{\n "key": %d,\n "warned": [\n  "old",\n  "u-Alpha"\n ]\n}' % (self.NOW - 700)
        with mock.patch.object(LW, "forward", lambda name, text: self.sent.append((name, text[:25], self.read("last-window", "resume.json"))) or "handoff"):
            self.assertEqual(LW.wake_resume(stopped, state), [("Alpha", "handoff")])
        self.assertEqual(self.sent, [("Alpha", "[last-window on box] resume alarm"[:25], on_disk)])      # on disk before it goes out
        self.assertEqual(LW.limit_stopped(LW.read_sessions(), None, self.NOW, LW.read_resume()["warned"]), [])
        self.assertIn("resume alarm: 'Alpha' (stopped", self.read("last-window", "last-window.log"))

    def test_the_journal_and_the_log(self):
        self.assertEqual(LW.journal_path(self.NOW), os.path.join(self.dir, time.strftime("%Y-%m-%d", time.localtime(self.NOW)) + ".md"))
        LW.write_log("one\nline")
        self.assertEqual(self.read("last-window", "last-window.log"), LW.local_time(self.NOW, True) + " one line\n")

    # --- who takes the assignment
    def test_the_record_of_a_session(self):
        path = self.register()
        self.register(78, "Dead")
        del self.alive[78]
        self.register(79, "Reused", procStart="99")
        expected = {"pid": 77, "name": "Alpha", "sid": self.SID, "cwd": "/w", "started": self.NOW - 3600.0, "status": "idle", "kind": "interactive", "entry": "cli", "path": path, "model": "claude-opus-5-5"}
        self.assertEqual((LW.read_sessions(), LW.read_sessions(model=False)), ([expected], [{**expected, "model": None}]))

    def test_the_names_that_are_left_out_and_the_order(self):
        os.environ["LAST_WINDOW_EXCLUDING"] = "be*"
        self.write("gam*\n", "last-window", "excluding.txt")
        self.assertEqual(LW.excluding_patterns(), ["be*", "gam*"])
        for i, (name, model) in enumerate((("Haiku", "claude-haiku-5"), ("Fable", "claude-fable-5"), ("Sonnet", "claude-sonnet-5"), ("Opus", "claude-opus-5"), ("Beta", None), ("Last-Window-x", None))):
            self.register(80 + i, name, "s%d" % i, model)
        best, dropped = LW.sort_candidates(LW.read_sessions(), LW.excluding_patterns())
        self.assertEqual([o["name"] for o in best], ["Opus", "Sonnet", "Fable", "Haiku"])
        self.assertEqual([(o["name"], why) for o, why in dropped], [("Beta", "excluded by LAST_WINDOW_EXCLUDING / excluding.txt"), ("Last-Window-x", "last-window's own session")])
        self.assertEqual([o["name"] for o in LW.sort_candidates(LW.read_sessions(), (), "Haiku")[0]], ["Haiku"])
        candidate, lines = LW.session_table(LW.read_sessions(), LW.excluding_patterns())
        self.assertEqual((candidate, len(lines), lines[0].split()[1:]), (best, 6, ["Opus", "claude-opus-5", "idle", "age", "1h00m"]))

    # --- child processes
    def test_the_relay(self):
        os.environ["LAST_WINDOW_CLAUDE"] = "/bin/claude"
        for self.out, expected in (((0, "**HANDOFF**"), "handoff"), ((0, "MISSING"), "missing"), ((1, ""), "error"), ((0, ""), "unknown")):
            self.assertEqual(LW.forward("Alpha", "the text"), expected)
        command, k = self.calls[0]
        self.assertEqual((command[0], k["timeout"], k["cwd"], k["env"]["SKIP_REQUEST_LOG"]), ("/bin/claude", 300, self.root, "1"))
        self.assertTrue(k["input"].endswith("HANDOFF (sent) or MISSING (no such session or not sent).\n\n<message>\nthe text\n</message>"))
        os.environ["LAST_WINDOW_ROLE_SEC"] = "9"
        LW.forward("Alpha", "x")
        LW.forward("Alpha", "x", 4)
        self.assertEqual([c[1]["timeout"] for c in self.calls[-2:]], [9, 4])
        self.assertIn("relay to 'Alpha': **HANDOFF** -> handoff", self.read("last-window", "last-window.log"))

    def test_the_hand_over(self):
        path = self.register()
        answers = ["missing", "handoff"]
        other = dict(LW.read_sessions()[0], name="Beta", path=path + "x")
        with mock.patch.object(LW, "forward", lambda name, text: self.sent.append((name, text)) or answers[len(self.sent) - 1]):
            h, word = LW.hand_off([other] + LW.read_sessions(), "do", self.NOW + 100, 99)
            self.assertEqual(LW.hand_off(LW.read_sessions(), "do", self.NOW + 100, 100), (None, "reset"))
        self.assertEqual((word, self.sent), ("handoff", [("Beta", "do"), ("Alpha", "do")]))
        self.assertEqual((type(h), h.name, h.sid, h.cwd, h.via, h.pid, h.offset, h.handoff_t), (LW.Session, "Alpha", self.SID, "/w", "assignment", 77, os.path.getsize(path), self.NOW))
        with mock.patch.object(LW, "forward", lambda *a: "unknown"):
            self.assertEqual(LW.hand_off(LW.read_sessions(), "do", self.NOW + 100, 0), (None, "unknown"))

    def test_the_session_command(self):
        os.environ["LAST_WINDOW_CLAUDE"] = "/bin/claude"
        base = ["/bin/claude", "Read b.md and follow it. It is the last-window brief.", "--name", "n", "--session-id", "i", "--permission-mode", "bypassPermissions"]
        self.assertEqual(LW.session_command("n", "i", "b.md"), base + ["--remote-control", "n"])
        os.environ.update(LAST_WINDOW_RC="0", LAST_WINDOW_MODEL="opus", LAST_WINDOW_ARGS="--x y")
        self.assertEqual(LW.session_command("n", "i", "b.md"), base + ["--model", "opus", "--x", "y"])

    # --- the sessions
    def test_the_tmux_session(self):
        os.environ["LAST_WINDOW_TMUX"] = "/bin/tmux"
        h = LW.TmuxSession("run-1", "/w")
        self.assertRegex(h.sid, r"^[0-9a-f-]{36}$")
        self.assertEqual((h.via, h.reason, h.live(), h.path), ("tmux", None, True, LW.transcript_path("/w", h.sid)))
        self.assertEqual((self.calls[0][0], self.calls[0][1]["timeout"]), (["/bin/tmux", "-L", "last-window", "has-session", "-t", "=run-1"], 30))
        self.assertEqual(h.message("x", time_overrun=3), "handoff")
        self.assertFalse(h.wait_record())
        self.assertEqual((h.reason, self.t), ("not registered within 120 s", self.NOW + 120.5))
        os.environ["LAST_WINDOW_RECORD_SEC"] = "7"
        self.assertEqual((h.wait_record(), h.reason), (False, "not registered within 7 s"))
        self.register(name="run-1", sid=h.sid)
        self.assertEqual((h.wait_record(), h.pid, h.idle()), (True, 77, True))
        self.assertIn("its pane:", self.read("last-window", "last-window.log"))
        with mock.patch.object(LW, "tmux", lambda *a: (1, "")):                    # a replaced name of this file counts
            self.assertEqual((h.live(), h.message("x")), (False, "error"))
        del os.environ["LAST_WINDOW_TMUX"]
        for found, binary in ((lambda name: "/opt/" + name, "/opt/tmux"), (lambda name: None, "tmux")):
            with mock.patch.object(LW.shutil, "which", found):
                h.live()
            self.assertEqual(self.calls[-1][0][0], binary)

    def test_the_tab_is_ended_only_by_the_pid_it_registered_with(self):
        killed = []
        h = LW.TabSession("run-1", "/w")
        with mock.patch.object(LW, "_taskkill", killed.append), mock.patch.object(LW, "_sid_processes", lambda sid: [71] if sid == h.sid else []):
            h.start(["claude"], {"A": "1"})
            self.assertEqual((h.via, self.calls[0][0][-1], self.calls[0][1]["visible"]), ("tab", os.path.join(self.dir, "runs", "run-1.cmd"), True))
            h.stop()
            self.assertEqual(killed, [])                 # not registered: nothing is known to end
            self.register(79, "run-1", h.sid, procStart="99")
            h.stop()
            self.assertEqual(killed, [])                 # the pid number belongs to another process now
            self.register(77, "run-1", h.sid)
            h.stop()
            h.stop()
            self.assertEqual(killed, [77])
            gone = LW.TabSession("run-2", "/w")
            h = gone
            self.assertEqual((gone.wait_record(1), killed), (False, [77, 71]))
        LW._taskkill(5)
        self.assertEqual(self.calls[-1][0], ["taskkill", "/T", "/F", "/PID", "5"])
        self.out = (0, "41\n")
        self.assertEqual(LW._sid_processes(self.SID), [41])

    def test_a_session_of_the_owner_gets_messages_only(self):
        self.register()
        h = LW.Session("Alpha", self.SID, "/w")
        with mock.patch.object(LW, "forward", lambda *a: a):
            self.assertEqual((h.via, h.live(), h.message("x", time_overrun=3), h.stop()), ("assignment", True, ("Alpha", "x", 3), None))
        self.assertEqual(self.calls, [])

    def test_a_copy_install_finds_the_modules(self):
        claude = os.path.join(self.root, "copy")
        copy_bin(claude)
        for src, dst, _ in install_common.LAST_WINDOW_FILES:
            shutil.copy(os.path.join(PLUG, src), os.path.join(claude, dst))
        code = ("import sys; sys.path.insert(0, %r); import last_window; print(*(m.__file__ for n, m in sys.modules.items() if n.startswith('kit_core.')), sep='\\n')" % os.path.join(claude, "bin"))
        r = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=60)
        found = r.stdout.splitlines()
        self.assertEqual({os.path.basename(p) for p in found}, {"run_state.py", "sessions.py", "session_run.py"}, r.stderr)
        self.assertEqual([p for p in found if not os.path.samefile(os.path.dirname(p), os.path.join(claude, "bin", "kit_core"))], [])


class InstallerSteps(unittest.TestCase):
    """install_common.py over kit_core/install_steps.py: its words, marks and variable names."""
    def said(self, call, *args, **kw):
        lines = []
        with mock.patch.object(install_common, "say", lines.append):
            result = call(*args, **kw)
        return result, lines

    def test_files_are_written_kept_and_deleted_in_the_words_of_the_installer(self):
        with tempfile.TemporaryDirectory(prefix="installer-steps-") as d, mock.patch.object(install_common, "STAMP", "2027-01-15"):
            f = Path(d) / "bin" / "x.cmd"
            shown, bak = f.as_posix(), f.as_posix() + ".backup-2027-01-15"
            self.assertEqual(self.said(install_common.generate_write, f, "a\r\n", "", executable=True), (True, ["write: " + shown]))
            self.assertEqual(self.said(install_common.generate_write, f, "a\r\n", ""), (False, ["same: " + shown]))
            self.assertEqual(self.said(install_common.generate_write, f, "b", ""), (True, ["backup: " + bak, "write: " + shown]))
            self.assertEqual((f.read_bytes(), Path(bak).read_bytes()), (b"b", b"a\r\n"))
            self.assertEqual(self.said(install_common.delete_file, f, "[-WhatIf] "), (True, ["[-WhatIf] delete: " + shown]))
            self.assertTrue(f.is_file())
            self.assertEqual((self.said(install_common.delete_file, f, ""), f.exists()), ((True, ["delete: " + shown]), False))

    def test_old_dropins_of_the_cost_job_are_named_in_the_words_of_the_installer(self):
        with tempfile.TemporaryDirectory(prefix="installer-steps-") as d, mock.patch.object(install_common, "STAMP", "2027-01-15"):
            home = Path(d)
            script, times = home / "script.conf", home / "times.conf"
            script.write_text("ExecStart=%h/.claude/bin/cost.py", encoding="utf-8")
            times.write_text("[Timer]\nOnCalendar=17:30", encoding="utf-8")
            self.assertEqual(self.said(install_common.clean_old_dropin, home, Path("/accounts/7/.claude"), Path("/accounts/7"), "[-WhatIf] "), (True, [
                f"[-WhatIf] old leftover setting (drop-in) removed, the copy in ~/.claude/bin goes away anyway: {script.as_posix()} -> backup {script.as_posix()}.backup-2027-01-15"]))
            self.assertEqual(self.said(install_common.clean_old_scheduler_dropin, home, ""), (True, [
                f"old timer setting (drop-in) removed, it overrode the 2-hourly schedule: {times.as_posix()} -> backup {times.as_posix()}.backup-2027-01-15"]))
            self.assertEqual(sorted(os.listdir(d)), ["script.conf", "times.conf.backup-2027-01-15"])

    def test_a_refused_call_is_shown_in_the_words_of_the_installer(self):
        refused = subprocess.CompletedProcess([], 3, "", "first\nlast\n")
        calls = {"systemctl --user x y": lambda: install_common.systemctl(["x", "y"]), "launchctl x y": lambda: install_common.launchctl(["x", "y"]),
                 "task scheduler (exit 3)": lambda: install_common.run_cmd_task("pwsh", "text", "py", "s.py")}
        with mock.patch.object(install_common.hidden, "run", lambda *a, **kw: refused):
            for name, call in calls.items():
                self.assertEqual(self.said(call), (False, ["  [ERROR] " + name, "    last"]))
            self.assertEqual(self.said(install_common.launchctl, ["x"], quiet=True), (False, []))

    def test_both_kinds_of_task_get_their_own_variables(self):
        seen = []
        common = {"INSTALL_TASK_EXE": "py", "INSTALL_TASK_ON": "-I", "INSTALL_HIDDEN_PS1": str(install_common.HIDDEN_PS1), "INSTALL_TASK_SCRIPT": "s.py"}
        with mock.patch.object(install_common.hidden, "run", lambda cmd, **kw: seen.append((cmd[-1], kw["env"])) or subprocess.CompletedProcess(cmd, 7, "", "")), \
                mock.patch.dict(os.environ, {"KEPT": "1"}, clear=True):
            self.assertTrue(install_common.task_shares("pwsh"))
            self.said(install_common.run_cmd_task, "pwsh", "text", "py", "s.py", share=True, name="job", extra_env={"MORE": "2"})
            self.said(install_common.run_cmd_sp_task, "pwsh", "text", "py", "s.py", "trigger --modes resume")
        self.assertEqual(seen, [
            (install_common.TASK_SHARES_PS, {"KEPT": "1", "INSTALL_TASK_NAME": install_common.TASK}),
            ("text", {"KEPT": "1", **common, "INSTALL_TASK_NAME": "job", "INSTALL_TASK_EXTRA": " --share", "INSTALL_SG_MINUTES": "3", "MORE": "2"}),
            ("text", {"KEPT": "1", **common, "INSTALL_TASK_NAME": install_common.SP_TASK, "INSTALL_SP_TRIGGER": "trigger --modes resume"})])

    def test_without_the_module_the_installer_stops_before_it_writes(self):
        """A clone in the middle of an update: the installer is the new one, the module is not there yet or is empty."""
        root = Path(tempfile.mkdtemp(prefix="half-clone-"))
        self.addCleanup(shutil.rmtree, root, True)
        clone, home = root / "clone", root / "home"
        home.mkdir()
        skip = shutil.ignore_patterns("tests", "__pycache__")
        shutil.copytree(PLUG, clone / "plugins" / "quota-pace", ignore=skip)
        shutil.copytree(os.path.join(PLUG, "..", "..", "tools"), clone / "tools", ignore=skip)
        for name in ("install_steps.py", "install_steps.py empty", "install_job.py", "install_job.py empty"):
            module = clone / "tools" / "kit_core" / name.split()[0]
            whole = module.read_bytes()
            module.write_bytes(b"") if name.endswith("empty") else module.unlink()
            with self.subTest(module=name):
                r = subprocess.run([sys.executable, "-I", str(clone / "plugins" / "quota-pace" / "install_common.py"), "--python", sys.executable, "--direct", "--setting"],
                                   capture_output=True, text=True, timeout=60, env={**os.environ, "HOME": str(home), "USERPROFILE": str(home)})
                self.assertEqual((r.returncode, r.stdout, list(home.iterdir())), (1, "", []))
                self.assertRegex(r.stderr, "(Import|Attribute)Error: ")   # an empty module has no names
            module.write_bytes(whole)


class QuotaValues(unittest.TestCase):
    """The file, its greatest age and the word of the plugin reach kit_core/quota_reading.py."""
    NOW = 1_800_000_000

    def test_the_quota_cells_come_from_pace_json_while_it_is_fresh(self):
        text = lambda t: time.strftime("%Y-%m-%d %H:%M", time.localtime(t))
        pace = {"week_used": 40.4, "week_resets_at": self.NOW + 86400, "updated": self.NOW, "p50": 90, "mode": "TIGHT", "runout_at": None}
        with tempfile.TemporaryDirectory(prefix="quota-values-") as d, mock.patch.object(cost, "CLAUDE", d):
            Path(d, "pace.json").write_text(json.dumps(pace), encoding="utf-8")
            for now in (self.NOW, self.NOW + 48 * 3600 - 86401):
                self.assertEqual((CS.quota_info(now), CS.pace_extra(now), CS.end_at_extra(now)),
                                 ((40, self.NOW + 86400), (90, text(self.NOW + 86400), "TIGHT"), ("enough", text(self.NOW))))
            pace["week_resets_at"] = self.NOW + 5 * 86400
            Path(d, "pace.json").write_text(json.dumps(pace), encoding="utf-8")
            self.assertEqual([CS.weekly_quota(self.NOW + 48 * 3600 + s) for s in (0, 1)], [40, None])
            with mock.patch.object(CS.time, "time", lambda: self.NOW + 60):
                self.assertEqual(CS.weekly_quota(), 40)
            stale = self.NOW + 48 * 3600 + 1
            self.assertEqual((CS.pace_extra(stale), CS.end_at_extra(stale)), ((None, None, None), (None, None)))


class ShareValues(unittest.TestCase):
    """The branch, limits, paths, messages and key names of the plugin reach kit_core/share_git.py and auto_share.py. The state files are on disk and the
    status line looks at the times of two of them."""

    def setUp(self):
        d = tempfile.TemporaryDirectory(prefix="share-values-")
        self.addCleanup(d.cleanup)
        self.root = d.name
        p = mock.patch.object(cost, "CLAUDE", self.root)
        p.start()
        self.addCleanup(p.stop)

    def attempt(self, **record):
        r = {"person": "Ali", "date": "2026-12-20", **RankingValues().record(), **record}
        with mock.patch.object(CS, "prepare_clone"), mock.patch.object(CS, "read_people", return_value={"login": "Ali"}), mock.patch.object(CS, "apply_scope"), \
                mock.patch.object(CS, "github_commits", return_value={}), mock.patch.object(CS, "last_times", return_value={}), \
                mock.patch.object(CS.GIT, "publish", return_value=True) as publish:
            return CS.one_attempt(self.root, "r", r, "2026-12-20"), publish

    def test_what_is_published(self):
        result, publish = self.attempt()
        self.assertEqual((result, publish.call_args.args), ("pushed", (self.root, CS.REPORT_DIR, "chore(usage): Ali 2026-12-20", "Ali", "usage@claude-shared.invalid")))
        self.assertIn(RankingValues.ROW, Path(self.root, *CS.REPORT_DIR.split("/"), "ali.md").read_text(encoding="utf-8"))

    def test_a_history_that_cannot_be_read_is_not_written_over(self):
        path = Path(self.root, *CS.REPORT_DIR.split("/"), "ali.md")
        path.parent.mkdir(parents=True)
        path.write_bytes(b"| 2026-12-19 | \xff |\n")
        with self.assertRaisesRegex(RuntimeError, "no row written"):
            self.attempt()
        self.assertEqual(path.read_bytes(), b"| 2026-12-19 | \xff |\n")

    def test_a_person_whose_history_cannot_be_read_is_named_in_the_log(self):
        folder = Path(self.root, *CS.REPORT_DIR.split("/"))
        folder.mkdir(parents=True)
        folder.joinpath("ali.md").write_text(RankingValues.ROW + "\n", encoding="utf-8")
        folder.joinpath("veli.md").write_bytes(b"| 2026-12-19 | \xff |\n")
        with mock.patch.object(CS, "write_log") as log:
            self.assertEqual(list(CS.read_files(self.root, ["Ali", "Veli", "New"])), ["Ali"])
        self.assertEqual([c.args[0] for c in log.call_args_list], ["warning: the history of Veli cannot be read: left out of the ranking"])

    def test_git_works_on_main_with_the_limits_and_the_log_of_the_plugin(self):
        self.assertEqual((CS.GIT.branch, CS.GIT.timeout, CS.GIT.clone_timeout, CS.GIT.failed), ("main", 120, 300, CS.command_error))
        with mock.patch.object(CS, "GIT_ENV", {"A": "b"}):
            self.assertEqual(CS.GIT.environment(), {"A": "b"})
        with self.assertRaisesRegex(RuntimeError, "^shared repo not configured"):
            CS.prepare_clone(self.root, "")

    def test_errors_that_another_attempt_cannot_repair(self):
        for error, tries in (("'X' is not in people.json: no row written", 1), (CS.REMOTE_MISSING, 1), ("push: refused", 3)):
            with mock.patch.object(CS, "one_attempt", side_effect=RuntimeError(error)) as attempt, mock.patch.object(CS.time, "sleep"):
                self.assertEqual((CS._push({}, "2026-12-20"), attempt.call_count), ((None, error), tries))

    def test_the_files_and_keys_of_the_automatic_share(self):
        folder = Path(self.root, "cost")
        self.assertTrue(CS.get_auto_lock(1000.0))
        CS.write_auto_status({"pushed_quota": 40}, 5000.0, 2)
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["share-following", "share-status.json", "share.lock"])
        self.assertEqual(json.loads((folder / "share-status.json").read_text(encoding="utf-8")), {"pushed_quota": 40, "last_check": 5000.0})
        self.assertEqual(int((folder / "share-following").stat().st_mtime), 12200)
        at = (folder / "share.lock").stat().st_mtime
        self.assertEqual([CS.get_auto_lock(at + s) for s in (1799, 1801)], [False, True])
        CS.auto_lock_release()
        self.assertFalse((folder / "share.lock").exists())
        self.assertEqual([CS.auto_decision(q, CS.read_auto_status()) for q in (None, 40, 41)], ["skip", "no change", "push"])
        self.assertEqual([CS.auto_required(CS.read_auto_status(), 5000 + x, 2) for x in (7199, 7200)], [False, True])
        self.assertEqual(CS.auto_interval_hour(), 2.0)
        Path(self.root, "pace-plan.json").write_text('{"share_interval_hour": 6}', encoding="utf-8")
        self.assertEqual(CS.auto_interval_hour(), 6.0)

    def test_state_that_cannot_be_written_is_a_log_line(self):
        Path(self.root, "cost").write_text("a file, no folder", encoding="utf-8")
        with mock.patch.object(CS, "write_log") as log:
            CS.write_auto_status({}, 0, 1)
        self.assertRegex(log.call_args.args[0], "^warning: share state not written: ")


if __name__ == "__main__":
    unittest.main()
