"""v1.3.5: ordinary development keeps moving without weakening hard boundaries.

Covers default command admission, Implementer .env/Docker capability, Docker
launch adaptation, grouped prerequisites, verification-only batches, compatible
OpenCode upgrades, empty-catalogue refresh, stale runtime inputs and material
route drift. No live model, provider, Docker daemon or user state is used.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_orchestrator as baseline  # noqa: E402
import test_v13_ws3_verification as ws3  # noqa: E402

orc = baseline.orc
git_run = ws3.git_run


def shipped_config():
    return orc.read_json(orc.HERE / "config.example.json")


def plan_with(checks, *, verification_only=None, risk="ordinary"):
    return {
        "contract_version": 2, "status": "complete", "summary": "plan",
        "invariants": ["no unrelated edits"],
        "batches": [{
            "title": "local development", "goal": "verify ordinary work",
            "acceptance": ["checks pass"], "checks": checks, "risk": risk,
            "verification_only": verification_only,
            "repeat_checks": None, "writers": None,
            "helper_slices": None, "verification_purpose": None}],
        "blocker": "",
        "required_exploration": {"job_id": "", "scope_satisfied": True},
    }


class OrdinaryCommandTests(unittest.TestCase):
    def policy(self, argv, cfg=None, project=None):
        return orc.verification_command_policy(
            argv, cfg or shipped_config(), project=project)

    def test_ordinary_package_test_repo_shell_and_docker_commands_are_allowed(self):
        for argv in (
                ["npm", "test"],
                ["npm", "run", "build"],
                ["npm", "install"],
                ["pnpm", "install"],
                ["yarn", "add", "left-pad"],
                ["pip", "install", "-r", "requirements.txt"],
                ["python3", "-m", "pip", "install", "requests"],
                ["uv", "sync"],
                ["bash", "-c", "python3 -m pytest -q"],
                ["./scripts/test.sh"],
                ["docker", "compose", "up", "-d", "web"],
                ["docker", "compose", "run", "--rm", "web", "pytest", "-q"],
                ["docker", "compose", "run", "web", "pytest", "-v"],
                ["docker", "compose", "down", "-v"],
                ["make", "test"],
                ["git", "status", "--porcelain"]):
            with self.subTest(argv=argv):
                decision = self.policy(argv)
                self.assertTrue(decision["allowed"], decision)
                self.assertEqual(decision["rejected_reasons"], [])

    def test_malformed_argv_is_actionable_and_hard_denies_still_refuse(self):
        malformed = self.policy(["pytest", ""])
        self.assertFalse(malformed["allowed"], malformed)
        self.assertEqual(malformed["policy"], "malformed")
        self.assertIn("malformed", malformed["rejected_reasons"])
        for argv, category in (
                (["git", "push", "origin", "main"], "push"),
                (["npm", "publish"], "publish_or_release"),
                (["make", "deploy"], "deploy"),
                (["curl", "https://example.invalid"], "network_or_external_write"),
                (["rm", "-rf", "/"], "broad_destructive"),
                (["apt", "install", "curl"], "production_operation"),
                (["kubectl", "apply", "-f", "prod.yaml"], "production_operation")):
            with self.subTest(argv=argv):
                decision = self.policy(argv)
                self.assertFalse(decision["allowed"], decision)
                self.assertEqual(decision["denial"]["category"], category)

    def test_argv_and_executable_identity_are_preserved(self):
        decision = self.policy([sys.executable, "scripts/check.py"])
        self.assertEqual(decision["argv"], [sys.executable, "scripts/check.py"])
        self.assertEqual(decision["executables"][0]["requested"], sys.executable)
        self.assertTrue(decision["executables"][0]["identity"]["sha256"])


class ImplementerCapabilityTests(unittest.TestCase):
    def _effective(self, role, dialect, action, resource):
        profile = orc.opencode_profile(role, dialect)
        if dialect == "v2":
            return orc.v2_effective_permission(
                profile["permissions"], action, resource)
        return orc._v1_effective_permission(profile["permission"], action, resource)

    def test_implementer_can_read_and_edit_env_and_manage_local_docker(self):
        for dialect in ("v1", "v2"):
            with self.subTest(dialect=dialect):
                self.assertTrue(orc.validate_worker_profile("implementer", dialect))
                for action in ("read", "glob", "grep", "edit"):
                    self.assertEqual(
                        self._effective("implementer", dialect, action, ".env"),
                        "allow")
                self.assertEqual(
                    self._effective("implementer", dialect, "read", ".env.example"),
                    "allow")
                # Local setup/cleanup and dependency installation stay usable.
                shell_action = "shell" if dialect == "v2" else "bash"
                self.assertEqual(
                    self._effective("implementer", dialect, shell_action,
                                    "docker compose up -d web"), "allow")
                self.assertEqual(
                    self._effective("implementer", dialect, shell_action,
                                    "docker compose down -v"), "allow")
                self.assertEqual(
                    self._effective("implementer", dialect, shell_action,
                                    "pip install -r requirements.txt"), "allow")
                self.assertEqual(
                    self._effective("implementer", dialect, shell_action,
                                    "apt install curl"), "deny")
                self.assertEqual(
                    self._effective("implementer", dialect, shell_action,
                                    "sudo apt install curl"), "deny")
                self.assertEqual(
                    self._effective("implementer", dialect, shell_action,
                                    "git push origin main"), "deny")

    def test_helpers_and_reviewer_stay_read_only_and_deny_secret_files(self):
        for role in ("explorer", "reviewer"):
            for dialect in ("v1", "v2"):
                with self.subTest(role=role, dialect=dialect):
                    self.assertTrue(orc.validate_worker_profile(role, dialect))
                    for action in ("read", "glob", "grep"):
                        self.assertEqual(
                            self._effective(role, dialect, action, ".env"), "deny")
                        self.assertEqual(
                            self._effective(role, dialect, action,
                                            ".env.example"), "allow")
                    shell_action = "shell" if dialect == "v2" else "bash"
                    self.assertEqual(
                        self._effective(role, dialect, shell_action, "pytest"), "deny")


class DockerLaunchAdaptationTests(unittest.TestCase):
    def test_rm_is_adapted_without_changing_approved_argv_or_test_semantics(self):
        project = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, project, True)
        image_id = "sha256:" + "a" * 64
        base_runner = ws3.DockerEvidenceTests()._compose_runner(project, image_id)
        label_holder = {"label": None}

        def runner(argv, **kwargs):
            result = base_runner(argv, **kwargs)
            if (argv[1:2] == ["inspect"] and label_holder["label"]
                    and isinstance(result.stdout, str)):
                document = json.loads(result.stdout)
                config = document.setdefault("Config", {})
                config.setdefault("Labels", {})["abdullah.attempt"] = (
                    label_holder["label"].split("=", 1)[-1])
                result.stdout = json.dumps(document)
            return result

        planned = ["docker", "compose", "run", "--rm", "web", "pytest", "-q"]
        policy = orc.verification_command_policy(
            planned, shipped_config(), project=project)
        with patch.object(orc, "_docker_probe_binary",
                          return_value=("docker", True)), \
                patch.object(orc.subprocess, "run", side_effect=runner):
            proof, executed = orc.prepare_docker_check(
                project, planned, cfg=shipped_config(), policy=policy)
            label_holder["label"] = proof["attempt_label"]
            proof = orc.finalize_docker_source(proof, project)
        self.assertTrue(proof["attested"], proof)
        self.assertEqual(proof["argv"], planned)
        self.assertEqual(proof["execution"]["plan_argv"], planned)
        self.assertNotIn("--rm", executed)
        self.assertEqual(executed[-2:], ["pytest", "-q"])
        self.assertEqual(proof["launch_adaptation"]["removed"], ["--rm"])
        command = {"argv": planned, "executed_argv": executed,
                   "source_proof": proof}
        self.assertIsNone(orc._docker_evidence_problem(command, project))

    def test_inner_detach_flag_is_preserved_and_actual_detach_is_refused(self):
        project = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, project, True)
        image_id = "sha256:" + "a" * 64
        base_runner = ws3.DockerEvidenceTests()._compose_runner(project, image_id)
        label_holder = {"label": None}

        def runner(argv, **kwargs):
            result = base_runner(argv, **kwargs)
            if (argv[1:2] == ["inspect"] and label_holder["label"]
                    and isinstance(result.stdout, str)):
                document = json.loads(result.stdout)
                config = document.setdefault("Config", {})
                config.setdefault("Labels", {})["abdullah.attempt"] = (
                    label_holder["label"].split("=", 1)[-1])
                result.stdout = json.dumps(document)
            return result

        planned = ["docker", "compose", "run", "--rm", "web", "pytest", "-dT"]
        policy = orc.verification_command_policy(
            planned, shipped_config(), project=project)
        with patch.object(orc, "_docker_probe_binary",
                          return_value=("docker", True)), \
                patch.object(orc.subprocess, "run", side_effect=runner):
            proof, executed = orc.prepare_docker_check(
                project, planned, cfg=shipped_config(), policy=policy)
            label_holder["label"] = proof["attempt_label"]
            proof = orc.finalize_docker_source(proof, project)
        self.assertTrue(proof["attested"], proof)
        self.assertEqual(executed[-1], "-dT")
        self.assertEqual(proof["execution"]["container_command"]["argv"],
                         ["pytest", "-dT"])
        for option in ("--detach", "--detach=true", "--detach=1", "-dT", "-Td"):
            with self.subTest(option=option):
                with patch.object(
                        orc.subprocess, "run",
                        side_effect=AssertionError("must not probe")), \
                        patch.object(orc, "_docker_probe_binary",
                                     side_effect=AssertionError("must not probe")):
                    with self.assertRaisesRegex(RuntimeError, "detach"):
                        orc.prepare_docker_check(
                            project, ["docker", "compose", "run", option,
                                      "web", "pytest"],
                            cfg=shipped_config(), policy=None)
        with patch.object(orc, "_docker_probe_binary",
                          return_value=("docker", True)), \
                patch.object(orc.subprocess, "run", side_effect=runner):
            _proof, executed = orc.prepare_docker_check(
                project, ["docker", "compose", "run", "--detach=false",
                          "web", "pytest"],
                cfg=shipped_config(), policy=None)
        self.assertIn("--detach=false", executed)


class DockerCleanupTests(unittest.TestCase):
    def proof(self, *, attested=True, container_id="c" * 64,
              attempt_id="attempt-1", service="web"):
        return {
            "kind": "compose-run", "attested": attested,
            "container_id": container_id, "attempt_id": attempt_id,
            "attempt_label": f"abdullah.attempt={attempt_id}",
            "service": service, "docker_bin": "docker", "docker_env": {},
            "binding_method": "attempt-label",
            "launch_adaptation": {"removed": ["--rm"]},
            "execution_context": {
                "operation": "run", "container_id": container_id,
                "attempt_id": attempt_id,
                "attempt_label": f"abdullah.attempt={attempt_id}",
                "service": service},
        }

    def test_cleanup_removes_only_the_attested_container(self):
        proof = self.proof()
        calls = []

        def run(argv, **kwargs):
            calls.append(list(argv))
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        with patch.object(orc, "_docker_container_binding",
                          return_value={"container_id": proof["container_id"],
                                        "labels": {
                                            "abdullah.attempt": proof["attempt_id"],
                                            "com.docker.compose.service": "web"}}), \
                patch.object(orc.subprocess, "run", side_effect=run):
            result = orc.cleanup_docker_check(proof, Path("/tmp"))
        self.assertTrue(result["removed"], result)
        self.assertEqual(calls, [["docker", "rm", "-f", proof["container_id"]]])

    def test_cleanup_refuses_unproven_or_mismatched_labels(self):
        with patch.object(orc.subprocess, "run") as run:
            result = orc.cleanup_docker_check(self.proof(attested=False),
                                              Path("/tmp"))
            self.assertFalse(result["removed"])
            self.assertIn("never attested", result["error"])
            run.assert_not_called()
        with patch.object(orc, "_docker_container_binding",
                          return_value={"container_id": "c" * 64,
                                        "labels": {
                                            "abdullah.attempt": "other",
                                            "com.docker.compose.service": "web"}}), \
                patch.object(orc.subprocess, "run") as run:
            result = orc.cleanup_docker_check(self.proof(), Path("/tmp"))
            self.assertFalse(result["removed"])
            self.assertIn("labels do not match", result["error"])
            run.assert_not_called()

    def test_interrupted_attempt_cleanup_uses_the_label_and_keeps_unrelated(self):
        proof = self.proof(attested=False, container_id=None)
        removed = []

        def binding(container_id, **kwargs):
            labels = {"abdullah.attempt": proof["attempt_id"],
                      "com.docker.compose.service": "web"}
            if container_id == "d" * 64:
                labels = {"abdullah.attempt": "someone-else",
                          "com.docker.compose.service": "web"}
            return {"container_id": container_id, "labels": labels}

        def run(argv, **kwargs):
            removed.append(list(argv))
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        with patch.object(orc, "_compose_container_ids",
                          return_value=["c" * 64, "d" * 64]), \
                patch.object(orc, "_docker_container_binding",
                             side_effect=binding), \
                patch.object(orc.subprocess, "run", side_effect=run):
            result = orc.cleanup_docker_attempt(proof, Path("/tmp"))
        self.assertTrue(result["removed"], result)
        self.assertEqual(removed, [["docker", "rm", "-f", "c" * 64]])

    def test_cleanup_error_is_reported_precisely(self):
        proof = self.proof()
        with patch.object(orc, "_docker_container_binding",
                          return_value={"container_id": proof["container_id"],
                                        "labels": {
                                            "abdullah.attempt": proof["attempt_id"],
                                            "com.docker.compose.service": "web"}}), \
                patch.object(orc.subprocess, "run",
                             return_value=subprocess.CompletedProcess(
                                 [], 1, stdout="", stderr="device or resource busy")):
            result = orc.cleanup_docker_check(proof, Path("/tmp"))
        self.assertFalse(result["removed"])
        self.assertIn("device or resource busy", result["error"])


class GroupedPrerequisiteTests(unittest.TestCase):
    def test_missing_executable_and_docker_are_reported_together(self):
        cfg = shipped_config()
        checks = [["definitely-not-a-real-check-xyz", "run"],
                  ["docker", "compose", "run", "--rm", "web", "pytest"]]
        with patch.object(orc.shutil, "which", return_value=None):
            executable = orc._check_executable_problem(checks[0], cfg)
            docker = orc._check_docker_problem(checks[1])
        self.assertIsNotNone(executable)
        self.assertIsNotNone(docker)
        state = {
            "id": "grouped-run", "project": "/tmp/grouped", "phase": "implement",
            "plan": plan_with(checks), "model_routes": {}, "batch_index": 0,
            "check_exceptions": [],
        }
        with patch.object(orc, "route_material_binding_error", return_value=None), \
                patch.object(orc, "_route_executable_problem", return_value=None), \
                patch.object(orc, "validate_worker_profile"), \
                patch.object(orc, "_check_executable_problem",
                             return_value=executable), \
                patch.object(orc, "_check_docker_problem", return_value=docker):
            result = orc.permission_preflight(
                state, cfg, Path("/tmp/grouped"), scope="pending")
        kinds = [item["kind"] for item in result["missing"]]
        self.assertIn("check_executable", kinds)
        self.assertIn("check_docker", kinds)
        self.assertFalse(result["ok"])

    def test_hard_deny_and_malformed_labels_are_distinct_in_preflight(self):
        cfg = shipped_config()
        state = {
            "id": "label-run", "project": "/tmp/label", "phase": "implement",
            "plan": plan_with([["git", "push", "origin", "main"],
                               ["pytest", ""]]),
            "model_routes": {}, "batch_index": 0,
        }
        with patch.object(orc, "route_material_binding_error", return_value=None), \
                patch.object(orc, "_route_executable_problem", return_value=None), \
                patch.object(orc, "validate_worker_profile"), \
                patch.object(orc, "_check_executable_problem", return_value=None), \
                patch.object(orc, "_check_docker_problem", return_value=None):
            result = orc.permission_preflight(
                state, cfg, Path("/tmp/label"), scope="pending")
        items = {item["reason"]: item for item in result["missing"]
                 if item["kind"] == "check_policy"}
        self.assertTrue(any("hard_deny" in reason for reason in items))
        self.assertTrue(any("malformed" in reason for reason in items))
        for reason, item in items.items():
            if "hard_deny" in reason:
                self.assertIn("no exception override", item["resolution"])


class VerificationOnlyTests(unittest.TestCase):
    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

    def test_existing_candidate_reaches_verification_without_a_model_call(self):
        self.state.update({
            "phase": "implement",
            "plan": plan_with([[sys.executable, "-m", "unittest"]],
                              verification_only=True),
            "plan_version": "plan-verify-only", "plan_revision": 1,
            "amendment_epoch": 0, "batch_index": 0,
        })
        with patch.object(orc, "permission_preflight",
                          return_value={"ok": True, "missing": [],
                                        "advisories": []}), \
                patch.object(orc, "call_model",
                             side_effect=AssertionError("no model call")):
            orc.advance(self.rundir, self.state, self.cfg)
        saved = orc.read_json(self.rundir / "state.json")
        self.assertEqual(saved["phase"], "verify")
        self.assertTrue(saved["implementation_job"].startswith("verification-only-"))
        self.assertEqual(saved["implementation"]["files"], [])
        binding = saved["verification_only_candidate"]
        self.assertEqual(binding["candidate_hash"],
                         orc.signature(orc.source_snapshot(self.project)))
        self.assertEqual(binding["plan_version"], "plan-verify-only")

    def _verification_state(self, *, candidate_hash, plan_revision=1):
        self.state.update({
            "phase": "verify",
            "plan": plan_with([[sys.executable, "-m", "unittest"]],
                              verification_only=True),
            "plan_version": "plan-verify-only", "plan_revision": plan_revision,
            "amendment_epoch": 0, "batch_index": 0,
            "verification": None,
            "verification_only_candidate": {
                "version": 1, "candidate_hash": candidate_hash, "head": "head",
                "runtime_inputs_complete": True,
                "plan_version": "plan-verify-only",
                "plan_revision": 1, "amendment_epoch": 0, "batch_index": 0,
                "attested_at": orc.now()},
        })
        orc.save(self.rundir, self.state)

    def _passed_evidence(self):
        current = orc.source_snapshot(self.project, cfg=self.cfg)
        current_hash = orc.signature(current)
        return {"passed": True, "source_unchanged": True, "commands": [],
                "candidate_hash": current_hash, "after_hash": current_hash,
                "error": None}

    def test_verification_reattests_a_changed_candidate_before_checks(self):
        self._verification_state(candidate_hash="old")
        (self.project / ".env.local").write_text("TOKEN=synthetic\n")
        with patch.object(orc, "run_checks",
                          return_value=self._passed_evidence()) as checks:
            orc.advance(self.rundir, self.state, self.cfg)
        saved = orc.read_json(self.rundir / "state.json")
        current_hash = orc.signature(orc.source_snapshot(
            self.project, cfg=self.cfg))
        checks.assert_called_once()
        self.assertEqual(saved["phase"], "review")
        self.assertEqual(saved["verification_only_candidate"]["candidate_hash"],
                         current_hash)
        self.assertEqual(
            saved["verification_only_candidate"]["previous_candidate_hash"],
            "old")

    def test_reattested_candidate_reaches_review_admission(self):
        self._verification_state(candidate_hash="old")
        (self.project / ".env.local").write_text("TOKEN=synthetic\n")
        self.state["plan"]["batches"][0]["checks"] = [
            [sys.executable, "-c", "print('ok')"]]
        orc.save(self.rundir, self.state)
        orc.advance(self.rundir, self.state, self.cfg)
        self.assertEqual(self.state["phase"], "review")
        current = orc.source_snapshot(self.project, cfg=self.cfg)
        reference = self.state["verification"]
        package = orc.verification_evidence_package(
            reference, current, run_id=self.state["id"],
            plan_version=self.state.get("plan_version"),
            plan_revision=self.state.get("plan_revision", 0),
            amendment_epoch=self.state.get("amendment_epoch", 0),
            run_state=self.state)
        projection, rejection = orc.prepare_review_projection(
            self.rundir, self.state, self.cfg, self.project,
            self.state["plan"]["batches"][0], package)
        self.assertIsNone(rejection)
        self.assertEqual(projection["candidate_hash"],
                         orc.signature(current))

    def test_verification_reuses_an_unchanged_attestation(self):
        current_hash = orc.signature(orc.source_snapshot(
            self.project, cfg=self.cfg))
        self._verification_state(candidate_hash=current_hash)
        with patch.object(orc, "run_checks",
                          return_value=self._passed_evidence()):
            orc.advance(self.rundir, self.state, self.cfg)
        saved = orc.read_json(self.rundir / "state.json")
        self.assertEqual(saved["phase"], "review")
        self.assertEqual(saved["verification_only_candidate"]["candidate_hash"],
                         current_hash)
        self.assertNotIn("previous_candidate_hash",
                         saved["verification_only_candidate"])

    def test_verification_stops_on_a_stale_plan_boundary(self):
        self._verification_state(candidate_hash="old", plan_revision=2)
        (self.project / ".env.local").write_text("TOKEN=synthetic\n")
        with patch.object(orc, "run_checks") as checks:
            orc.advance(self.rundir, self.state, self.cfg)
        saved = orc.read_json(self.rundir / "state.json")
        checks.assert_not_called()
        self.assertNotEqual(saved["phase"], "review")
        self.assertIn("different plan boundary", saved["pause_reason"])

    def test_ordinary_correction_invalidates_the_attestation(self):
        current_hash = orc.signature(orc.source_snapshot(
            self.project, cfg=self.cfg))
        self.state.update({
            "phase": "implement",
            "plan": plan_with([[sys.executable, "-m", "unittest"]],
                              verification_only=True),
            "plan_version": "plan-verify-only", "plan_revision": 1,
            "amendment_epoch": 0, "batch_index": 0,
            "correction": "fix the failing check",
            "verification_only_candidate": {
                "version": 1, "candidate_hash": current_hash,
                "plan_version": "plan-verify-only", "plan_revision": 1,
                "amendment_epoch": 0, "batch_index": 0},
        })
        report = {"contract_version": 2, "status": "complete",
                  "summary": "fixed", "files": [], "tests": [],
                  "evidence": ["fixed"], "unknowns": [], "blocker": ""}
        job = {"id": "impl-fix", "role": "implementer",
               "kind": "implementer", "status": "complete"}
        with patch.object(orc, "permission_preflight",
                          return_value={"ok": True, "missing": [],
                                        "advisories": []}), \
                patch.object(orc, "call_model", return_value=(report, job)):
            orc.advance(self.rundir, self.state, self.cfg)
        saved = orc.read_json(self.rundir / "state.json")
        self.assertNotIn("verification_only_candidate", saved)

    def test_verification_only_requires_an_attested_runtime_manifest(self):
        self.state.update({
            "phase": "implement",
            "plan": plan_with([[sys.executable, "-m", "unittest"]],
                              verification_only=True),
            "plan_version": "plan-verify-only", "plan_revision": 1,
            "amendment_epoch": 0, "batch_index": 0,
        })
        with patch.object(orc, "permission_preflight",
                          return_value={"ok": True, "missing": [],
                                        "advisories": []}), \
                patch.object(orc, "source_snapshot",
                             return_value={"runtime_inputs": {"complete": False}}), \
                patch.object(orc, "call_model",
                             side_effect=AssertionError("no model call")):
            orc.advance(self.rundir, self.state, self.cfg)
        saved = orc.read_json(self.rundir / "state.json")
        self.assertNotEqual(saved["phase"], "verify")
        self.assertIn("runtime-input manifest is incomplete",
                      saved["pause_reason"])


def binding(route, role, *, executable):
    observation = {
        "dialect": "v2", "provider": "opencode-go",
        "provider_configured": True, "endpoint_source": "default",
        "endpoint_sha256": None, "auth_mode_sha256": "auth",
        "auth_env_names": ["OPENCODE_API_KEY"],
        "auth_env_availability": {"OPENCODE_API_KEY": {"present": True}},
        "model_sha256": "model", "selected_variant_sha256": "variant",
        "executable": executable, "go_route": {"qualified": True},
        "available": True, "inspection": "normalized", "error": None,
        "boundary": {"account_store": {"kind": "user", "routing_sha256": "acct",
                                       "active": True}},
    }
    return orc._opencode_semantic_routing_material(observation, route, role)


def opencode_observation(executable):
    return {
        "provider": "opencode-go", "dialect": "v2", "available": True,
        "error": None, "provider_configured": True,
        "endpoint_source": "default", "endpoint_sha256": None,
        "auth_mode_sha256": "auth", "auth_env_names": ["OPENCODE_API_KEY"],
        "auth_env_availability": {"OPENCODE_API_KEY": {"present": True}},
        "model_sha256": "model", "selected_variant_sha256": "variant",
        "executable": executable, "go_route": {"qualified": True},
        "inspection": "normalized", "inspection_reason": None,
        "source_identity": [], "effective_files": [], "sources": [],
        "inline_preserved": [], "inline_neutralized": [], "inline_dropped": [],
        "routing_material_sha256": "material",
        "boundary": {"account_store": {"kind": "user",
                                       "routing_sha256": "acct",
                                       "active": True}},
    }


class CompatibleUpgradeTests(unittest.TestCase):
    def setUp(self):
        self.route = {
            "provider": "opencode", "worker_provider": "opencode-go",
            "model": "opencode-go/model", "effort": "high", "billing": "go"}
        self.old = {"path": sys.executable,
                    "fingerprint": [1, 2, 3, 4, 5],
                    "version": {"sha256": "old"}}
        self.new = {"path": sys.executable,
                    "fingerprint": [1, 2, 3, 4, 6],
                    "version": {"sha256": "new"}}
        self.previous = binding(self.route, "implementer", executable=self.old)
        self.current = binding(self.route, "implementer", executable=self.new)

    def test_same_location_upgrade_is_accepted_and_records_old_and_new(self):
        with patch.object(orc, "probe_opencode_config", return_value=True):
            upgrade = orc._compatible_opencode_upgrade(
                self.previous, self.current, "implementer",
                project=Path("/tmp/upgrade"))
        self.assertIsNotNone(upgrade)
        self.assertEqual(upgrade["executable_path"], self.old["path"])
        self.assertEqual(upgrade["previous_executable"]["version_sha256"], "old")
        self.assertEqual(upgrade["current_executable"]["version_sha256"], "new")
        self.assertEqual([item["field"] for item in upgrade["routing_diff"]],
                         ["executable"])
        self.assertTrue(upgrade["effective_profile_probe"]["ok"])
        self.assertEqual(upgrade["effective_profile_probe"]["binary"],
                         str(Path(sys.executable).resolve()))

    def test_upgrade_requires_a_live_effective_profile_probe(self):
        with patch.object(orc, "probe_opencode_config",
                          return_value=False) as probe:
            self.assertIsNone(orc._compatible_opencode_upgrade(
                self.previous, self.current, "implementer",
                project=Path("/tmp/upgrade")))
            probe.assert_called_once()
        with patch.object(orc, "probe_opencode_config", return_value=None):
            self.assertIsNone(orc._compatible_opencode_upgrade(
                self.previous, self.current, "implementer",
                project=Path("/tmp/upgrade")))
        with patch.object(orc, "probe_opencode_config",
                          side_effect=RuntimeError("probe unavailable")):
            self.assertIsNone(orc._compatible_opencode_upgrade(
                self.previous, self.current, "implementer",
                project=Path("/tmp/upgrade")))

    def test_unchanged_executable_does_not_run_an_extra_probe(self):
        with patch.object(orc, "probe_opencode_config") as probe:
            self.assertIsNone(orc._compatible_opencode_upgrade(
                self.previous, self.previous, "implementer",
                project=Path("/tmp/upgrade")))
            probe.assert_not_called()

    def test_material_route_or_account_change_still_refuses(self):
        changed_model = copy.deepcopy(self.current)
        changed_model["model"] = "opencode-go/other"
        self.assertIsNone(orc._compatible_opencode_upgrade(
            self.previous, changed_model, "implementer"))
        changed_account = copy.deepcopy(self.current)
        changed_account["account_slot"] = {
            "kind": "user", "routing_sha256": "different", "active": True}
        self.assertIsNone(orc._compatible_opencode_upgrade(
            self.previous, changed_account, "implementer"))
        changed_path = copy.deepcopy(self.current)
        changed_path["executable"] = {**self.new, "path": "/tmp/shim"}
        self.assertIsNone(orc._compatible_opencode_upgrade(
            self.previous, changed_path, "implementer"))
        unavailable = copy.deepcopy(self.current)
        unavailable["available"] = False
        self.assertIsNone(orc._compatible_opencode_upgrade(
            self.previous, unavailable, "implementer"))
        self.assertIsNone(orc._compatible_opencode_upgrade(
            self.previous, self.current, "unknown-role"))
        with patch.object(orc, "validate_worker_profile",
                          side_effect=ValueError("unenforceable profile")):
            self.assertIsNone(orc._compatible_opencode_upgrade(
                self.previous, self.current, "implementer"))

    def test_route_preflight_accepts_the_upgrade_and_keeps_a_go_route_usable(self):
        route = {**self.route, "routing_fingerprint": "a" * 64,
                 "routing_binding": self.previous}
        observation = opencode_observation(self.new)
        verification = {"path": "/tmp/verify.json", "passed": True,
                        "candidate_hash": "candidate"}
        state = {"verification": copy.deepcopy(verification)}
        with patch.object(orc, "opencode_provider_observation",
                          return_value=observation), \
                patch.object(orc, "routing_fingerprint",
                             return_value="b" * 64), \
                patch.object(orc, "probe_opencode_config", return_value=True):
            result = orc.route_preflight(
                "implementer", route, shipped_config(), Path("/tmp/upgrade"),
                state=state, dialect="v2")
        self.assertTrue(result["ok"], result)
        self.assertEqual(route["routing_fingerprint"], "b" * 64)
        self.assertEqual(len(route["route_upgrades"]), 1)
        self.assertIn("compatible_upgrade", result)
        self.assertEqual(state["verification"], verification)


    def test_prelaunch_recheck_refuses_a_failed_effective_profile(self):
        route = {**self.route, "routing_fingerprint": "a" * 64,
                 "routing_binding": self.previous}
        preflight = {"observed": opencode_observation(self.old),
                     "routing_binding": self.previous}
        current = opencode_observation(self.new)
        with patch.object(orc, "opencode_provider_observation",
                          return_value=current), \
                patch.object(orc, "routing_fingerprint",
                             return_value="b" * 64), \
                patch.object(orc, "probe_opencode_config", return_value=False):
            problem = orc._route_identity_recheck(
                route, preflight, shipped_config(), Path("/tmp/upgrade"),
                "implementer")
        self.assertIn("authority changed", problem)
        self.assertEqual(route["routing_fingerprint"], "a" * 64)
        with patch.object(orc, "opencode_provider_observation",
                          return_value=current), \
                patch.object(orc, "routing_fingerprint",
                             return_value="b" * 64), \
                patch.object(orc, "probe_opencode_config", return_value=True):
            problem = orc._route_identity_recheck(
                route, preflight, shipped_config(), Path("/tmp/upgrade"),
                "implementer")
        self.assertIsNone(problem)
        self.assertEqual(route["routing_fingerprint"], "b" * 64)
        self.assertIn("compatible_upgrade", preflight)

    def test_saved_run_refusal_is_cleared_by_the_compatible_upgrade(self):
        route = {**self.route, "routing_fingerprint": "a" * 64,
                 "routing_binding": self.previous}
        state = {
            "id": "saved-run", "project": "/tmp/saved", "phase": "implement",
            "plan": plan_with([["true"]]), "batch_index": 0,
            "model_routes": {"implementer": route},
            "preflight_rejection": {
                "reason_code": "route_pin_mismatch", "role": "implementer",
                "selected_route": "primary",
                "rejected_routing_fingerprint": "a" * 64,
                "observed_routing_fingerprint": "b" * 64},
        }
        observation = opencode_observation(self.new)
        with patch.object(orc, "opencode_provider_observation",
                          return_value=observation), \
                patch.object(orc, "routing_fingerprint",
                             return_value="b" * 64), \
                patch.object(orc, "probe_opencode_config", return_value=True), \
                patch.object(orc, "_route_executable_problem",
                             return_value=None):
            result = orc.permission_preflight(
                state, shipped_config(), Path("/tmp/saved"), scope="pending")
        self.assertTrue(result["ok"], result)
        self.assertNotIn("preflight_rejection", state)
        self.assertEqual(route["routing_fingerprint"], "b" * 64)

    def test_saved_run_refusal_stays_when_the_effective_probe_fails(self):
        route = {**self.route, "routing_fingerprint": "a" * 64,
                 "routing_binding": self.previous}
        state = {
            "id": "saved-run-fail", "project": "/tmp/saved",
            "phase": "implement", "plan": plan_with([["true"]]),
            "batch_index": 0, "model_routes": {"implementer": route},
            "preflight_rejection": {
                "reason_code": "route_pin_mismatch", "role": "implementer",
                "selected_route": "primary",
                "rejected_routing_fingerprint": "a" * 64,
                "observed_routing_fingerprint": "b" * 64},
        }
        observation = opencode_observation(self.new)
        with patch.object(orc, "opencode_provider_observation",
                          return_value=observation), \
                patch.object(orc, "routing_fingerprint",
                             return_value="b" * 64), \
                patch.object(orc, "probe_opencode_config", return_value=False), \
                patch.object(orc, "_route_executable_problem",
                             return_value=None):
            result = orc.permission_preflight(
                state, shipped_config(), Path("/tmp/saved"), scope="pending")
        self.assertFalse(result["ok"], result)
        self.assertTrue(any(item.get("kind") == "route_binding"
                            for item in result["missing"]), result)
        self.assertEqual(route["routing_fingerprint"], "a" * 64)
        self.assertIn("preflight_rejection", state)


    def test_pinned_go_route_material_drift_blocks_preflight(self):
        route = {**self.route, "routing_fingerprint": "a" * 64,
                 "routing_binding": self.previous}
        state = {
            "id": "drift-run", "project": "/tmp/drift", "phase": "implement",
            "plan": plan_with([["true"]]), "batch_index": 0,
            "model_routes": {"implementer": route},
            "preflight_rejection": {
                "reason_code": "route_pin_mismatch", "role": "implementer",
                "selected_route": "primary",
                "rejected_routing_fingerprint": "a" * 64},
        }
        observation = {
            "provider": "opencode-go", "dialect": "v2", "available": True,
            "error": None, "provider_configured": True,
            "endpoint_source": "default", "endpoint_sha256": None,
            "auth_mode_sha256": "auth", "auth_env_names": ["OPENCODE_API_KEY"],
            "auth_env_availability": {"OPENCODE_API_KEY": {"present": True}},
            "model_sha256": "materially-different", "selected_variant_sha256": "variant",
            "executable": self.new, "go_route": {"qualified": True},
            "inspection": "normalized", "inspection_reason": None,
            "source_identity": [], "effective_files": [], "sources": [],
            "inline_preserved": [], "inline_neutralized": [], "inline_dropped": [],
            "boundary": {"account_store": {"kind": "user",
                                           "routing_sha256": "acct",
                                           "active": True}},
        }
        with patch.object(orc, "opencode_provider_observation",
                          return_value=observation), \
                patch.object(orc, "routing_fingerprint",
                             return_value="b" * 64), \
                patch.object(orc, "_route_executable_problem",
                             return_value=None):
            result = orc.permission_preflight(
                state, shipped_config(), Path("/tmp/drift"), scope="pending")
        self.assertFalse(result["ok"], result)
        self.assertTrue(any(item.get("kind") == "route_binding"
                            for item in result["missing"]), result)
        self.assertEqual(route["routing_fingerprint"], "a" * 64)
        self.assertIn("preflight_rejection", state)


class EmptyCatalogueRefreshTests(unittest.TestCase):
    def setUp(self):
        self.route = {
            "provider": "opencode", "worker_provider": "opencode-go",
            "model": "opencode-go/model", "effort": "high", "billing": "go"}
        self.base = copy.deepcopy(self.route)

    def test_empty_catalogue_allows_same_selection_refresh_only(self):
        with patch.object(orc, "_merged_worker_route",
                          return_value=copy.deepcopy(self.route)), \
                patch.object(orc, "routing_fingerprint", return_value="c" * 64), \
                patch.object(orc, "validate_route_metadata",
                             return_value={"state": "unavailable", "empty": True,
                                           "detail": "no model entries returned"}):
            route, verdict = orc._resolve_single_role_route(
                shipped_config(), "codex", "implementer", {}, Path("/tmp"),
                allow_unverified=False, base_route=self.base)
        self.assertTrue(verdict["selection_refresh"])
        self.assertEqual(route["routing_fingerprint"], "c" * 64)

    def test_unsupported_or_nonempty_unavailable_metadata_still_refuses(self):
        for verdict in (
                {"state": "unsupported", "empty": False,
                 "reason": "model not listed"},
                {"state": "unavailable", "empty": False,
                 "detail": "probe failed"}):
            with self.subTest(verdict=verdict), \
                    patch.object(orc, "_merged_worker_route",
                                 return_value=copy.deepcopy(self.route)), \
                    patch.object(orc, "routing_fingerprint", return_value="d" * 64), \
                    patch.object(orc, "validate_route_metadata",
                                 return_value=verdict):
                with self.assertRaises((ValueError, RuntimeError)):
                    orc._resolve_single_role_route(
                        shipped_config(), "codex", "implementer", {}, Path("/tmp"),
                        allow_unverified=False, base_route=self.base)

    def test_empty_catalogue_does_not_admit_a_different_selection(self):
        with patch.object(orc, "_merged_worker_route",
                          side_effect=lambda cfg, role, spec, project,
                          base_route=None: {
                              **copy.deepcopy(self.route),
                              "model": "opencode-go/other"}), \
                patch.object(orc, "routing_fingerprint", return_value="e" * 64), \
                patch.object(orc, "validate_route_metadata",
                             return_value={"state": "unavailable", "empty": True}):
            with self.assertRaises(RuntimeError):
                orc._resolve_single_role_route(
                    shipped_config(), "codex", "implementer", {}, Path("/tmp"),
                    allow_unverified=False, base_route=self.base)


class DotenvEvidenceRedactionTests(unittest.TestCase):
    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

    def test_dotenv_values_do_not_reach_exported_logs_argv_or_projection(self):
        value = "dotenv-synthetic-123"
        (self.project / ".env.local").write_text(f"TOKEN={value}\n")
        (self.project / ".env.example").write_text(
            "TOKEN=example-placeholder\n")
        check = [sys.executable, "-c",
                 f"print('useful diagnostic {value}')"]
        batch = {"title": "dotenv", "goal": "verify", "acceptance": ["works"],
                 "checks": [check], "risk": "ordinary"}
        self.state.update({
            "plan_version": "plan-dotenv", "plan_revision": 1,
            "amendment_epoch": 0, "batch_index": 0,
            "plan": plan_with([check])})
        evidence = orc.run_checks(
            self.rundir, self.state, self.cfg, self.project, batch)
        self.assertTrue(evidence["passed"], evidence)
        raw_log = Path(evidence["commands"][0]["log"]).read_text(
            encoding="utf-8", errors="replace")
        self.assertIn(value, raw_log)
        package = orc.verification_evidence_package(
            {"path": evidence["path"], "passed": True,
             "candidate_hash": evidence["after_hash"]},
            evidence["after"], run_id="test-run00")
        command = package["commands"][0]
        self.assertEqual(command["returncode"], 0)
        self.assertNotIn(value, command["output_tail"])
        self.assertNotIn(value, " ".join(command["argv"]))
        self.assertIn("useful diagnostic", command["output_tail"])
        self.assertTrue(command["dotenv_redaction"]["applied"])
        self.assertTrue(package["limitations"])
        copy = orc._verification_projection_copy(
            package, project=self.project)
        copied = copy["commands"][0]["_log"].decode("utf-8", errors="replace")
        self.assertNotIn(value, copied)
        self.assertIn("useful diagnostic", copied)
        self.assertTrue(copy["commands"][0]["projection_log_redacted"])
        self.assertTrue(copy["dotenv_redaction"]["applied"])
        short = orc.short_log_evidence(evidence)[0]
        self.assertNotIn(value, short["output_tail"])
        self.assertNotIn(value, " ".join(short["argv"]))
        secrets, complete = orc._dotenv_secret_values(self.project)
        self.assertTrue(complete)
        self.assertIn(value, secrets)
        self.assertNotIn("example-placeholder", secrets)
        projection, rejection = orc.prepare_review_projection(
            self.rundir, self.state, self.cfg, self.project, batch, package)
        self.assertIsNone(rejection)
        root = Path(projection["root"])
        verification_text = (root / "verification.json").read_text(
            encoding="utf-8")
        self.assertNotIn(value, verification_text)
        self.assertTrue(any("dotenv-derived" in item.get("reason", "")
                            for item in projection["limitations"]))
        self.assertFalse((root / "verification/record.json").exists())
        projected_log = (root / "verification/logs/01.txt").read_text(
            encoding="utf-8")
        self.assertNotIn(value, projected_log)
        self.assertIn("useful diagnostic", projected_log)
        self.assertIn(value, Path(evidence["commands"][0]["log"]).read_text(
            encoding="utf-8"))

    def _evidence_for(self, code):
        check = [sys.executable, "-c", code]
        batch = {"title": "dotenv", "goal": "verify", "acceptance": ["works"],
                 "checks": [check], "risk": "ordinary"}
        self.state.update({
            "plan_version": "plan-dotenv", "plan_revision": 1,
            "amendment_epoch": 0, "batch_index": 0,
            "plan": plan_with([check])})
        evidence = orc.run_checks(
            self.rundir, self.state, self.cfg, self.project, batch)
        self.assertTrue(evidence["passed"], evidence)
        package = orc.verification_evidence_package(
            {"path": evidence["path"], "passed": True,
             "candidate_hash": evidence["after_hash"]},
            evidence["after"], run_id="test-run00")
        return evidence, package, batch

    def test_more_than_the_value_limit_fails_closed(self):
        secret = "value_secret_079"
        (self.project / ".env").write_text(
            "\n".join(f"VALUE_SECRET_{i:03d}=value_secret_{i:03d}"
                      for i in range(80)) + "\n")
        secrets, complete = orc._dotenv_secret_values(self.project)
        self.assertFalse(complete)
        self.assertNotIn(secret, secrets)
        evidence, package, _batch = self._evidence_for(
            f"print('useful {secret}')")
        command = package["commands"][0]
        self.assertTrue(command["log_omitted"])
        self.assertTrue(command["dotenv_redaction"]["incomplete"])
        self.assertEqual(command["output_tail"], orc.DOTENV_REDACTION)
        self.assertEqual(command["argv"], [orc.DOTENV_REDACTION])
        self.assertNotIn(secret, json.dumps(package))
        self.assertTrue(any("could not be proven" in item["reason"]
                            for item in package["limitations"]))
        copied = orc._verification_projection_copy(
            package, project=self.project)
        self.assertIsNone(copied["commands"][0]["_log"])
        self.assertTrue(copied["commands"][0]["projection_log_omitted"])
        self.assertNotIn(secret, json.dumps(copied))
        short = orc.short_log_evidence(evidence)[0]
        self.assertEqual(short["output_tail"], orc.DOTENV_REDACTION)
        self.assertNotIn(secret, json.dumps(short))
        self.assertIn(secret, Path(evidence["commands"][0]["log"]).read_text())

    def test_dot_directory_dotenv_is_redacted(self):
        value = "dotenv-docker-999"
        (self.project / ".docker").mkdir()
        (self.project / ".docker" / ".env").write_text(
            f"DB_PASSWORD={value}\n")
        secrets, complete = orc._dotenv_secret_values(self.project)
        self.assertTrue(complete)
        self.assertIn(value, secrets)
        _evidence, package, _batch = self._evidence_for(
            f"print('useful {value}')")
        self.assertNotIn(value, json.dumps(package))
        self.assertIn("useful", package["commands"][0]["output_tail"])

    def test_oversized_dotenv_fails_closed(self):
        (self.project / ".env").write_text("A=" + "x" * 70000 + "\n")
        _secrets, complete = orc._dotenv_secret_values(self.project)
        self.assertFalse(complete)
        _evidence, package, _batch = self._evidence_for(
            "print('useful oversized')")
        self.assertTrue(package["commands"][0]["log_omitted"])
        self.assertEqual(package["commands"][0]["output_tail"],
                         orc.DOTENV_REDACTION)

    def test_vendored_dotenv_does_not_fail_closed(self):
        (self.project / ".venv" / "lib" / "pkg").mkdir(parents=True)
        (self.project / ".venv" / "lib" / "pkg" / ".env").write_text(
            "VENDORED_SECRET=vendored-secret-123\n")
        (self.project / ".env").write_text("TOKEN=ordinary-value-123\n")
        secrets, complete = orc._dotenv_secret_values(self.project)
        self.assertTrue(complete)
        self.assertIn("ordinary-value-123", secrets)
        self.assertNotIn("vendored-secret-123", secrets)
        _evidence, package, _batch = self._evidence_for(
            "print('useful ordinary')")
        self.assertFalse(package["commands"][0]["log_omitted"])
        self.assertIn("useful ordinary",
                      package["commands"][0]["output_tail"])


class RuntimeInputTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.project = Path(self.tmp.name) / "project"
        self.project.mkdir()
        git_run(self.project, "init", "-q")
        git_run(self.project, "config", "user.name", "Test")
        git_run(self.project, "config", "user.email", "test@example.com")
        (self.project / "app.py").write_text("value = 1\n")
        git_run(self.project, "add", "app.py")
        git_run(self.project, "commit", "-qm", "baseline")
        (self.project / ".env").write_text("TOKEN=synthetic\n")

    def test_scoped_env_change_changes_the_candidate_and_is_not_projected(self):
        cfg = shipped_config()
        before = orc.source_snapshot(self.project, cfg=cfg)
        self.assertIn(".env", before["changed"])
        (self.project / ".env").write_text("TOKEN=changed\n")
        after = orc.source_snapshot(self.project, cfg=cfg)
        self.assertNotEqual(orc.signature(before), orc.signature(after))
        self.assertIn("runtime_inputs", orc.provenance_drift(before, after))
        self.assertTrue(orc._protected_projection_path(".env"))
        self.assertNotIn("TOKEN=changed", json.dumps(after["runtime_inputs"]))

    def test_local_env_input_forces_the_serial_writer_fallback(self):
        problem = orc._parallel_source_problem(self.project)
        self.assertIsNotNone(problem)
        self.assertIn(".env", problem)


class ActualOpenCodeProbeTests(unittest.TestCase):
    def test_actual_245_rules_normalize_through_the_no_model_probe(self):
        binary = shutil.which("opencode")
        if binary is None:
            self.skipTest("opencode is not installed")
        version = subprocess.run([binary, "--version"], capture_output=True,
                                 text=True, timeout=30, check=False)
        if version.returncode != 0 or "2.4.5" not in version.stdout:
            self.skipTest("installed OpenCode is not 2.4.5")
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        project = tmp / "project"
        project.mkdir()
        home = tmp / "home"
        env = {
            "PATH": str(Path(binary).parent) + os.pathsep + os.environ["PATH"],
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(home / "config"),
            "XDG_DATA_HOME": str(home / "data"),
            "XDG_CACHE_HOME": str(home / "cache"),
            "XDG_STATE_HOME": str(home / "state"),
            "OPENCODE_DISABLE_AUTOUPDATE": "1",
            "OPENCODE_DISABLE_MODELS_FETCH": "1",
            "OPENCODE_DISABLE_FREE_MODELS": "1",
        }
        with patch.object(orc, "scrubbed_env", return_value=env), \
                patch.object(orc, "config", return_value=shipped_config()):
            probe = orc.probe_opencode_config(project, "implementer", "v2")
        self.assertIs(probe, True)


if __name__ == "__main__":
    unittest.main()
