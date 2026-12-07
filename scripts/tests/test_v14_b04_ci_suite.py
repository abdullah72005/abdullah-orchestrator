"""v1.4 B04: the documented local gate matches CI's required jobs.

The archived suites are the ones the v1.3 reduction removed from discovery, so
a plain ``unittest discover -s scripts/tests`` cannot prove the required gate.
These tests keep the companion command's selection aligned with the workflow.
"""
from __future__ import annotations

import importlib.util
import re
import unittest
from pathlib import Path

import test_orchestrator as baseline

orc = baseline.orc

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "tests.yml"
SCRIPT = ROOT / "scripts" / "run_ci_suite.py"


def _runner_module():
    spec = importlib.util.spec_from_file_location("run_ci_suite_under_test",
                                                  SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CiSuiteAlignmentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = WORKFLOW.read_text(encoding="utf-8")
        cls.runner = _runner_module()

    def test_required_jobs_match_the_workflow(self):
        restored_start = self.workflow.index("restored:")
        restored = self.workflow[restored_start:
                                  self.workflow.index("fallback-authority:",
                                                      restored_start)]
        block = re.search(
            r"python -m unittest -v \\\n((?:[^\n]*\\\n)*[^\n]*)", restored)
        self.assertIsNotNone(block, "no unittest command found in restored job")
        workflow_tests = re.findall(
            r"test_[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+", block.group(1))
        self.assertEqual(workflow_tests, list(self.runner.RESTORED_TESTS))
        self.assertIn("PYTHONPATH: scripts:scripts/tests:scripts/tests_archive",
                      self.workflow)
        self.assertEqual(self.runner.ARCHIVE_PYTHONPATH,
                         "scripts:scripts/tests:scripts/tests_archive")
        fallback = [" ".join(step[1]) for step in
                    self.runner._steps("fallback-authority", ROOT / "tmp")]
        self.assertTrue(any("test_v125_fallback_authority" in command
                            for command in fallback))
        deterministic = [" ".join(step[1]) for step in
                         self.runner._steps("deterministic", ROOT / "tmp")]
        self.assertTrue(any("unittest discover -s scripts/tests" in command
                            for command in deterministic))
        self.assertTrue(any("test_orchestrator.py" in command
                            for command in deterministic))
        self.assertTrue(any("test_batch1_corrections.py" in command
                            for command in deterministic))


class RecapNextLineTests(unittest.TestCase):
    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

    def _plan(self):
        return {"contract_version": 2, "status": "complete", "summary": "plan",
                "invariants": ["Keep behavior"], "blocker": "",
                "batches": [{"title": "batch", "goal": "change",
                             "acceptance": ["done"], "checks": [["true"]],
                             "risk": "ordinary"}]}

    def test_quick_recap_keeps_next_recovery_and_usage(self):
        for status, job in (("running", None),
                            ("uncertain", {"id": "job1",
                                           "status": "uncertain"})):
            with self.subTest(status=status):
                plan = self._plan()
                self.state.update({
                    "status": status, "phase": "implement",
                    "plan": plan, "plan_version": orc.content_hash(plan),
                    "plan_revision": 1, "active_job": job})
                orc.save(self.rundir, self.state)
                recap = orc.recap_run("test-run00", detail="quick")
                text = "\n" + recap["text"]
                self.assertIn("\nNext: ", text)
                self.assertIn("\nRecovery: ", text)
                self.assertIn("\nUsage: ", text)
                self.assertLessEqual(len(recap["text"].splitlines()), 12)
                if status == "uncertain":
                    self.assertIn("State is uncertain", recap["text"])


if __name__ == "__main__":
    unittest.main()
