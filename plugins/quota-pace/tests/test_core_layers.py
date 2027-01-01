"""The thin layers over tools/kit_core: a copy install brings every module, above the file that imports it, and a removal takes them away again.
What the modules themselves do is tested in tools/kit_core/tests.
Run: python3 -I -m unittest discover -s plugins/quota-pace/tests -p 'test_core_layers.py'"""
import ast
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
import cost_fx as FX  # noqa: E402
import cost_incremental as CI  # noqa: E402
import cost_parse as CP  # noqa: E402
import install_common  # noqa: E402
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
        self.assertEqual(sorted(rules_watch.CORE_FILES), sorted({"tools/kit_core/" + os.path.basename(dst) for _, dst, _ in files if "/kit_core/" in dst}))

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
        path = os.path.join(self.base, name)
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


if __name__ == "__main__":
    unittest.main()
