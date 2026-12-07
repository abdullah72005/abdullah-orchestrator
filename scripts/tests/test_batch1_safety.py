"""Batch 1 regression tests: fail-closed ownership, interruption, Explorer policy."""
from __future__ import annotations

import concurrent.futures
import contextlib
import io
import json
import os
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import test_orchestrator as baseline

orc = baseline.orc


class Batch1Safety(unittest.TestCase):
    def setUp(self):
        baseline.ControlTests.setUp(self)
        baseline.fast_route_resolution(self)
        self.state_patch = patch.object(orc, "DEFAULT_STATE", self.root / "runs")
        self.state_patch.start()
        self.addCleanup(self.state_patch.stop)

    def _save(self):
        orc.save(self.rundir, self.state)

    def _sleeping_process(self, code="import time; time.sleep(30)"):
        return subprocess.Popen([sys.executable, "-c", code], start_new_session=True)

    def _repo(self, name):
        base = self.root / name
        base.mkdir(parents=True, exist_ok=True)
        return baseline.setup_repo(base)

    def _check_identity(self, proc):
        ident = orc.process_identity(proc.pid)
        self.assertIsNotNone(ident)
        return ident

    def _create(self, project, root, **kwargs):
        with patch.object(orc, "DEFAULT_STATE", root):
            return orc.create_run(project=str(project), goal="batch1", host="codex",
                                  skip_doctor=True, **kwargs)

    # ------------------------------------------------------------------
    # AO-01: unverified verification interruption must not be resumable
    # ------------------------------------------------------------------

    def test_unverified_interrupt_identity_stays_uncertain(self):
        self.state["active_check"] = {
            "argv": ["true"], "log": str(self.rundir / "check.log"),
            "candidate_hash": "candidate",
        }
        self._save()
        result = orc.interrupt_run("test-run00", "test interruption")
        self.assertFalse(result["termination"]["stopped"])
        saved = orc.read_json(self.rundir / "state.json")
        self.assertEqual(saved["status"], "uncertain")
        self.assertIsNotNone(saved["active_check"])
        self.assertIn("no_process_identity",
                      json.dumps(saved["interruptions"][-1]["termination"]))
        with self.assertRaisesRegex(RuntimeError, "Uncertain"):
            orc.resume_run("test-run00")

        proc = self._sleeping_process()
        try:
            ident = self._check_identity(proc)
            self.state.update(status="running", active_check={
                "argv": ["true"], "log": str(self.rundir / "check.log"),
                "candidate_hash": "candidate",
                "pid": proc.pid, "pid_start": ident["pid_start"] + 1,
                "pgid": ident["pgid"], "sid": ident["sid"], "process": ident,
            })
            self._save()
            result = orc.interrupt_run("test-run00", "test interruption")
            self.assertFalse(result["termination"]["stopped"])
            saved = orc.read_json(self.rundir / "state.json")
            self.assertEqual(saved["status"], "uncertain")
            self.assertIsNotNone(saved["active_check"])
        finally:
            proc.kill()
            proc.wait(timeout=5)

    # ------------------------------------------------------------------
    # AO-02: one non-final run per checkout
    # ------------------------------------------------------------------

    def test_checkout_lease_is_exclusive(self):
        project = self._repo("exclusive-project")
        root = self.root / "exclusive-runs"
        first_id, _folder, first = self._create(project, root)
        self.assertEqual(first["project_lease"]["checkout_key"],
                         orc.checkout_identity(project)["key"])
        with self.assertRaises(orc.CheckoutOwnedError) as caught:
            self._create(project, root)
        self.assertIn(first_id, str(caught.exception))
        link = self.root / "project-link"
        link.symlink_to(project, target_is_directory=True)
        with self.assertRaises(orc.CheckoutOwnedError):
            self._create(link, root)

        concurrent_project = self._repo("concurrent-project")
        concurrent_root = self.root / "concurrent-runs"
        def start(index):
            try:
                return ("ok", orc.create_run(project=str(concurrent_project),
                                             goal=f"goal-{index}", host="codex",
                                             skip_doctor=True)[0])
            except Exception as exc:
                return ("error", type(exc).__name__ + ": " + str(exc))
        with patch.object(orc, "DEFAULT_STATE", concurrent_root):
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                results = [future.result() for future in
                           [pool.submit(start, 0), pool.submit(start, 1)]]
        winners = [value for status, value in results if status == "ok"]
        errors = [value for status, value in results if status == "error"]
        self.assertEqual(len(winners), 1, results)
        self.assertEqual(len(errors), 1, results)
        self.assertIn(winners[0], errors[0])
        self.assertNotIn("corrupt", errors[0].lower())

    def test_final_status_releases_checkout(self):
        project = self._repo("release-project")
        root = self.root / "release-runs"
        first_id, folder, _state = self._create(project, root)
        with patch.object(orc, "DEFAULT_STATE", root):
            _folder, saved = orc.load(first_id)
            saved["status"] = "complete"
            orc.save(folder, saved)
            second_id, _folder2, _state2 = orc.create_run(
                project=str(project), goal="second", host="codex", skip_doctor=True)
        self.assertNotEqual(first_id, second_id)

    def test_unfinished_or_uncertain_check_holds_lease(self):
        for status in ("uncertain", "complete"):
            with self.subTest(status=status):
                project = self._repo(f"holds-{status}-project")
                root = self.root / f"holds-{status}-runs"
                first_id, folder, _state = self._create(project, root)
                with patch.object(orc, "DEFAULT_STATE", root):
                    _folder, saved = orc.load(first_id)
                    saved.update(status=status, active_check={"argv": ["true"]})
                    orc.save(folder, saved)
                    with self.assertRaises(orc.CheckoutOwnedError):
                        orc.create_run(project=str(project), goal="second", host="codex",
                                       skip_doctor=True)

    # ------------------------------------------------------------------
    # AO-07: guarded verification in the legacy non-interactive mode
    # ------------------------------------------------------------------

    def test_guarded_timeout_records_identity_and_reconciles(self):
        self.state["interactive"] = False
        batch = {"title": "check", "checks": [[
            sys.executable, "-c", "import time; time.sleep(2)"]]}
        self.cfg["limits"]["max_check_seconds"] = 0.2
        with self.assertRaises(TimeoutError):
            orc.run_checks(self.rundir, self.state, self.cfg, self.project, batch)
        saved = orc.read_json(self.rundir / "state.json")
        check = saved["active_check"]
        self.assertIsNotNone(check.get("pid"))
        self.assertIsNotNone(check.get("sid"))
        self.assertTrue(orc.terminate_identity(check, grace=2)["stopped"])
        saved["status"] = "uncertain"
        orc.save(self.rundir, saved)
        result = orc.reconcile_run("test-run00")
        self.assertEqual(result["status"], "paused")
        self.assertIsNone(orc.read_json(self.rundir / "state.json")["active_check"])

    # ------------------------------------------------------------------
    # INC-01: nested Explorer dispatch is policy-gated
    # ------------------------------------------------------------------

    def test_explorer_policy_gates_context_and_creation(self):
        self.assertNotIn("explorer_policy", self.state)
        self.assertEqual(orc.explorer_policy_for(self.state), "none")
        context = orc.architect_context(self.rundir, self.state, "plan")
        self.assertIsNone(context["explorer_dispatch"])
        self.state["explorer_policy"] = "on_demand"
        plan = orc.architect_context(self.rundir, self.state, "plan")
        decision = orc.architect_context(self.rundir, self.state, "decision")
        self.assertIsNotNone(plan["explorer_dispatch"])
        self.assertIn("--parent-job __ABDULLAH_PARENT_JOB__", plan["explorer_dispatch"])
        self.assertIsNone(decision["explorer_dispatch"])
        for index, kwargs in enumerate((
                {}, {"allow_explorer": True}, {"require_explorer": True})):
            with self.subTest(kwargs=kwargs):
                project = self._repo(f"policy-project-{index}")
                root = self.root / f"policy-runs-{index}"
                with patch.object(orc, "DEFAULT_STATE", root):
                    _id, _folder, state = orc.create_run(
                        project=str(project), goal="x", host="codex",
                        skip_doctor=True, **kwargs)
                expected = "on_demand" if kwargs.get("allow_explorer") else (
                    "required" if kwargs.get("require_explorer") else "none")
                self.assertEqual(state["explorer_policy"], expected)

    def _explorer_args(self, **overrides):
        values = {"run": "test-run00", "task": "inspect", "parent_job": "parent-job"}
        values.update(overrides)
        return SimpleNamespace(**values)

if __name__ == "__main__":
    unittest.main()
