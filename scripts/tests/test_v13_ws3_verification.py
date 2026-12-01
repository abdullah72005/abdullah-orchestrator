"""v1.3 workstream 3: verification recipes, source identity, Docker and secrets.

These are focused regressions for QA #5, QA #15/P2-d/P3, QA #13 and P2-j.
No real Docker daemon, network or model CLI is used.
"""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_orchestrator as baseline  # noqa: E402

orc = baseline.orc


def shipped_config():
    return orc.read_json(orc.HERE / "config.example.json")


def git_run(project, *args, check=True):
    return subprocess.run(["git", "-C", str(project), *args],
                          capture_output=True, check=check, text=False)


class RepositoryFixture(unittest.TestCase):
    """Small isolated Git checkout, never the live repository."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        env = patch.dict(os.environ, {"HOME": str(self.home),
                                      "XDG_CONFIG_HOME": "",
                                      "XDG_DATA_HOME": ""})
        env.start()
        self.addCleanup(env.stop)
        self.project = self.root / "project"
        self.project.mkdir()
        git_run(self.project, "init", "-q")
        git_run(self.project, "config", "user.name", "Test")
        git_run(self.project, "config", "user.email", "test@example.com")
        (self.project / "app.py").write_text("value = 1\n")
        git_run(self.project, "add", "app.py")
        git_run(self.project, "commit", "-qm", "baseline")
        self.cfg = shipped_config()

    def snapshot(self, project=None):
        return orc.source_snapshot(project or self.project, cfg=self.cfg)


class CommandRecipeTests(unittest.TestCase):
    def policy(self, argv, cfg=None, project=None):
        return orc.verification_command_policy(
            argv, cfg or shipped_config(), project=project)

    def test_safe_local_recipes_are_allowed(self):
        for argv in (
                ["python3", "-m", "unittest", "discover"],
                ["python3", "-m", "pytest", "scripts/tests"],
                ["pytest", "-q", "scripts/tests"],
                ["docker", "compose", "run", "--rm", "web", "python", "-m", "unittest"],
                ["docker", "compose", "run", "--rm", "web", "pytest", "-q"],
                ["npm", "test"],
                ["npm", "run", "test:unit"],
                ["npx", "--no-install", "jest"],
                ["make", "test"],
                ["git", "status", "--porcelain"],
                ["true"]):
            with self.subTest(argv=argv):
                decision = self.policy(argv)
                self.assertTrue(decision["allowed"], decision)
                self.assertEqual(decision["policy"], "recipe")

    def test_hard_denied_argv_cannot_be_exceptioned_or_acknowledged(self):
        cfg = shipped_config()
        cfg["verification"]["command_policy"]["exceptions"] = [{
            "argv_regex": r".*",
            "reason": "synthetic broad operator override",
            "scope": "*",
            "authorized_by": "operator",
        }]
        cfg["verification"]["command_policy"]["unsafe_acknowledged"] = \
            "I accept unclassified verification commands"
        for argv, category in (
                (["git", "push", "origin", "main"], "push"),
                (["make", "deploy"], "deploy"),
                (["npm", "publish"], "publish_or_release"),
                (["pip", "install", "requests"], "package_installation"),
                (["npm", "install"], "package_installation"),
                (["curl", "https://example.invalid/token"], "network_or_external_write"),
                (["rm", "-rf", "/"], "broad_destructive"),
                (["git", "reset", "--hard"], "broad_destructive"),
                (["kubectl", "apply", "-f", "prod.yaml"], "production_operation")):
            with self.subTest(argv=argv):
                decision = self.policy(argv, cfg)
                self.assertFalse(decision["allowed"], decision)
                self.assertTrue(decision["hard_denied"], decision)
                self.assertEqual(decision["denial"]["category"], category)
                self.assertIsNone(decision["exception"])

    def test_docker_exit_and_attestation_overrides_are_not_recipes(self):
        for argv in (
                ["docker", "compose", "run", "--user", "1000", "web", "pytest"],
                ["docker", "compose", "run", "-v", "/tmp:/work", "web", "pytest"],
                ["docker", "compose", "run", "--entrypoint", "/bin/sh", "web", "pytest"],
                ["docker", "compose", "run", "--env-file", ".env", "web", "pytest"],
                ["docker", "compose", "up", "web"],
                ["docker", "compose", "run", "web", "bash", "-c", "pytest"]):
            with self.subTest(argv=argv):
                decision = self.policy(argv)
                self.assertFalse(decision["allowed"], decision)

    def test_executable_identity_mismatch_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "project"
            project.mkdir()
            bindir = root / "bin"
            bindir.mkdir()
            tool = bindir / "local-check"
            tool.write_text("#!/bin/sh\nexit 0\n")
            tool.chmod(0o755)
            decision = self.policy([str(tool), "run"], project=project)
            self.assertTrue(decision["allowed"], decision)
            self.assertEqual(decision["recipe"], "trusted-absolute-executable")
            self.assertTrue(decision["executables"][0]["identity"]["sha256"])
            target = next(entry for entry in decision["executables"]
                          if entry["requested"] == str(tool))
            self.assertTrue(target["identity"])
            tool.write_text("#!/bin/sh\nexit 1\n")
            with self.assertRaisesRegex(RuntimeError, "identity changed"):
                orc.revalidate_command_policy(decision)


class SourceIdentityTests(RepositoryFixture):
    def test_text_path_and_executable_mode_change_signature(self):
        before = self.snapshot()
        self.assertEqual(orc.signature(before),
                         orc.signature(self.snapshot(str(self.project))))
        (self.project / "app.py").chmod(0o755)
        after = self.snapshot()
        self.assertNotEqual(orc.signature(before), orc.signature(after))
        self.assertIn("mode=755", after["changed"]["app.py"])

    def test_assume_unchanged_and_skip_worktree_edits_change_signature(self):
        for flag in ("--assume-unchanged", "--skip-worktree"):
            with self.subTest(flag=flag):
                path = self.project / f"{flag.strip('-')}.py"
                path.write_text("value = 1\n")
                git_run(self.project, "add", path.name)
                git_run(self.project, "commit", "-qm", f"add {path.name}")
                git_run(self.project, "update-index", flag, path.name)
                before = self.snapshot()
                path.write_text("value = 2\n")
                after = self.snapshot()
                self.assertNotEqual(orc.signature(before), orc.signature(after),
                                    after)
                git_run(self.project, "update-index", "--no-" + flag.strip("-"),
                        path.name)

    def test_submodule_content_change_changes_signature(self):
        sub = self.root / "sub"
        sub.mkdir()
        git_run(sub, "init", "-q")
        git_run(sub, "config", "user.name", "Test")
        git_run(sub, "config", "user.email", "test@example.com")
        (sub / "module.py").write_text("value = 1\n")
        git_run(sub, "add", "module.py")
        git_run(sub, "commit", "-qm", "sub")
        git_run(self.project, "-c", "protocol.file.allow=always", "submodule",
                "add", str(sub), "vendor/sub")
        git_run(self.project, "commit", "-qm", "add submodule")
        before = self.snapshot()
        self.assertIn("vendor/sub", before["submodules"])
        (self.project / "vendor" / "sub" / "module.py").write_text("value = 2\n")
        after = self.snapshot()
        self.assertNotEqual(orc.signature(before), orc.signature(after))

    def test_checkout_local_exclusion_change_changes_signature(self):
        before = self.snapshot()
        exclude = self.project / ".git" / "info" / "exclude"
        exclude.write_text("hidden-by-local-exclude.py\n")
        after = self.snapshot()
        self.assertNotEqual(orc.signature(before), orc.signature(after))
        self.assertEqual(after["git_excludes"]["info_exclude"],
                         orc._sha256_file(exclude))

    def test_disabled_heuristic_reports_declared_only_incomplete(self):
        cfg = shipped_config()
        cfg["verification"]["runtime_inputs"]["heuristic"] = False
        manifest = orc.runtime_input_manifest(self.project, cfg)
        self.assertFalse(manifest["complete"])
        self.assertFalse(manifest["heuristic"])
        self.assertEqual(manifest["coverage"], "declared_and_configured_only")
        snapshot = orc.source_snapshot(self.project, cfg=cfg)
        self.assertFalse(snapshot["provenance_complete"])

    def test_declared_disposable_output_keeps_signature_stable(self):
        cfg = shipped_config()
        cfg["verification"]["runtime_inputs"]["disposable"] = ["build/"]
        before = orc.source_snapshot(self.project, cfg=cfg)
        (self.project / "build").mkdir()
        artifact = self.project / "build" / "report.txt"
        artifact.write_text("first\n")
        middle = orc.source_snapshot(self.project, cfg=cfg)
        artifact.write_text("second\n")
        after = orc.source_snapshot(self.project, cfg=cfg)
        self.assertEqual(orc.signature(before), orc.signature(middle))
        self.assertEqual(orc.signature(middle), orc.signature(after))
        self.assertNotIn("build/report.txt",
                         after["runtime_inputs"]["files"])

    def test_tracked_file_is_never_exempted_as_disposable(self):
        cfg = shipped_config()
        cfg["verification"]["runtime_inputs"]["disposable"] = ["app.py"]
        before = orc.source_snapshot(self.project, cfg=cfg)
        (self.project / "app.py").write_text("value = 2\n")
        after = orc.source_snapshot(self.project, cfg=cfg)
        self.assertNotEqual(orc.signature(before), orc.signature(after))


class DockerEvidenceTests(unittest.TestCase):
    def compose_config(self, project, **overrides):
        service = {
            "image": "demo:test",
            "working_dir": "/workspace",
            "volumes": [{"type": "bind", "source": str(project),
                         "target": "/workspace"}],
        }
        service.update(overrides)
        return json.dumps({"name": "demo", "services": {"web": service}})

    def test_compose_run_records_actual_image_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            image_id = "sha256:" + "a" * 64
            replies = [
                subprocess.CompletedProcess([], 0, stdout=self.compose_config(project)),
                subprocess.CompletedProcess([], 0, stdout=image_id + "\n"),
            ]
            with patch.object(orc.subprocess, "run", side_effect=replies):
                proof = orc.check_docker_source(
                    project, ["docker", "compose", "run", "--rm", "web", "pytest"])
            self.assertTrue(proof["attested"])
            self.assertEqual(proof["image_id"], image_id)
            self.assertEqual(proof["execution_context"]["image_id"], image_id)
            self.assertEqual(proof["source_mount"]["source"],
                             str(project.resolve()))

    def test_attestation_breaking_overrides_raise(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            for option in (["--entrypoint", "/bin/sh"], ["-v", "/tmp:/work"],
                           ["--user", "1000"], ["--name", "fixed"],
                           ["--env-file", ".env"]):
                with self.subTest(option=option[0]):
                    with self.assertRaisesRegex(RuntimeError, "attestation-breaking"):
                        orc.check_docker_source(
                            project,
                            ["docker", "compose", "run", *option, "web", "pytest"])

    def _record(self, project, proof):
        snapshot = orc.source_snapshot(project, cfg=shipped_config())
        fingerprint = orc.signature(snapshot)
        return {
            "evidence_version": 1,
            "candidate": snapshot, "after": snapshot,
            "candidate_hash": fingerprint, "after_hash": fingerprint,
            "passed": True, "source_unchanged": True,
            "commands": [{
                "argv": ["docker", "compose", "run", "--rm", "web", "pytest"],
                "returncode": 0, "source_proof": proof,
            }],
        }, snapshot, fingerprint

    def test_fake_or_incomplete_compose_proof_is_rejected_at_acceptance(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "project"
            project.mkdir()
            git_run(project, "init", "-q")
            git_run(project, "config", "user.name", "Test")
            git_run(project, "config", "user.email", "test@example.com")
            (project / "app.py").write_text("value = 1\n")
            git_run(project, "add", "app.py")
            git_run(project, "commit", "-qm", "baseline")
            good = {
                "kind": "compose-run", "attested": True,
                "image_id": "sha256:" + "b" * 64,
                "service": "web", "source": str(project.resolve()),
                "source_mount": {"source": str(project.resolve()),
                                 "container": "/workspace", "read_only": False},
                "matching_mounts": [{"source": str(project.resolve()),
                                     "container": "/workspace",
                                     "read_only": False}],
                "execution_context": {"operation": "run", "service": "web",
                                      "image_id": "sha256:" + "b" * 64},
                "attestation_overrides": [],
            }
            for label, proof in (
                    ("not_attested", {**good, "attested": False}),
                    ("no_image_id", {**good, "image_id": None}),
                    ("override", {**good, "attestation_overrides": ["--user"]})):
                with self.subTest(label=label):
                    record, snapshot, fingerprint = self._record(project, proof)
                    path = root / f"{label}.json"
                    orc.atomic_json(path, record)
                    with self.assertRaises(ValueError):
                        orc.load_verification_evidence(
                            {"path": str(path), "passed": True,
                             "candidate_hash": fingerprint}, snapshot)


class ReadOnlyProfileTests(unittest.TestCase):
    def test_v2_grep_and_glob_deny_env_but_allow_example(self):
        for role in ("explorer", "reviewer", "implementer"):
            with self.subTest(role=role):
                self.assertTrue(orc.validate_worker_profile(role, "v2"))
                rules = orc.opencode_profile(role, "v2")["permissions"]
                for action in ("read", "glob", "grep"):
                    self.assertEqual(
                        orc.v2_effective_permission(rules, action, ".env"), "deny")
                    self.assertEqual(
                        orc.v2_effective_permission(
                            rules, action, "config/.env.production"), "deny")
                    self.assertEqual(
                        orc.v2_effective_permission(
                            rules, action, ".env.example"), "allow")

    def test_v1_read_only_profile_denies_env(self):
        for role in ("explorer", "reviewer", "implementer"):
            with self.subTest(role=role):
                self.assertTrue(orc.validate_worker_profile(role, "v1"))
                permission = orc.opencode_profile(role, "v1")["permission"]
                for action in ("read", "glob", "grep"):
                    self.assertEqual(
                        orc._v1_effective_permission(permission, action, ".env"),
                        "deny")
                    self.assertEqual(
                        orc._v1_effective_permission(
                            permission, action, ".env.example"), "allow")

    def test_safe_named_escaping_symlink_is_a_read_boundary_blocker(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "project"
            project.mkdir()
            secret = root / "outside.env"
            secret.write_text("SYNTHETIC=1\n")
            (project / "safe-name.txt").symlink_to(secret)
            problem = orc._read_boundary_problem(project)
            self.assertIsNotNone(problem)
            self.assertIn("escapes", problem)
            (project / "safe-name.txt").unlink()
            (project / ".env").symlink_to(secret)
            # The generated profile denies this exact secret name.
            self.assertIsNone(orc._read_boundary_problem(project))

    def test_unenforceable_worker_profile_blocks_dispatch_preflight(self):
        class Case(baseline.ControlTests):
            def runTest(self):
                pass

        case = Case()
        case.setUp()
        try:
            case.state.update({
                "require_explorer": True,
                "model_routes": {"explorer": {"provider": "opencode",
                                              "model": "test/model"}},
            })
            real = orc.validate_worker_profile

            def validator(role, dialect="v2"):
                if role == "explorer":
                    raise ValueError(
                        "synthetic unenforceable read/glob/grep boundary")
                return real(role, dialect)

            with patch.object(orc, "validate_worker_profile",
                              side_effect=validator):
                preflight = orc.permission_preflight(
                    case.state, case.cfg, case.project, plan={}, scope="all")
        finally:
            case.tearDown()
            case.doCleanups()
        self.assertFalse(preflight["ok"])
        self.assertTrue(any(item.get("kind") == "worker_profile"
                            and item.get("role") == "explorer"
                            for item in preflight["missing"]), preflight)


class CredentialScrubTests(unittest.TestCase):
    def test_url_query_and_proxy_credentials_are_removed(self):
        with patch.dict(os.environ, {
                "HTTPS_PROXY": "http://alice:synthetic-secret@proxy.invalid:8080/?token=zz",
                "PIP_INDEX_URL": "https://user:synthetic-pass@index.invalid/simple?token=q&x=2",
                "NORMAL_URL": "https://example.invalid/path?x=1"}):
            env = orc.scrubbed_env()
        self.assertEqual(env["HTTPS_PROXY"], "http://proxy.invalid:8080/")
        self.assertEqual(env["PIP_INDEX_URL"],
                         "https://index.invalid/simple?x=2")
        self.assertEqual(env["NORMAL_URL"], "https://example.invalid/path?x=1")
        for value in env.values():
            self.assertNotIn("synthetic-secret", value)
            self.assertNotIn("synthetic-pass", value)
            self.assertNotIn("token=", value)

    def test_diagnostic_projection_scrubs_synthetic_urls(self):
        synthetic = {
            "proxy": "http://u:p@proxy.invalid/?access_token=abc",
            "route": "https://route.invalid/v1?signature=sig&model=safe",
            "note": "unchanged",
        }
        scrubbed = orc.scrub_diagnostic(synthetic)
        self.assertEqual(scrubbed["proxy"], "http://proxy.invalid/")
        self.assertEqual(scrubbed["route"],
                         "https://route.invalid/v1?model=safe")
        self.assertEqual(scrubbed["note"], "unchanged")
        self.assertNotIn("access_token", json.dumps(scrubbed))
        self.assertNotIn("signature", json.dumps(scrubbed))

    def test_installer_diagnostic_path_scrubs_synthetic_values(self):
        path = Path(orc.HERE) / "install_wsl.py"
        spec = importlib.util.spec_from_file_location("abdullah_install_wsl_test", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        result = module.redact_diagnostic(
            "https://user:pass@host.invalid/x?token=synthetic&ok=1")
        self.assertEqual(result, "https://host.invalid/x?ok=1")
        self.assertNotIn("synthetic", result)


if __name__ == "__main__":
    unittest.main()
