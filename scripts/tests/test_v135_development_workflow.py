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

class VerificationOnlyTests(unittest.TestCase):
    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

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

class EmptyCatalogueRefreshTests(unittest.TestCase):
    def setUp(self):
        self.route = {
            "provider": "opencode", "worker_provider": "opencode-go",
            "model": "opencode-go/model", "effort": "high", "billing": "go"}
        self.base = copy.deepcopy(self.route)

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


if __name__ == "__main__":
    unittest.main()
