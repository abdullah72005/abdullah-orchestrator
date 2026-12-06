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


class CompatibleUpgradeTests(unittest.TestCase):
    def setUp(self):
        self.route = {
            "provider": "opencode", "worker_provider": "opencode-go",
            "model": "opencode-go/model", "effort": "high", "billing": "go"}
        self.old = {"path": "/opt/opencode/bin/opencode",
                    "fingerprint": [1, 2, 3, 4, 5],
                    "version": {"sha256": "old"}}
        self.new = {"path": "/opt/opencode/bin/opencode",
                    "fingerprint": [1, 2, 3, 4, 6],
                    "version": {"sha256": "new"}}
        self.previous = binding(self.route, "implementer", executable=self.old)
        self.current = binding(self.route, "implementer", executable=self.new)

    def test_same_location_upgrade_is_accepted_and_records_old_and_new(self):
        upgrade = orc._compatible_opencode_upgrade(
            self.previous, self.current, "implementer")
        self.assertIsNotNone(upgrade)
        self.assertEqual(upgrade["executable_path"], self.old["path"])
        self.assertEqual(upgrade["previous_executable"]["version_sha256"], "old")
        self.assertEqual(upgrade["current_executable"]["version_sha256"], "new")
        self.assertEqual([item["field"] for item in upgrade["routing_diff"]],
                         ["executable"])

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
        observation = {
            "provider": "opencode-go", "dialect": "v2", "available": True,
            "error": None, "provider_configured": True,
            "endpoint_source": "default", "endpoint_sha256": None,
            "auth_mode_sha256": "auth", "auth_env_names": ["OPENCODE_API_KEY"],
            "auth_env_availability": {"OPENCODE_API_KEY": {"present": True}},
            "model_sha256": "model", "selected_variant_sha256": "variant",
            "executable": self.new, "go_route": {"qualified": True},
            "inspection": "normalized", "inspection_reason": None,
            "source_identity": [], "effective_files": [], "sources": [],
            "inline_preserved": [], "inline_neutralized": [], "inline_dropped": [],
            "boundary": {"account_store": {"kind": "user",
                                           "routing_sha256": "acct",
                                           "active": True}},
        }
        verification = {"path": "/tmp/verify.json", "passed": True,
                        "candidate_hash": "candidate"}
        state = {"verification": copy.deepcopy(verification)}
        with patch.object(orc, "opencode_provider_observation",
                          return_value=observation), \
                patch.object(orc, "routing_fingerprint",
                             return_value="b" * 64):
            result = orc.route_preflight(
                "implementer", route, shipped_config(), Path("/tmp/upgrade"),
                state=state, dialect="v2")
        self.assertTrue(result["ok"], result)
        self.assertEqual(route["routing_fingerprint"], "b" * 64)
        self.assertEqual(len(route["route_upgrades"]), 1)
        self.assertIn("compatible_upgrade", result)
        self.assertEqual(state["verification"], verification)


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
        observation = {
            "provider": "opencode-go", "dialect": "v2", "available": True,
            "error": None, "provider_configured": True,
            "endpoint_source": "default", "endpoint_sha256": None,
            "auth_mode_sha256": "auth", "auth_env_names": ["OPENCODE_API_KEY"],
            "auth_env_availability": {"OPENCODE_API_KEY": {"present": True}},
            "model_sha256": "model", "selected_variant_sha256": "variant",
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
                state, shipped_config(), Path("/tmp/saved"), scope="pending")
        self.assertTrue(result["ok"], result)
        self.assertNotIn("preflight_rejection", state)
        self.assertEqual(route["routing_fingerprint"], "b" * 64)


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
