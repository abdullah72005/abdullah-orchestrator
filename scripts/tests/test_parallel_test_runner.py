"""Focused fixtures for the opt-in bounded parallel test runner.

These tests do not execute the product suite.  They use tiny disposable
``unittest`` modules to prove selection, module/fixture boundaries, exactly-once
accounting, bounded concurrency, CPU/nice command construction, serial fallback
and result aggregation.
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

MODULE_PATH = Path(__file__).resolve().parents[1] / "run_tests_parallel.py"
spec = importlib.util.spec_from_file_location("run_tests_parallel", MODULE_PATH)
runner = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = runner
spec.loader.exec_module(runner)


def _write_module(folder, name, tests):
    lines = ["import unittest\n", "\n", "class Cases(unittest.TestCase):\n"]
    for test_name in tests:
        lines.append("    def %s(self):\n        self.assertTrue(True)\n" % test_name)
    lines.append("\n\nif __name__ == '__main__':\n    unittest.main()\n")
    (Path(folder) / (name + ".py")).write_text("".join(lines), encoding="utf-8")


def _process_alive(pid):
    """Whether ``pid`` is a live (non-zombie) process, using /proc when present."""
    try:
        stat = Path("/proc/%d/stat" % pid).read_text(encoding="utf-8")
    except OSError:
        try:
            os.kill(pid, 0)
        except (OSError, ProcessLookupError):
            return False
        return True
    try:
        return stat.rsplit(")", 1)[1].split()[0] != "Z"
    except IndexError:
        return True


def _wait_gone(pid, timeout=3.0):
    deadline = time.monotonic() + timeout
    while _process_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    return not _process_alive(pid)


class RunnerFixture(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="parallel-runner-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.tests = self.root / "tests"
        self.tests.mkdir()
        _write_module(self.tests, "test_alpha",
                      ["test_one", "test_two", "test_three"])
        _write_module(self.tests, "test_beta", ["test_only"])
        _write_module(self.tests, "test_slow", ["test_timing"])


class SelectionAndPartitionTests(RunnerFixture):
    def test_selection_and_partition_keep_exact_once_and_module_boundaries(self):
        ids = runner.collect_test_ids(self.tests)
        self.assertEqual(len(ids), 5, ids)
        self.assertEqual(sorted(runner.select_tests(
            ids, modules=["test_alpha"])), sorted(
                item for item in ids if item.startswith("test_alpha.")))
        plan = runner.partition_tests(ids, workers=2,
                                      serial_modules=["test_slow"])
        self.assertEqual(len(plan["serial"]), 1)
        self.assertEqual([item for item in plan["serial"][0]["tests"]], [
            item for item in ids if item.startswith("test_slow.")])
        grouped = [test_id for group in plan["serial"] + plan["parallel"]
                   for test_id in group["tests"]]
        self.assertEqual(sorted(grouped), sorted(ids))
        self.assertEqual(len(grouped), len(ids))

        # Module fixtures stay in exactly one group and are never split.
        plan = runner.partition_tests(ids, workers=2, serial_modules=())
        seen = {}
        for group in plan["serial"] + plan["parallel"]:
            for module in group["modules"]:
                self.assertNotIn(module, seen, module)
                seen[module] = group["name"]
            self.assertTrue(group["modules"])
        for module in ("test_alpha", "test_beta", "test_slow"):
            owners = [group["name"] for group in plan["serial"] + plan["parallel"]
                      if module in group["modules"]]
            self.assertEqual(len(owners), 1, (module, owners))
        alpha = [test_id for test_id in ids if test_id.startswith("test_alpha.")]
        alpha_groups = [group for group in plan["serial"] + plan["parallel"]
                        if any(test_id.startswith("test_alpha.") for test_id in group["tests"])]
        self.assertEqual(len(alpha_groups), 1)
        self.assertEqual(sorted(alpha_groups[0]["tests"]), sorted(alpha))

    def test_unknown_and_conflicting_selections_are_refused(self):
        ids = runner.collect_test_ids(self.tests)
        with self.assertRaisesRegex(ValueError, "not discovered"):
            runner.select_tests(ids, tests=["test_missing.Cases.test_x"])

        (self.tests / "test_spoof.py").write_text(
            "import unittest\n\n"
            "class One(unittest.TestCase):\n"
            "    def test_same(self):\n        pass\n\n"
            "class Two(unittest.TestCase):\n"
            "    def test_same(self):\n        pass\n\n"
            "One.__module__ = Two.__module__ = 'test_spoof'\n"
            "One.__qualname__ = Two.__qualname__ = 'Cases'\n",
            encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "conflicting tests"):
            runner.collect_test_ids(self.tests)

    def test_imported_test_classes_are_counted_once_as_unique_ids(self):
        (self.tests / "test_source.py").write_text(
            "import unittest\n\n"
            "class Cases(unittest.TestCase):\n"
            "    def test_one(self):\n        self.assertTrue(True)\n"
            "    def test_two(self):\n        self.assertTrue(True)\n",
            encoding="utf-8")
        (self.tests / "test_importer.py").write_text(
            "from test_source import Cases  # noqa: F401\n", encoding="utf-8")
        discovery = {}
        ids = runner.collect_test_ids(self.tests, discovery=discovery)
        self.assertEqual(discovery["unique"], len(ids))
        self.assertEqual(len(ids), len(set(ids)))
        self.assertGreater(discovery["entries"], discovery["unique"])
        self.assertEqual(discovery["duplicates"]["test_source.Cases.test_one"], 2)
        self.assertEqual(discovery["duplicates"]["test_source.Cases.test_two"], 2)
        self.assertNotIn("test_importer.Cases.test_one", ids)
        plan = runner.partition_tests(ids, workers=2, serial_modules=())
        grouped = [test_id for group in plan["serial"] + plan["parallel"]
                   for test_id in group["tests"]]
        self.assertEqual(sorted(grouped), sorted(ids))
        owners = [group["name"] for group in plan["serial"] + plan["parallel"]
                  if "test_source" in group["modules"]]
        self.assertEqual(len(owners), 1, owners)
        self.assertFalse(any("test_importer" in group["modules"]
                             for group in plan["serial"] + plan["parallel"]))


class LimitsAndCommandTests(unittest.TestCase):
    def test_serial_is_default_and_cpu_or_tool_shortfall_falls_back(self):
        limits = runner.resolve_limits(workers=1)
        self.assertEqual(limits["workers"], 1)
        self.assertFalse(limits["serial_fallback"])

        too_few = runner.resolve_limits(workers=2, cpu_budget=1)
        self.assertEqual(too_few["workers"], 1)
        self.assertTrue(too_few["serial_fallback"])
        # Memory is patched so this asserts the taskset fallback specifically
        # instead of failing on a memory-constrained development host.
        with patch.object(runner.shutil, "which", return_value=None), \
                patch.object(runner, "_available_cpus", return_value=[0, 1, 2, 3]), \
                patch.object(runner, "_available_memory_mb", return_value=8192):
            missing = runner.resolve_limits(workers=2, require_taskset=True)
        self.assertEqual(missing["workers"], 1)
        self.assertIn("taskset", missing["fallback_reason"])
        tight = runner.resolve_limits(workers=2, min_memory_mb=10 ** 9)
        self.assertEqual(tight["workers"], 1)
        self.assertIn("memory", tight["fallback_reason"])

    def test_worker_cpu_and_nice_bounds_cannot_be_relaxed(self):
        with patch.object(runner.shutil, "which", return_value="/usr/bin/taskset"), \
                patch.object(runner, "_available_cpus",
                             return_value=[0, 1, 2, 3, 4, 5]), \
                patch.object(runner, "_available_memory_mb", return_value=8192):
            limits = runner.resolve_limits(workers=2, cpu_budget=4, nice=10,
                                           require_taskset=True)
        self.assertEqual(limits["workers"], 2)
        self.assertEqual(limits["allowed_cpus"], [0, 1, 2, 3])
        aggregate = [cpu for assigned in limits["cpu_assignments"]
                     for cpu in assigned]
        self.assertLessEqual(len(aggregate), 4)
        self.assertEqual(sorted(aggregate), [0, 1, 2, 3])
        command = runner.build_group_command(
            {"name": "worker:1", "tests": ["test_alpha.Cases.test_one"],
             "modules": ["test_alpha"]}, limits=limits)
        self.assertEqual(command[:5], ["/usr/bin/taskset", "-c", "0,1",
                                       "nice", "-n"])
        self.assertIn("10", command)
        self.assertEqual(command[-4:], ["-m", "unittest", "-v",
                                        "test_alpha.Cases.test_one"])
        second = runner.build_group_command(
            {"name": "worker:2", "tests": ["test_beta.Cases.test_only"],
             "modules": ["test_beta"]}, limits=limits)
        self.assertEqual(second[2], "2,3")

        # The CLI cannot ask for more workers, CPUs or a higher priority.
        with patch.object(runner.shutil, "which", return_value="/usr/bin/taskset"), \
                patch.object(runner, "_available_cpus",
                             return_value=list(range(8))), \
                patch.object(runner, "_available_memory_mb", return_value=8192):
            clamped = runner.resolve_limits(workers=8, cpu_budget=8, nice=0,
                                            require_taskset=True)
        self.assertEqual(clamped["workers"], 2)
        self.assertEqual(clamped["requested_workers"], 2)
        self.assertEqual(clamped["requested_cpu_budget"], 8)
        self.assertEqual(clamped["cpu_budget"], 4)
        self.assertEqual(len(clamped["allowed_cpus"]), 4)
        self.assertEqual(clamped["requested_nice"], 0)
        self.assertEqual(clamped["nice"], 10)
        clamped_command = runner.build_group_command(
            {"name": "worker:1", "tests": ["test_alpha.Cases.test_one"],
             "modules": ["test_alpha"]}, limits=clamped)
        self.assertEqual(clamped_command[:3], ["/usr/bin/taskset", "-c", "0,1"])

    def test_affinity_probe_covers_every_assignment_and_falls_back(self):
        with patch.object(runner.shutil, "which", return_value="/usr/bin/taskset"), \
                patch.object(runner, "_available_cpus",
                             return_value=[0, 1, 2, 3]), \
                patch.object(runner, "_available_memory_mb", return_value=8192):
            limits = runner.resolve_limits(workers=2, cpu_budget=4, nice=10,
                                           require_taskset=True)
        commands = []

        def probe(command):
            commands.append(command)
            return 0, ""

        verified = runner.probe_parallel_environment(limits, probe=probe)
        self.assertEqual(len(commands), 2, commands)
        self.assertEqual(commands[0][:5],
                         ["/usr/bin/taskset", "-c", "0,1", "nice", "-n"])
        self.assertEqual(commands[1][2], "2,3")
        self.assertEqual(verified["verified_assignments"], ["0,1", "2,3"])
        self.assertTrue(verified["affinity_verified"])

        def first_fails(command):
            return (126, "failed to set pid affinity")

        failed = runner.probe_parallel_environment(limits, probe=first_fails)
        self.assertEqual(failed["workers"], 1)
        self.assertTrue(failed["serial_fallback"])
        self.assertFalse(failed["affinity_verified"])
        self.assertIn("affinity", failed["fallback_reason"])

        def second_fails(command):
            return (0, "") if command[2] == "0,1" else (126, "denied")

        partial = runner.probe_parallel_environment(limits, probe=second_fails)
        self.assertEqual(partial["workers"], 1)
        self.assertTrue(partial["serial_fallback"])
        self.assertFalse(partial["affinity_verified"])
        self.assertEqual(partial["verified_assignments"], ["0,1"])
        self.assertIn("affinity", partial["fallback_reason"])

    def test_memory_floor_and_wsl_headroom_are_enforced(self):
        with patch.object(runner.shutil, "which", return_value="/usr/bin/taskset"), \
                patch.object(runner, "_available_cpus",
                             return_value=[0, 1, 2, 3]), \
                patch.object(runner, "_available_memory_mb", return_value=8192):
            unknown = runner.resolve_limits(workers=2, wsl=True,
                                            host_memory_mb=None)
            tight = runner.resolve_limits(workers=2, wsl=True,
                                          host_memory_mb=512,
                                          min_memory_mb=1024)
            roomy = runner.resolve_limits(workers=2, wsl=True,
                                          host_memory_mb=8192,
                                          min_memory_mb=1024)
        self.assertEqual(unknown["workers"], 1)
        self.assertIn("headroom", unknown["fallback_reason"])
        self.assertEqual(tight["workers"], 1)
        self.assertIn("Windows host", tight["fallback_reason"])
        self.assertEqual(roomy["workers"], 2)
        self.assertFalse(roomy["serial_fallback"])

        # The documented floor cannot be lowered, only raised.
        with patch.object(runner.shutil, "which", return_value="/usr/bin/taskset"), \
                patch.object(runner, "_available_cpus",
                             return_value=[0, 1, 2, 3]), \
                patch.object(runner, "_available_memory_mb", return_value=1):
            guest = runner.resolve_limits(workers=2, min_memory_mb=0)
        self.assertEqual(guest["workers"], 1)
        self.assertEqual(guest["min_memory_mb"], 1024)
        self.assertIn("memory", guest["fallback_reason"])
        with patch.object(runner.shutil, "which", return_value="/usr/bin/taskset"), \
                patch.object(runner, "_available_cpus",
                             return_value=[0, 1, 2, 3]), \
                patch.object(runner, "_available_memory_mb", return_value=8192):
            host = runner.resolve_limits(workers=2, wsl=True,
                                         host_memory_mb=1, min_memory_mb=0)
            raised = runner.resolve_limits(workers=2, wsl=True,
                                           host_memory_mb=8192,
                                           min_memory_mb=2048)
        self.assertEqual(host["workers"], 1)
        self.assertEqual(host["min_memory_mb"], 1024)
        self.assertIn("Windows host", host["fallback_reason"])
        self.assertEqual(raised["workers"], 2)
        self.assertEqual(raised["min_memory_mb"], 2048)

        # Unprovable guest memory stays serial.
        with patch.object(runner.shutil, "which", return_value="/usr/bin/taskset"), \
                patch.object(runner, "_available_cpus",
                             return_value=[0, 1, 2, 3]), \
                patch.object(runner, "_available_memory_mb", return_value=None):
            unproven = runner.resolve_limits(workers=2)
        self.assertEqual(unproven["workers"], 1)
        self.assertTrue(unproven["serial_fallback"])
        self.assertIn("could not be proven", unproven["fallback_reason"])

    def test_incident_suites_stay_serial_and_outside_parallel_groups(self):
        ids = ["test_v121_evidence_reuse.Cases.test_a",
               "test_live_stage_progress.Cases.test_b",
               "test_v31_review_recovery.Cases.test_c",
               "test_alpha.Cases.test_one"]
        plan = runner.partition_tests(
            ids, workers=2, serial_modules=runner.DEFAULT_SERIAL_MODULES)
        self.assertEqual(
            sorted(group["name"] for group in plan["serial"]),
            ["serial:test_live_stage_progress",
             "serial:test_v121_evidence_reuse",
             "serial:test_v31_review_recovery"])
        parallel = [test_id for group in plan["parallel"]
                    for test_id in group["tests"]]
        self.assertEqual(parallel, ["test_alpha.Cases.test_one"])


class ExecutionAggregationTests(RunnerFixture):
    def _plan(self, ids, workers=2, serial_modules=()):
        return runner.partition_tests(ids, workers=workers,
                                      serial_modules=serial_modules)

    def test_two_workers_overlap_while_serial_is_exclusive(self):
        lock = threading.Lock()
        active = {"now": 0, "max": 0}

        def fake(group, **_kwargs):
            with lock:
                active["now"] += 1
                active["max"] = max(active["max"], active["now"])
            time.sleep(0.2)
            with lock:
                active["now"] -= 1
            return {"name": group["name"], "tests": group["tests"],
                    "counts": {"ran": len(group["tests"])}, "returncode": 0}

        ids = runner.collect_test_ids(self.tests)
        plan = self._plan(ids, workers=2)
        limits = runner.resolve_limits(workers=2, cpu_budget=4,
                                       require_taskset=False)
        limits["workers"] = 2
        runner.execute_plan(plan, start_dir=self.tests,
                            output_dir=self.root / "logs", limits=limits,
                            group_runner=fake)
        self.assertEqual(active["max"], 2)
        active.update({"now": 0, "max": 0})
        serial_plan = {"serial": [], "parallel": [], "selected": 0}
        for group in plan["parallel"]:
            copy = dict(group)
            copy["name"] = "serial:%s" % group["name"]
            serial_plan["parallel"].append(copy)
        limits["workers"] = 1
        runner.execute_plan(serial_plan, start_dir=self.tests,
                            output_dir=self.root / "logs", limits=limits,
                            group_runner=fake)
        self.assertEqual(active["max"], 1)

    def test_real_groups_account_for_each_test_exactly_once(self):
        record = self.root / "ran.txt"
        for path in self.tests.glob("test_*.py"):
            module = path.stem
            lines = []
            for test_id in runner.collect_test_ids(self.tests):
                if not test_id.startswith(module + "."):
                    continue
                lines.append(
                    "    def %s(self):\n"
                    "        with open(%r, 'a', encoding='utf-8') as stream:\n"
                    "            stream.write(%r + '\\n')\n"
                    % (test_id.rsplit(".", 1)[1], str(record), test_id))
            path.write_text(
                "import unittest\n\nclass Cases(unittest.TestCase):\n"
                + "".join(lines)
                + "\n\nif __name__ == '__main__':\n    unittest.main()\n",
                encoding="utf-8")
        ids = runner.collect_test_ids(self.tests)
        plan = self._plan(ids, workers=2)
        limits = runner.resolve_limits(workers=2, cpu_budget=4,
                                       require_taskset=False)
        results = runner.execute_plan(
            plan, start_dir=self.tests, output_dir=self.root / "real-logs",
            limits=limits)
        totals = runner.aggregate(results, selected=len(ids))
        self.assertEqual(totals["exit_code"], 0, totals)
        self.assertEqual(totals["ran"], len(ids), totals)
        ran = Path(record).read_text(encoding="utf-8").splitlines()
        self.assertEqual(sorted(ran), sorted(ids))
        self.assertEqual(len(ran), len(set(ran)))

    def test_aggregation_accounts_skips_failures_missing_and_unproven(self):
        passed = {"name": "worker:1",
                  "tests": ["m.Cases.test_a", "m.Cases.test_b",
                            "m.Cases.test_c"],
                  "counts": {"ran": 3, "failures": 0,
                             "errors": 0, "skipped": 1},
                  "outcomes": {"m.Cases.test_a": "success",
                               "m.Cases.test_b": "skipped",
                               "m.Cases.test_c": "success"},
                  "returncode": 0}
        skipped = {"name": "worker:2",
                   "tests": ["n.Cases.test_d", "n.Cases.test_e"],
                   "counts": {"ran": 2, "failures": 0,
                              "errors": 0, "skipped": 2},
                   "outcomes": {"n.Cases.test_d": "skipped",
                                "n.Cases.test_e": "skipped"},
                   "returncode": 0}
        totals = runner.aggregate([passed, skipped], selected=5)
        self.assertEqual(totals["exit_code"], 0, totals)
        self.assertEqual(totals["skipped"], 3)

        failed = {"name": "worker:3",
                  "tests": ["m.Cases.test_a"],
                  "counts": {"ran": 1, "failures": 1,
                             "errors": 0, "skipped": 0},
                  "outcomes": {"m.Cases.test_a": "failure"},
                  "returncode": 1}
        totals = runner.aggregate([passed, failed], selected=4)
        self.assertEqual(totals["exit_code"], 1)
        self.assertEqual(totals["failed_groups"], ["worker:3"])

        missing = {"name": "worker:4", "missing": True, "returncode": None,
                   "counts": {}}
        totals = runner.aggregate([passed, missing], selected=4)
        self.assertEqual(totals["exit_code"], 1)
        self.assertEqual(totals["missing_groups"], ["worker:4"])

        # A skip elsewhere cannot account for a missing test.
        partial = {"name": "worker:1",
                   "tests": ["m.Cases.test_a", "m.Cases.test_b"],
                   "counts": {"ran": 1, "failures": 0,
                              "errors": 0, "skipped": 1},
                   "outcomes": {"m.Cases.test_a": "skipped"},
                   "returncode": 0}
        totals = runner.aggregate([partial], selected=2)
        self.assertEqual(totals["unaccounted_groups"], ["worker:1"])
        self.assertEqual(totals["missing_tests"],
                         {"worker:1": ["m.Cases.test_b"]})
        self.assertEqual(totals["exit_code"], 1)

        unproven = {"name": "worker:1", "tests": ["m.Cases.test_a"],
                    "counts": {"ran": 1, "failures": 0,
                               "errors": 0, "skipped": 0},
                    "outcomes": {"m.Cases.test_a": "success"},
                    "returncode": 0, "containment_failed": True}
        totals = runner.aggregate([unproven], selected=1)
        self.assertEqual(totals["unproven_groups"], ["worker:1"])
        self.assertEqual(totals["exit_code"], 1)

    def test_unittest_parser_reads_ok_skips_and_failed_counts(self):
        ok = runner._parse_unittest_output(
            "Ran 4 tests in 0.123s\n\nOK (skipped=2)\n")
        self.assertEqual(ok, {"ran": 4, "failures": 0, "errors": 0,
                              "skipped": 2})
        failed = runner._parse_unittest_output(
            "Ran 3 tests in 0.1s\n\nFAILED (failures=1, errors=2, skipped=1)\n")
        self.assertEqual(failed, {"ran": 3, "failures": 1, "errors": 2,
                                  "skipped": 1})
        nested = runner._parse_unittest_output(
            "test_outer ... test_inner ... ok\n\n"
            "----------------------------------------------------------------------\n"
            "Ran 40 tests in 0.010s\n\nOK\nok\n\n"
            "----------------------------------------------------------------------\n"
            "Ran 1 test in 0.020s\n\nOK\n")
        self.assertEqual(nested, {"ran": 1, "failures": 0, "errors": 0,
                                  "skipped": 0})

    def test_report_records_logs_selection_and_source_evidence(self):
        ids = runner.collect_test_ids(self.tests)
        plan = self._plan(ids, workers=1)
        limits = runner.resolve_limits(workers=1)
        results = runner.execute_plan(
            plan, start_dir=self.tests, output_dir=self.root / "report-logs",
            limits=limits)
        before = {"head": "a" * 40, "dirty": False, "fingerprint": "before"}
        after = {"head": "a" * 40, "dirty": True, "fingerprint": "after"}
        report = runner.build_report(
            start_dir=self.tests, pattern="test*.py", selected=ids,
            plan=plan, limits=limits, results=results,
            discovery={"entries": len(ids) + 2, "unique": len(ids),
                       "duplicates": {"test_alpha.Cases.test_one": 2}},
            source_before=before, source_after=after)
        self.assertEqual(report["selection"]["count"], len(ids))
        self.assertEqual(report["selection"]["discovered_entries"],
                         len(ids) + 2)
        self.assertEqual(report["selection"]["duplicate_ids"],
                         {"test_alpha.Cases.test_one": 2})
        self.assertEqual(report["totals"]["ran"], len(ids))
        for result in report["results"]:
            self.assertTrue(result["log"]["sha256"])
            self.assertTrue(Path(result["log"]["path"]).is_file())
        self.assertTrue(report["source"]["changed"])
        self.assertFalse(report["source"]["stable"])
        self.assertEqual(report["source"]["evidence_label"], "local diagnostics")
        self.assertIn("changed", report["source"]["unstable_reason"])
        self.assertEqual(report["revision"], "a" * 40)
        json.dumps(report)

        # A clean, unchanged source is labelled reusable.
        stable = {"head": "b" * 40, "dirty": False, "fingerprint": "same"}
        stable_report = runner.build_report(
            start_dir=self.tests, pattern="test*.py", selected=ids,
            plan=plan, limits=limits, results=results,
            source_before=stable, source_after=dict(stable))
        self.assertEqual(stable_report["source"]["evidence_label"], "reusable")
        self.assertTrue(stable_report["source"]["stable"])
        self.assertIsNone(stable_report["source"]["unstable_reason"])

    def test_class_level_skip_is_accounted_without_missing_coverage(self):
        (self.tests / "test_classskip.py").write_text(
            "import unittest\n\n"
            "class Skipped(unittest.TestCase):\n"
            "    @classmethod\n"
            "    def setUpClass(cls):\n"
            "        raise unittest.SkipTest('class unavailable')\n"
            "    def test_first(self):\n        pass\n"
            "    def test_second(self):\n        pass\n\n"
            "class Running(unittest.TestCase):\n"
            "    def test_third(self):\n        pass\n",
            encoding="utf-8")
        ids = runner.collect_test_ids(self.tests)
        selected = [test_id for test_id in ids
                    if test_id.startswith("test_classskip.")]
        plan = runner.partition_tests(selected, workers=1)
        limits = runner.resolve_limits(workers=1)
        results = runner.execute_plan(
            plan, start_dir=self.tests,
            output_dir=self.root / "class-skip-logs", limits=limits)
        totals = runner.aggregate(results, selected=len(selected))
        self.assertEqual(totals["exit_code"], 0, totals)
        self.assertEqual(totals["ran"], 1, totals)
        self.assertEqual(totals["class_skips"], 1, totals)
        self.assertEqual(totals["class_skipped_tests"], 2, totals)
        self.assertEqual(totals["accounted"], len(selected), totals)

    def test_nested_unittest_output_does_not_change_runner_counts(self):
        inner_ids = runner.collect_test_ids(self.tests)
        inner = ",\n                ".join(repr(test_id) for test_id in inner_ids)
        (self.tests / "test_nested_outer.py").write_text(
            "import unittest\n\n"
            "class Outer(unittest.TestCase):\n"
            "    def test_nested(self):\n"
            "        suite = unittest.defaultTestLoader.loadTestsFromNames([\n"
            "                %s])\n"
            "        unittest.TextTestRunner(verbosity=2).run(suite)\n"
            "        self.assertTrue(True)\n" % inner,
            encoding="utf-8")
        outer = "test_nested_outer.Outer.test_nested"
        limits = runner.resolve_limits(workers=1)
        plan = runner.partition_tests([outer], workers=1)
        results = runner.execute_plan(
            plan, start_dir=self.tests,
            output_dir=self.root / "nested-logs", limits=limits)
        totals = runner.aggregate(results, selected=1)
        self.assertEqual(results[0]["counts"]["ran"], 1, results[0])
        self.assertEqual(totals["accounted"], 1, totals)
        self.assertEqual(totals["exit_code"], 0, totals)
        log_text = Path(results[0]["log"]["path"]).read_text(encoding="utf-8")
        self.assertIn("Ran %d tests" % len(inner_ids), log_text)

    def test_containment_after_leader_exit_and_on_timeout(self):
        graceful = self.root / "spawn_descendant.py"
        graceful_pid = self.root / "child.pid"
        graceful.write_text(
            "import subprocess, sys\n"
            "child = subprocess.Popen([sys.executable, '-c',\n"
            "    'import signal, time; "
            "signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(120)'])\n"
            "open(%r, 'w', encoding='utf-8').write(str(child.pid))\n"
            "sys.exit(0)\n" % str(graceful_pid),
            encoding="utf-8")
        group = {"name": "serial:descendant", "modules": ["test_alpha"],
                 "tests": ["test_alpha.Cases.test_one"], "serial": True}
        with patch.object(runner, "build_group_command",
                          return_value=[sys.executable, str(graceful)]):
            result = runner.run_group(
                group, start_dir=self.tests,
                output_dir=self.root / "descendant-logs",
                limits=runner.resolve_limits(workers=1), timeout=30,
                termination_grace=0.5)
        self.assertEqual(result["returncode"], 0, result)
        self.assertFalse(result.get("containment_failed"), result)
        pid = int(graceful_pid.read_text(encoding="utf-8"))
        self.assertTrue(_wait_gone(pid),
                        "descendant %d escaped the runner" % pid)

        timed = self.root / "spawn_timeout_tree.py"
        timed_pid = self.root / "timeout-child.pid"
        timed.write_text(
            "import subprocess, sys, time\n"
            "child = subprocess.Popen([sys.executable, '-c',\n"
            "    'import signal, time; "
            "signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(120)'])\n"
            "open(%r, 'w', encoding='utf-8').write(str(child.pid))\n"
            "time.sleep(120)\n" % str(timed_pid),
            encoding="utf-8")
        timeout_group = {"name": "serial:timeout-tree", "modules": ["test_alpha"],
                         "tests": ["test_alpha.Cases.test_one"], "serial": True}
        with patch.object(runner, "build_group_command",
                          return_value=[sys.executable, str(timed)]):
            timed_result = runner.run_group(
                timeout_group, start_dir=self.tests,
                output_dir=self.root / "timeout-logs",
                limits=runner.resolve_limits(workers=1), timeout=1,
                termination_grace=0.5)
        self.assertTrue(timed_result.get("interrupted"), timed_result)
        self.assertIn("timeout", timed_result["interrupt_reason"])
        self.assertFalse(timed_result.get("containment_failed"), timed_result)
        pid = int(timed_pid.read_text(encoding="utf-8"))
        self.assertTrue(_wait_gone(pid),
                        "timed-out descendant %d escaped the runner" % pid)

    def test_sigint_and_runner_interrupt_are_typed(self):
        group = {"name": "worker:sigint", "modules": ["test_alpha"],
                 "tests": ["test_alpha.Cases.test_one"], "serial": False}
        limits = runner.resolve_limits(workers=1)
        with patch.object(runner, "build_group_command", return_value=[
                sys.executable, "-c",
                "import os, signal; os.kill(os.getpid(), signal.SIGINT)"]):
            result = runner.run_group(
                group, start_dir=self.tests,
                output_dir=self.root / "sigint-logs", limits=limits,
                timeout=30)
        self.assertEqual(result["returncode"], -2, result)
        self.assertTrue(result["interrupted"])
        self.assertIn("SIGINT", result["interrupt_reason"])
        self.assertTrue(result["log"]["sha256"])
        totals = runner.aggregate([result], selected=1)
        self.assertEqual(totals["interrupted_groups"], ["worker:sigint"])
        self.assertEqual(totals["failed_groups"], [])
        self.assertEqual(totals["exit_code"], 1)

        # The runner itself marks the in-flight group interrupted and the rest
        # cancelled rather than silently dropping them.
        first = {"name": "serial:one", "modules": ["test_alpha"],
                 "tests": ["test_alpha.Cases.test_one"], "serial": True}
        second = {"name": "serial:two", "modules": ["test_beta"],
                  "tests": ["test_beta.Cases.test_only"], "serial": True}

        def fake(group, **_kwargs):
            if group["name"] == "serial:one":
                raise KeyboardInterrupt
            return {"name": group["name"], "tests": group["tests"],
                    "counts": {"ran": 1}, "returncode": 0}

        results = runner.execute_plan(
            {"serial": [first, second], "parallel": [], "selected": 2},
            start_dir=self.tests, output_dir=self.root / "cancel-logs",
            limits=limits, group_runner=fake)
        totals = runner.aggregate(results, selected=2)
        self.assertEqual(totals["interrupted_groups"], ["serial:one"])
        self.assertEqual(totals["cancelled_groups"], ["serial:two"])
        self.assertEqual(totals["ran"], 0)
        self.assertEqual(totals["exit_code"], 1)

    def test_parallel_cancellation_keeps_cleanup_verdict_and_result(self):
        groups = [
            {"name": "worker:%d" % index, "modules": ["module%d" % index],
             "tests": ["module%d.Cases.test_one" % index], "serial": False}
            for index in (1, 2, 3)
        ]
        calls = []
        cleanups = []
        second_started = threading.Event()

        def fake(group, **_kwargs):
            calls.append(group["name"])
            if group["name"] == "worker:1":
                self.assertTrue(second_started.wait(5),
                                "worker:2 never started")
                raise KeyboardInterrupt
            if group["name"] == "worker:2":
                second_started.set()
                return {"name": "worker:2", "tests": group["tests"],
                        "counts": {"ran": 1, "failures": 0,
                                   "errors": 0, "skipped": 0},
                        "outcomes": {"module2.Cases.test_one": "success"},
                        "returncode": 0}
            return {"name": group["name"], "tests": group["tests"],
                    "counts": {"ran": 1}, "returncode": 0}

        def cleanup(_registry=None):
            cleanups.append(True)
            return ["worker:1"] if len(cleanups) == 1 else []

        output = self.root / "cancel-verdict-logs"
        output.mkdir()
        (output / "worker-1.log").write_text("partial output\n",
                                             encoding="utf-8")
        limits = runner.resolve_limits(workers=1)
        limits["workers"] = 2
        with patch.object(runner, "_terminate_active", side_effect=cleanup):
            results = runner.execute_plan(
                {"serial": [], "parallel": groups, "selected": 3},
                start_dir=self.tests, output_dir=output, limits=limits,
                group_runner=fake)
        self.assertEqual(len(cleanups), 2)
        by_name = {result["name"]: result for result in results}
        self.assertTrue(by_name["worker:1"].get("interrupted"))
        self.assertTrue(by_name["worker:1"].get("partial"))
        self.assertTrue(Path(by_name["worker:1"]["log"]["path"]).is_file())
        self.assertTrue(by_name["worker:2"].get("counts"))
        self.assertEqual(by_name["worker:2"]["counts"]["ran"], 1)
        self.assertTrue(by_name["worker:3"].get("cancelled"))
        self.assertNotIn("worker:3", calls)
        totals = runner.aggregate(results, selected=3)
        self.assertEqual(totals["unproven_groups"], ["worker:1"])
        self.assertEqual(totals["cancelled_groups"], ["worker:3"])
        self.assertEqual(totals["exit_code"], 1)

    def test_source_state_fingerprints_untracked_and_real_checkout(self):
        root = Path(tempfile.mkdtemp(prefix="source-state-"))
        self.addCleanup(shutil.rmtree, root, True)
        tests = root / "scripts" / "tests"
        tests.mkdir(parents=True)
        subprocess.run(["git", "init", "-q"], cwd=root, check=True,
                       capture_output=True)
        subprocess.run(["git", "-c", "user.name=Fixture",
                        "-c", "user.email=fixture@example.com",
                        "commit", "-qm", "base", "--allow-empty"],
                       cwd=root, check=True, capture_output=True)
        candidate = tests / "test_untracked.py"
        candidate.write_text("VALUE = 1\n", encoding="utf-8")
        before = runner._source_state(tests)
        candidate.write_text("VALUE = 2\n", encoding="utf-8")
        after = runner._source_state(tests)
        self.assertTrue(before["dirty"])
        self.assertEqual(before["untracked"], 1)
        self.assertEqual(before["head"], after["head"])
        self.assertNotEqual(before["fingerprint"], after["fingerprint"])

        real_root = Path(runner.__file__).resolve().parents[1]
        state = runner._source_state(real_root / "scripts" / "tests")
        self.assertTrue(state["head"])
        self.assertIsInstance(state["dirty"], bool)
        self.assertTrue(state["fingerprint"])

    def test_relative_output_dir_keeps_logs_and_sidecar_out_of_checkout(self):
        previous = Path.cwd()
        os.chdir(self.root)
        try:
            with redirect_stdout(io.StringIO()):
                code = runner.main([
                    "--start-dir", "tests", "--module", "test_alpha",
                    "--output-dir", "logs", "--workers", "1"])
        finally:
            os.chdir(previous)
        self.assertEqual(code, 0)
        logs = self.root / "logs"
        self.assertEqual(
            sorted(path.name for path in logs.iterdir()),
            ["serial-worker-1.log", "serial-worker-1.result.json"])
        self.assertFalse((self.tests / "logs").exists())
        self.assertEqual(list(self.tests.rglob("*.log")), [])
        self.assertEqual(list(self.tests.rglob("*.result.json")), [])
        report = json.loads(
            (logs / "serial-worker-1.result.json").read_text(encoding="utf-8"))
        self.assertEqual(report["ran"], 3)


if __name__ == "__main__":
    unittest.main()
