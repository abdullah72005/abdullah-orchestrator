"""Acceptance-blocking corrections for Batch 1 (review P0/P1)."""
from __future__ import annotations

import concurrent.futures
import contextlib
import io
import os
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import test_orchestrator as baseline

orc = baseline.orc


class Batch1Corrections(unittest.TestCase):
    def setUp(self):
        baseline.ControlTests.setUp(self)
        baseline.fast_route_resolution(self)
        self.runs = self.root / "runs"

    def tearDown(self):
        # Deliberate survivor fixtures must not leak into the next module.
        for run_id in ("test-run00", "other-run"):
            for stat in orc._processes_for_run(run_id):
                if stat.get("pid") in {os.getpid(), os.getppid()}:
                    continue
                try:
                    os.kill(stat["pid"], signal.SIGKILL)
                except OSError:
                    pass
        baseline.ControlTests.tearDown(self)

    def _repo(self, name):
        base = self.root / name
        base.mkdir(parents=True, exist_ok=True)
        return baseline.setup_repo(base)

    def _sleep(self, code="import time; time.sleep(30)"):
        return subprocess.Popen([sys.executable, "-c", code], start_new_session=True)

    def _identity(self, proc):
        ident = orc.process_identity(proc.pid)
        self.assertIsNotNone(ident)
        return ident

    def _save(self, state=None, folder=None):
        orc.save(folder or self.rundir, state or self.state)

    def _conflicting_run(self, root, run_id="other-run-01", status="running"):
        folder = root / run_id
        folder.mkdir(parents=True, exist_ok=True)
        state = dict(self.state)
        state.update(id=run_id, project=str(self.project), status=status,
                     phase="plan", plan=None, active_job=None, active_check=None)
        orc.atomic_json(folder / "state.json", state)
        return folder, state

    # ------------------------------------------------------------------
    # P0-1: every execution path enforces checkout ownership
    # ------------------------------------------------------------------

    def test_checkout_conflict_refused_across_entry_points(self):
        self._conflicting_run(self.runs)
        before = (self.rundir / "state.json").read_bytes()
        def fake_advance(run_dir, state, cfg):
            state["status"] = "complete"
        with patch.object(orc, "advance", side_effect=fake_advance) as advance, \
                contextlib.redirect_stdout(io.StringIO()) as out:
            orc.serve("test-run00")
        advance.assert_not_called()
        self.assertIn("checkout_conflict", out.getvalue())
        self.assertEqual((self.rundir / "state.json").read_bytes(), before)
        with self.assertRaises(orc.CheckoutOwnedError):
            orc.advance(self.rundir, self.state, self.cfg)
        self.state["status"] = "paused"
        self._save()
        with patch.object(orc, "detach") as detach:
            with self.assertRaises(orc.CheckoutOwnedError):
                orc.modify("test-run00", "resume")
            detach.assert_not_called()
        self.state["status"] = "awaiting_plan_approval"
        self._save()
        with self.assertRaises(orc.CheckoutOwnedError):
            orc.modify_locked(self.rundir, self.state, "test-run00", "approve-plan")
        self.state["status"] = "blocked"
        self.state["phase"] = "implement"
        self._save()
        with self.assertRaises(orc.CheckoutOwnedError):
            orc.modify_locked(self.rundir, self.state, "test-run00", "approve-fallback",
                              role="implementer")
        self.state.update(explorer_policy="on_demand", status="running", phase="plan",
                          active_job={"id": "parent-job", "role": "architect",
                                      "status": "running"})
        with patch.object(orc, "load", return_value=(self.rundir, self.state)), \
                patch.object(orc, "call_model") as call:
            with self.assertRaises(orc.CheckoutOwnedError):
                orc.explore(SimpleNamespace(run="test-run00", task="inspect",
                                            parent_job="parent-job"))
            call.assert_not_called()

    def test_stage_conflict_is_actionable_and_not_stage_loop(self):
        self._conflicting_run(self.runs)
        result = orc.stage_run("test-run00")
        self.assertFalse(result["ok"])
        self.assertIn("other-run-01", result["error"])
        self.assertIn("retire", result["error"])
        self.assertEqual(result["next_action"], "orchestrator_runs")
        self.assertEqual(result["next"]["action"], "orchestrator_runs")
        self.assertEqual(result["status"], "checkout_conflict")

    # ------------------------------------------------------------------
    # P0-2: explicit retirement and conflict resolution
    # ------------------------------------------------------------------

    def test_retire_inactive_run_preserves_artifacts_and_releases_lease(self):
        project = self._repo("retire-project")
        root = self.root / "retire-runs"
        with patch.object(orc, "DEFAULT_STATE", root):
            run_id, folder, state = orc.create_run(project=str(project), goal="x",
                                                   host="codex", skip_doctor=True)
            artifact = folder / "jobs" / "report.json"
            artifact.parent.mkdir(parents=True, exist_ok=True)
            artifact.write_text('{"keep":true}')
            before_artifact = artifact.read_bytes()
            state.update(status="blocked", completed_jobs=[{"id": "done"}],
                         accepted_batches=[{"index": 0}])
            orc.save(folder, state)
            result = orc.retire_run(run_id, "abandon remaining work", "no further work")
            self.assertEqual(result["status"], "cancelled")
            saved = orc.read_json(folder / "state.json")
            self.assertEqual(saved["retirement"]["mode"], "administrative_abandonment")
            self.assertEqual(saved["completed_jobs"], [{"id": "done"}])
            self.assertEqual(artifact.read_bytes(), before_artifact)
            self.assertFalse((orc.leases_root() / f"{orc.checkout_identity(project)['key']}.json").exists())

    def test_retire_refuses_unproven_or_live_work(self):
        proc = self._sleep()
        try:
            ident = self._identity(proc)
            self.state["active_job"] = {"id": "live", "role": "implementer",
                                        "status": "running", **ident}
            self._save()
            with self.assertRaisesRegex(RuntimeError, "not proven stopped"):
                orc.retire_run("test-run00", "reason", "ack")
        finally:
            proc.kill()
            proc.wait(timeout=5)

        marked = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                                  start_new_session=True,
                                  env={**os.environ, "ABDULLAH_RUN_ID": "test-run00"})
        try:
            self.state["active_job"] = None
            self._save()
            with self.assertRaisesRegex(RuntimeError, "run identity"):
                orc.retire_run("test-run00", "reason", "ack")
        finally:
            marked.kill()
            marked.wait(timeout=5)

        self.state["active_check"] = {"argv": ["true"], "log": "log"}
        self._save()
        with self.assertRaisesRegex(RuntimeError, "not proven stopped"):
            orc.retire_run("test-run00", "reason", "ack")

    def test_retire_and_adopt_synthetic_legacy_states(self):
        project = self._repo("legacy-synthetic-project")
        root = self.root / "synthetic-legacy-runs"
        root.mkdir(parents=True)
        names = ("legacy-blocked", "legacy-running")
        for name, status in zip(names, ("blocked", "running")):
            folder = root / name
            folder.mkdir()
            state = dict(self.state)
            state.update(id=name, project=str(project), status=status,
                         phase="plan", plan=None, active_job=None, active_check=None,
                         completed_jobs=[{"id": "completed"}],
                         accepted_batches=[{"index": 0}])
            orc.atomic_json(folder / "state.json", state)
            (folder / "artifact.txt").write_text("preserved")
        with patch.object(orc, "DEFAULT_STATE", root):
            retired = orc.retire_run(names[0], "superseded synthetic run",
                                     "abandon blocked plan; preserve reports")
            self.assertEqual(retired["status"], "cancelled")
            adopted = orc.adopt_run(names[1])
            self.assertTrue(adopted["ok"])
        for name in names:
            self.assertEqual((root / name / "artifact.txt").read_text(), "preserved")
        self.assertTrue((root / names[0] / "state.json").is_file())
        self.assertTrue((root / names[1] / "state.json").is_file())

    def _readable_owner(self, project, run_id, status, active_job=None,
                        active_check=None):
        root = Path(orc.DEFAULT_STATE)
        folder = root / run_id
        folder.mkdir(parents=True, exist_ok=True)
        state = dict(self.state)
        state.update(id=run_id, project=str(project), status=status, phase="plan",
                     active_job=active_job, active_check=active_check)
        orc.atomic_json(folder / "state.json", state)
        identity = orc.checkout_identity(project)
        record = {"run_id": run_id, "lease_id": "x", "project": str(project),
                  "checkout_key": identity["key"], "inode": identity["inode"],
                  "status": "active", "owner_pid": os.getpid(), "created_at": orc.now()}
        orc.atomic_json(orc._lease_path(identity["key"]), record)
        return folder, state, record

    def test_checkout_recover_releases_final_owner_and_orphan(self):
        project = self._repo("recover-final-project")
        folder, _state, _record = self._readable_owner(project, "final-owner", "complete")
        result = orc.checkout_recover(project, "final-owner", "owner complete",
                                      "inspected final state and no active work")
        self.assertTrue(result["ok"])
        self.assertFalse(orc._lease_path(orc.checkout_identity(project)["key"]).exists())
        self.assertTrue((folder / "state.json").exists())

        orphan_project = self._repo("orphan-project")
        identity = orc.checkout_identity(orphan_project)
        dead = baseline.dead_process_identity()
        record = {"run_id": "orphan-run", "lease_id": "x", "project": str(orphan_project),
                  "checkout_key": identity["key"], "inode": identity["inode"],
                  "status": "initializing", "owner_pid": dead["pid"],
                  "owner_identity": dead, "created_at": orc.now()}
        orc.atomic_json(orc._lease_path(identity["key"]), record)
        result = orc.checkout_recover(orphan_project, "orphan-run", "owner vanished",
                                      "inspected no state and no process")
        self.assertTrue(result["ok"])
        self.assertFalse(orc._lease_path(identity["key"]).exists())
        self.assertTrue(Path(result["audit"]).is_file())

    def test_checkout_recover_refusals(self):
        project = self._repo("recover-nonfinal-project")
        self._readable_owner(project, "blocked-owner", "blocked")
        with self.assertRaisesRegex(RuntimeError, "not final"):
            orc.checkout_recover(project, "blocked-owner", "reason", "ack")

        active_project = self._repo("recover-final-active-project")
        dead = baseline.dead_process_identity()
        active = {"id": "job", "role": "implementer", "status": "running",
                  "pid": dead["pid"], "pid_start": dead.get("pid_start")}
        self._readable_owner(active_project, "final-active", "complete", active_job=active)
        with self.assertRaisesRegex(RuntimeError, "active"):
            orc.checkout_recover(active_project, "final-active", "reason", "ack")

        live_project = self._repo("live-owner-project")
        identity = orc.checkout_identity(live_project)
        proc = self._sleep()
        try:
            proc_ident = self._identity(proc)
            record = {"run_id": "live-owner", "lease_id": "x", "project": str(live_project),
                      "checkout_key": identity["key"], "inode": identity["inode"],
                      "status": "initializing", "owner_pid": proc.pid,
                      "owner_identity": proc_ident, "created_at": orc.now()}
            orc.atomic_json(orc._lease_path(identity["key"]), record)
            with self.assertRaisesRegex(RuntimeError, "still alive"):
                orc.checkout_recover(live_project, "live-owner", "reason", "ack")
        finally:
            proc.kill()
            proc.wait(timeout=5)

    def test_conflict_advice_is_actionable(self):
        advice = orc._conflict_resolution("owner-run", "new-run", "initializing")
        self.assertIn("Retry", advice)
        self.assertNotIn("orchestrator.py retire", advice)
        self.assertNotIn("orchestrator.py adopt", advice)
        orphaned = orc._conflict_resolution("owner", "new-run", "orphaned")
        self.assertIn("checkout-recover --project <project>", orphaned)

    def test_read_only_paths_do_not_create_registry(self):
        project = self._repo("status-project")
        with patch.object(orc, "DEFAULT_STATE", self.root / "status-runs"):
            result = orc.checkout_status(project)
            self.assertTrue(result["ok"])
            self.assertFalse(orc.leases_root().exists())
        for status in ("paused", "complete"):
            with self.subTest(status=status):
                root = self.root / f"no-side-effect-{status}"
                folder = root / "phase-run"
                folder.mkdir(parents=True)
                state = dict(self.state)
                state.update(id="phase-run", status=status, project=str(self.project),
                             active_job=None, active_check=None)
                orc.atomic_json(folder / "state.json", state)
                with patch.object(orc, "DEFAULT_STATE", root):
                    orc.stage_run("phase-run")
                self.assertFalse(orc.leases_root().exists())

    # ------------------------------------------------------------------
    # P0-3: initializing, orphaned, and concurrent admission
    # ------------------------------------------------------------------

    def test_initializing_and_orphaned_lease_records(self):
        project = self._repo("init-project")
        identity = orc.checkout_identity(project)
        live = self._sleep()
        try:
            record = {"run_id": "init-owner", "lease_id": "x", "project": str(project),
                      "checkout_key": identity["key"], "inode": identity["inode"],
                      "status": "initializing", "owner_pid": live.pid,
                      "owner_identity": self._identity(live), "created_at": orc.now()}
            orc.atomic_json(orc._lease_path(identity["key"]), record)
            with self.assertRaises(orc.CheckoutOwnedError) as caught:
                orc.acquire_checkout_lease(project, "new-run")
            self.assertEqual(caught.exception.state, "initializing")
            self.assertIn("retry", str(caught.exception).lower())
        finally:
            live.kill()
            live.wait(timeout=5)

        orphan_project = self._repo("orphan-record-project")
        orphan_identity = orc.checkout_identity(orphan_project)
        dead = baseline.dead_process_identity()
        record = {"run_id": "orphan-owner", "lease_id": "x", "project": str(orphan_project),
                  "checkout_key": orphan_identity["key"], "inode": orphan_identity["inode"],
                  "status": "initializing", "owner_pid": dead["pid"],
                  "owner_identity": dead, "created_at": orc.now()}
        orc.atomic_json(orc._lease_path(orphan_identity["key"]), record)
        with self.assertRaises(orc.CheckoutOwnedError) as caught:
            orc.acquire_checkout_lease(orphan_project, "new-run")
        self.assertEqual(caught.exception.state, "orphaned")
        self.assertIn("checkout-recover", str(caught.exception))

    # ------------------------------------------------------------------
    # P0-4: crash windows and launch identity
    # ------------------------------------------------------------------

    def test_job_identity_merges_launch_record(self):
        launch = self.root / "launch.json"
        ident = orc.process_identity(os.getpid())
        orc.atomic_json(launch, {"phase": "running", "guard": ident,
                                 "guard_pid": os.getpid()})
        merged = orc.job_identity({"launch_file": str(launch)})
        self.assertEqual(merged["pid"], ident["pid"])
        self.assertEqual(merged["pid_start"], ident["pid_start"])

    def _missing_tracker(self):
        tracker = self.rundir / "explorations" / "tracker"
        tracker.mkdir(parents=True)
        orc.atomic_json(tracker / "state.json", {
            "host": "codex", "project": str(self.project),
            "active_job": {"id": "e-broken", "role": "explorer", "kind": "explorer",
                           "launch_file": str(self.root / "missing-explorer-launch.json"),
                           "status": "running"},
            "completed_jobs": [], "failed_jobs": [], "explorer_calls": 1})
        return tracker

    def test_reconcile_launch_missing_requires_evidence_and_audits(self):
        self.state["active_check"] = {"argv": ["true"], "log": "log",
                                      "launch_file": str(self.root / "missing-launch.json")}
        self.state["status"] = "uncertain"
        self._save()
        with self.assertRaisesRegex(RuntimeError, "launch-missing"):
            orc.reconcile_run("test-run00")
        with self.assertRaisesRegex(RuntimeError, "requires --evidence"):
            orc.reconcile_run("test-run00", launch_missing=True, evidence="")
        result = orc.reconcile_run("test-run00", launch_missing=True,
                                   evidence="inspected: no launch file, no matching process")
        self.assertEqual(result["status"], "paused")
        self.assertIsNone(orc.read_json(self.rundir / "state.json")["active_check"])
        audits = list((self.rundir / "jobs").glob("reconciliation-launch-*.json"))
        self.assertTrue(audits)

        tracker = self._missing_tracker()
        with self.assertRaisesRegex(RuntimeError, "launch-missing"):
            orc.reconcile_explorer("test-run00")
        orc.reconcile_explorer("test-run00", launch_missing=True,
                               evidence="inspected: no launch file or process")
        self.assertIsNone(orc.read_json(tracker / "state.json")["active_job"])

    def test_crash_before_identity_recovers_from_launch_file(self):
        batch = {"title": "check", "checks": [[sys.executable, "-c",
                                              "import time; time.sleep(1)"]]}
        real_wait = orc._wait_launch
        def wait_but_do_not_record(path, timeout=2.0):
            real_wait(path, timeout)
            return None
        with patch.object(orc, "_wait_launch", side_effect=wait_but_do_not_record), \
                patch.object(orc, "process_identity", return_value=None), \
                patch.object(orc, "_run_cancel_action",
                             side_effect=KeyboardInterrupt("crash")):
            with self.assertRaises(KeyboardInterrupt):
                orc.run_checks(self.rundir, self.state, self.cfg, self.project, batch)
        saved = orc.read_json(self.rundir / "state.json")
        check = saved["active_check"]
        self.assertTrue(check.get("launch_file"))
        merged = orc.job_identity(check)
        self.assertIsNotNone(merged.get("pid_start"))
        saved["status"] = "uncertain"
        orc.save(self.rundir, saved)
        result = orc.reconcile_run("test-run00")
        self.assertEqual(result["status"], "paused")

        fake = self.root / "codex"
        fake.write_text("#!/bin/sh\nsleep 1\n")
        fake.chmod(0o755)
        self.state.update(status="running", phase="plan", active_job=None, active_check=None)
        orc.save(self.rundir, self.state)
        with patch.dict(os.environ, {"PATH": str(self.root) + ":" + os.environ["PATH"],
                                     "OPENAI_API_KEY": ""}), \
                patch.object(orc, "_wait_launch", side_effect=wait_but_do_not_record), \
                patch.object(orc, "process_identity", return_value=None), \
                patch.object(orc, "_run_cancel_action",
                             side_effect=KeyboardInterrupt("crash")):
            with self.assertRaises(KeyboardInterrupt):
                orc.call_model(self.rundir, self.state, self.cfg, "architect",
                               "plan", "prompt", self.project)
        saved = orc.read_json(self.rundir / "state.json")
        job = saved["active_job"]
        self.assertTrue(job.get("launch_file"))
        merged = orc.job_identity(job)
        self.assertIsNotNone(merged.get("pid_start"))
        saved["status"] = "uncertain"
        orc.save(self.rundir, saved)
        result = orc.reconcile_run("test-run00")
        self.assertEqual(result["status"], "paused")

        tracker = self.rundir / "explorations" / "tracker"
        tracker.mkdir(parents=True)
        dead = baseline.dead_process_identity()
        launch = tracker / "launch.json"
        orc.atomic_json(launch, {"phase": "running", "guard": dead,
                                 "guard_pid": dead["pid"]})
        orc.atomic_json(tracker / "state.json", {
            "host": "codex", "project": str(self.project),
            "active_job": {"id": "e-dead", "role": "explorer", "kind": "explorer",
                           "launch_file": str(launch), "status": "running"},
            "completed_jobs": [], "failed_jobs": [], "explorer_calls": 1})
        orc.reconcile_explorer("test-run00")
        self.assertIsNone(orc.read_json(tracker / "state.json")["active_job"])

    # ------------------------------------------------------------------
    # P0-6: escaped verification processes
    # ------------------------------------------------------------------

    def test_double_fork_setsid_escape_is_detected_and_fails_verification(self):
        code = (
            "import os, time\n"
            "if os.fork() == 0:\n"
            "    os.setsid()\n"
            "    if os.fork() == 0:\n"
            "        time.sleep(30)\n"
            "    os._exit(0)\n"
            "os._exit(0)\n"
        )
        batch = {"title": "escape", "checks": [[sys.executable, "-c", code]]}
        evidence = orc.run_checks(self.rundir, self.state, self.cfg, self.project, batch)
        self.assertFalse(evidence["passed"])
        self.assertIn("escaped execution", evidence.get("error", ""))
        containment = evidence["containment"][0]
        escaped = containment["escaped_processes"]
        self.assertTrue(escaped)
        for item in escaped:
            try:
                os.kill(item["pid"], signal.SIGKILL)
            except OSError:
                pass
        time.sleep(0.2)
        self.assertTrue(all(not orc._identity_alive({"pid": item["pid"],
                                                     "pid_start": item["starttime"]})
                            for item in escaped))

    # ------------------------------------------------------------------
    # P1 Explorer details
    # ------------------------------------------------------------------

    def test_explorer_environment_mismatch_is_refused(self):
        self.state.update(explorer_policy="on_demand", status="running", phase="plan",
                          active_job={"id": "parent-job", "role": "architect",
                                      "status": "running"})
        args = SimpleNamespace(run="test-run00", task="inspect", parent_job="parent-job")
        with patch.object(orc, "load", return_value=(self.rundir, self.state)), \
                patch.dict(os.environ, {"ABDULLAH_PARENT_JOB": "different-job"}), \
                patch.object(orc, "call_model") as call:
            with self.assertRaisesRegex(RuntimeError, "disagrees"):
                orc.explore(args)
            call.assert_not_called()
        base_env = {"ABDULLAH_PARENT_JOB": "parent-job", "ABDULLAH_STAGE": "plan"}
        with patch.object(orc, "load", return_value=(self.rundir, self.state)), \
                patch.dict(os.environ, {**base_env, "ABDULLAH_RUN_ID": "other-run"}):
            with self.assertRaisesRegex(RuntimeError, "different run"):
                orc.explore(args)
        with patch.object(orc, "load", return_value=(self.rundir, self.state)), \
                patch.dict(os.environ, {**base_env, "ABDULLAH_RUN_ID": "test-run00",
                                        "ABDULLAH_STAGE": "decision"}):
            with self.assertRaisesRegex(RuntimeError, "does not match run phase"):
                orc.explore(args)

    def test_concurrent_explorer_dispatch_and_budget(self):
        self.state.update(explorer_policy="on_demand", status="running", phase="plan",
                          active_job={"id": "parent-job", "role": "architect",
                                      "status": "running"})
        report = {"status": "complete", "summary": "ok", "files": [], "tests": [],
                  "evidence": [], "unknowns": [], "blocker": ""}
        def fake_call(*args, **kwargs):
            time.sleep(0.2)
            return report, {"id": "e1"}
        def call_explore():
            try:
                orc.explore(SimpleNamespace(run="test-run00", task="inspect",
                                            parent_job="parent-job"))
                return "ok"
            except Exception as exc:
                return str(exc)
        with patch.object(orc, "load", return_value=(self.rundir, self.state)), \
                patch.object(orc, "call_model", side_effect=fake_call), \
                contextlib.redirect_stdout(io.StringIO()):
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                results = [future.result() for future in
                           [pool.submit(call_explore), pool.submit(call_explore)]]
        self.assertEqual(sum(1 for item in results if item == "ok"), 1, results)
        self.assertEqual(sum(1 for item in results if item != "ok"), 1, results)
        tracker = orc.read_json(self.rundir / "explorations" / "tracker" / "state.json")
        self.assertEqual(tracker.get("explorer_calls"), 1)


if __name__ == "__main__":
    unittest.main()
