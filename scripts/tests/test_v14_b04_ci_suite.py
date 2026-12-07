"""v1.4 B04: the documented local gate matches CI's required jobs.

The archived suites are the ones the v1.3 reduction removed from discovery, so
a plain ``unittest discover -s scripts/tests`` cannot prove the required gate.
These tests keep the companion command and ``docs/validation.md`` honest.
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
VALIDATION = ROOT / "docs" / "validation.md"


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

    def test_restored_job_ids_are_identical_in_workflow_and_runner(self):
        for test_id in self.runner.RESTORED_TESTS:
            self.assertIn(test_id, self.workflow, test_id)
        workflow_ids = set(re.findall(
            r"test_[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+", self.workflow))
        restored_ids = {test_id for test_id in self.runner.RESTORED_TESTS
                        if not test_id.startswith("test_v125_")}
        self.assertTrue(restored_ids.issubset(workflow_ids),
                        restored_ids - workflow_ids)

    def test_required_pythonpath_matches_the_workflow(self):
        self.assertIn("PYTHONPATH: scripts:scripts/tests:scripts/tests_archive",
                      self.workflow)
        self.assertEqual(self.runner.ARCHIVE_PYTHONPATH,
                         "scripts:scripts/tests:scripts/tests_archive")

    def test_fallback_authority_job_is_present(self):
        self.assertIn("test_v125_fallback_authority", self.workflow)
        steps = self.runner._steps("fallback-authority", ROOT / "tmp")
        commands = [" ".join(step[1]) for step in steps]
        self.assertTrue(any("test_v125_fallback_authority" in command
                            for command in commands))

    def test_deterministic_job_runs_discovery_and_hermetic_checks(self):
        steps = self.runner._steps("deterministic", ROOT / "tmp")
        commands = [" ".join(step[1]) for step in steps]
        self.assertTrue(any("unittest discover -s scripts/tests" in command
                            for command in commands))
        self.assertTrue(any("test_orchestrator.py" in command
                            for command in commands))
        self.assertTrue(any("test_batch1_corrections.py" in command
                            for command in commands))

    def test_validation_names_the_ci_equivalent_command(self):
        text = VALIDATION.read_text(encoding="utf-8")
        self.assertIn("scripts/run_ci_suite.py", text)
        self.assertIn("restored", text)
        self.assertIn("fallback-authority", text)


class RecapNextLineTests(unittest.TestCase):
    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

    def _plan(self):
        return {"contract_version": 2, "status": "complete", "summary": "plan",
                "invariants": ["Keep behavior"], "blocker": "",
                "batches": [{"title": "batch", "goal": "change",
                             "acceptance": ["done"], "checks": [["true"]],
                             "risk": "ordinary"}]}

    def test_normal_quick_recap_keeps_next_and_recovery(self):
        plan = self._plan()
        self.state.update({
            "status": "running", "phase": "implement",
            "plan": plan, "plan_version": orc.content_hash(plan),
            "plan_revision": 1, "active_job": None})
        orc.save(self.rundir, self.state)
        recap = orc.recap_run("test-run00", detail="quick")
        self.assertIn("\nNext: ", "\n" + recap["text"])
        self.assertIn("\nRecovery: ", "\n" + recap["text"])
        self.assertLessEqual(len(recap["text"].splitlines()), 12)

    def test_uncertain_quick_recap_keeps_next_and_recovery(self):
        plan = self._plan()
        self.state.update({
            "status": "uncertain", "phase": "implement",
            "plan": plan, "plan_version": orc.content_hash(plan),
            "plan_revision": 1, "active_job": {"id": "job1",
                                               "status": "uncertain"}})
        orc.save(self.rundir, self.state)
        recap = orc.recap_run("test-run00", detail="quick")
        self.assertIn("\nNext: ", "\n" + recap["text"])
        self.assertIn("\nRecovery: ", "\n" + recap["text"])
        self.assertIn("State is uncertain", recap["text"])
        self.assertLessEqual(len(recap["text"].splitlines()), 12)


if __name__ == "__main__":
    unittest.main()
