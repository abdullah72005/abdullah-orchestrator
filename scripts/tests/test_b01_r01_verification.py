"""Batch 01 R01 plus v1.3.5: ordinary checks are admitted and evidence is bound.

Covers the simplified command decision: an ordinary project check runs by
default and legacy acknowledgement/regex records are diagnostic only; malformed
argv and hard-deny categories still refuse; a legacy operator exception remains
run/plan/project/executable bound; and Docker evidence binds the actual one-off
container and immutable image identity. No real Docker daemon, pull or network
operation is used.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_orchestrator as baseline  # noqa: E402

orc = baseline.orc


def shipped_config():
    return orc.read_json(orc.HERE / "config.example.json")


def plan_with_check(argv):
    return {
        "contract_version": 2, "status": "complete", "summary": "plan",
        "invariants": ["no edits"],
        "batches": [{
            "title": "local check", "goal": "verify", "acceptance": ["works"],
            "checks": [argv], "risk": "ordinary"}],
        "blocker": "",
        "required_exploration": {"job_id": "", "scope_satisfied": True},
    }


class PolicyAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.project = self.root / "project"
        self.project.mkdir()
        (self.project / "scripts" / "tests").mkdir(parents=True)
        (self.project / "scripts" / "tests" / "local_check.py").write_text(
            "print('ok')\n")
        self.argv = [sys.executable, "scripts/tests/local_check.py"]
        self.state = {
            "id": "run-r01", "project": str(self.project),
            "plan_version": "plan-sha", "plan_revision": 2,
            "amendment_epoch": 0, "batch_index": 0,
            "plan": plan_with_check(self.argv),
        }

    def test_legacy_acknowledgement_and_wide_config_regex_are_diagnostic_only(self):
        cfg = shipped_config()
        policy = cfg["verification"]["command_policy"]
        policy["unsafe_acknowledged"] = "I accept unclassified verification commands"
        policy["exceptions"] = [{
            "argv_regex": r".*", "reason": "legacy broad rule",
            "scope": "*", "authorized_by": "legacy-operator"}]
        decision = orc.verification_command_policy(
            self.argv, cfg, project=self.project)
        self.assertTrue(decision["allowed"], decision)
        self.assertEqual(decision["policy"], "ordinary")
        self.assertEqual(decision["rejected_reasons"], [])
        self.assertTrue(decision["legacy_acknowledgement_ignored"])
        self.assertIsNone(decision["exception"])

    def test_routine_check_runs_without_a_proposal_record(self):
        cfg = shipped_config()
        records = orc.ensure_routine_check_exceptions(
            self.state, cfg, self.project)
        self.assertEqual(records, [])
        decision = orc.verification_command_policy(
            self.argv, cfg, project=self.project, state=self.state)
        self.assertTrue(decision["allowed"], decision)
        self.assertIsNone(decision["exception"])

    def test_legacy_exception_binding_stays_strict_but_is_no_longer_required(self):
        cfg = shipped_config()
        record = orc._check_exception_record(
            self.state, self.argv, self.project, reason="exact local check",
            authorized_by="operator", automatic=False)
        self.assertTrue(record["authorizing"])
        self.state["check_exceptions"] = [record]
        decision = orc.verification_command_policy(
            self.argv, cfg, project=self.project, state=self.state)
        # Ordinary checks no longer need the legacy exception, and the record
        # is not reported as an authority source for an admitted command.
        self.assertTrue(decision["allowed"], decision)
        self.assertIsNone(decision["exception"])

        stale_plan = dict(self.state, plan_revision=3)
        self.assertIsNone(orc.run_scoped_check_exception(
            stale_plan, self.argv, self.project))
        changed_executable = json.loads(json.dumps(self.state))
        changed_executable["check_exceptions"][0]["executable"]["sha256"] = "0" * 64
        self.assertIsNone(orc.run_scoped_check_exception(
            changed_executable, self.argv, self.project))

    def test_hard_denied_categories_survive_every_relaxation(self):
        cfg = shipped_config()
        policy = cfg["verification"]["command_policy"]
        policy["unsafe_acknowledged"] = "I accept unclassified verification commands"
        policy["exceptions"] = [{
            "argv_regex": r".*", "reason": "legacy broad rule",
            "scope": "*", "authorized_by": "legacy-operator"}]
        for argv in (["git", "push", "origin", "main"],
                     ["make", "deploy"], ["npm", "publish"],
                     ["rm", "-rf", "/"], ["curl", "https://example.invalid"]):
            with self.subTest(argv=argv):
                decision = orc.verification_command_policy(
                    argv, cfg, project=self.project)
                self.assertFalse(decision["allowed"], decision)
                self.assertTrue(decision["hard_denied"], decision)


class DockerIdentityTests(unittest.TestCase):
    def setUp(self):
        baseline.ControlTests.setUp(self)
        baseline.fast_route_resolution(self)

    def _proof(self, **overrides):
        image_id = "sha256:" + "a" * 64
        proof = {
            "kind": "compose-run", "attested": True,
            "image_id": image_id, "service_image_id": image_id,
            "container_id": "c" * 64, "working_dir": "/workspace",
            "execution_bound": True, "binding_method": "attempt-label",
            "attempt_id": "attempt-1",
            "attempt_label": "abdullah.attempt=attempt-1",
            "service": "web", "source": str(self.project.resolve()),
            "source_mount": {"source": str(self.project.resolve()),
                             "container": "/workspace", "read_only": False},
            "matching_mounts": [{"source": str(self.project.resolve()),
                                 "container": "/workspace",
                                 "read_only": False}],
            "execution_context": {
                "operation": "run", "service": "web",
                "image_id": image_id, "service_image_id": image_id,
                "container_id": "c" * 64, "working_dir": "/workspace",
                "attempt_id": "attempt-1",
                "attempt_label": "abdullah.attempt=attempt-1"},
            "attestation_overrides": [],
        }
        proof.update(overrides)
        return proof

    def _record(self, proof):
        snapshot = orc.source_snapshot(self.project)
        fingerprint = orc.signature(snapshot)
        return {
            "evidence_version": 1,
            "candidate": snapshot, "after": snapshot,
            "candidate_hash": fingerprint, "after_hash": fingerprint,
            "passed": True, "source_unchanged": True,
            "commands": [{
                "argv": ["docker", "compose", "run", "--rm", "web", "pytest"],
                "returncode": 0, "source_proof": proof}],
        }, snapshot, fingerprint

    def test_acceptance_accepts_only_the_bound_container_and_image(self):
        good, snapshot, fingerprint = self._record(self._proof())
        path = self.root / "good-docker.json"
        orc.atomic_json(path, good)
        loaded = orc.load_verification_evidence(
            {"path": str(path), "passed": True,
             "candidate_hash": fingerprint}, snapshot)
        self.assertEqual(loaded["evidence_version"], 1)

        other_image = "sha256:" + "b" * 64
        for label, proof in (
                ("wrong_executed_image",
                 self._proof(image_id=other_image)),
                ("wrong_service_image",
                 self._proof(service_image_id=other_image)),
                ("missing_container", self._proof(container_id=None)),
                ("wrong_context",
                 self._proof(execution_context={
                     "operation": "run", "service": "web",
                     "image_id": "sha256:" + "a" * 64,
                     "service_image_id": "sha256:" + "a" * 64,
                     "container_id": "d" * 64, "working_dir": "/workspace"}))):
            with self.subTest(label=label):
                record, snapshot, fingerprint = self._record(proof)
                path = self.root / f"{label}.json"
                orc.atomic_json(path, record)
                with self.assertRaises(ValueError):
                    orc.load_verification_evidence(
                        {"path": str(path), "passed": True,
                         "candidate_hash": fingerprint}, snapshot)


class MockedSpawnBoundaryTests(unittest.TestCase):
    """Classification still gates the single spawn boundary."""

    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

    def _fake_proc(self):
        class FakeProc:
            pid = os.getpid()
            returncode = 0

            def poll(self):
                return 0

            def wait(self, timeout=None):
                return 0
        return FakeProc()

    def test_ordinary_shell_argv_reaches_spawn_once(self):
        cfg = shipped_config()
        self.state.update({
            "plan": plan_with_check(["bash", "-c", "print('ordinary')"]),
            "plan_version": "ordinary-plan", "plan_revision": 1,
            "amendment_epoch": 0, "batch_index": 0})
        inspection = {"stopped": True, "survivors": [], "reasons": [],
                      "liveness": {"alive": False}}
        with patch.object(orc, "_spawn_guarded",
                          return_value=(self._fake_proc(), None)) as spawn, \
                patch.object(orc, "_wait_launch", return_value=None), \
                patch.object(orc, "process_identity",
                             return_value={"pid": os.getpid(),
                                           "pid_start": 1}), \
                patch.object(orc, "inspect_execution", return_value=inspection):
            evidence = orc.run_checks(
                self.rundir, self.state, cfg, self.project,
                {"title": "ordinary", "checks": [
                    ["bash", "-c", "print('ordinary')"]]})
        spawn.assert_called_once()
        self.assertTrue(evidence["passed"], evidence)

    def test_malformed_argv_is_refused_before_spawn(self):
        cfg = shipped_config()
        with patch.object(orc, "_spawn_guarded") as spawn:
            with self.assertRaisesRegex(RuntimeError, "command policy"):
                orc.run_checks(
                    self.rundir, self.state, cfg, self.project,
                    {"title": "bad", "checks": [["bash", ""]]})
            spawn.assert_not_called()

    def test_exact_operator_exception_reaches_spawn_once(self):
        cfg = shipped_config()
        argv = [sys.executable, "-c", "print('safe local probe')"]
        self.state.update({
            "plan": plan_with_check(argv),
            "plan_version": "exact-plan", "plan_revision": 1,
            "amendment_epoch": 0, "batch_index": 0})
        record = orc._check_exception_record(
            self.state, argv, self.project, reason="exact probe",
            authorized_by="operator", automatic=False)
        self.state["check_exceptions"] = [record]
        orc.save(self.rundir, self.state)
        inspection = {"stopped": True, "survivors": [], "reasons": [],
                      "liveness": {"alive": False}}
        with patch.object(orc, "_spawn_guarded",
                          return_value=(self._fake_proc(), None)) as spawn, \
                patch.object(orc, "_wait_launch", return_value=None), \
                patch.object(orc, "process_identity",
                             return_value={"pid": os.getpid(),
                                           "pid_start": 1}), \
                patch.object(orc, "inspect_execution", return_value=inspection):
            evidence = orc.run_checks(
                self.rundir, self.state, cfg, self.project,
                {"title": "exact", "checks": [argv]})
        spawn.assert_called_once()
        self.assertTrue(evidence["passed"], evidence)
        self.assertEqual(evidence["commands"][0]["source_proof"].get("kind"),
                         "non-compose")


if __name__ == "__main__":
    unittest.main()
