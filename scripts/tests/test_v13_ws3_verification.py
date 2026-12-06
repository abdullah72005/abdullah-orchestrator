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
    def test_worktree_and_git_metadata_changes_change_signature(self):
        before = self.snapshot()
        self.assertEqual(orc.signature(before),
                         orc.signature(self.snapshot(str(self.project))))

        # The executable bit is part of the recorded worktree state.
        (self.project / "app.py").chmod(0o755)
        after = self.snapshot()
        self.assertNotEqual(orc.signature(before), orc.signature(after))
        self.assertIn("mode=755", after["changed"]["app.py"])
        (self.project / "app.py").chmod(0o644)

        # A checkout-local exclusion rule changes the observed source.
        clean = orc.signature(self.snapshot())
        exclude = self.project / ".git" / "info" / "exclude"
        exclude.write_text("hidden-by-local-exclude.py\n")
        after = self.snapshot()
        self.assertNotEqual(clean, orc.signature(after))
        self.assertEqual(after["git_excludes"]["info_exclude"],
                         orc._sha256_file(exclude))

        # Assume-unchanged and skip-worktree edits are still observed.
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

        # Submodule content is part of the source signature.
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

    def test_disabled_heuristic_reports_declared_only_incomplete(self):
        cfg = shipped_config()
        cfg["verification"]["runtime_inputs"]["heuristic"] = False
        manifest = orc.runtime_input_manifest(self.project, cfg)
        self.assertFalse(manifest["complete"])
        self.assertFalse(manifest["heuristic"])
        self.assertEqual(manifest["coverage"], "declared_and_configured_only")
        snapshot = orc.source_snapshot(self.project, cfg=cfg)
        self.assertFalse(snapshot["provenance_complete"])

    def test_disposable_outputs_are_exempt_but_tracked_files_are_not(self):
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

        # A tracked file can never be declared disposable.
        tracked_cfg = shipped_config()
        tracked_cfg["verification"]["runtime_inputs"]["disposable"] = ["app.py"]
        before = orc.source_snapshot(self.project, cfg=tracked_cfg)
        (self.project / "app.py").write_text("value = 2\n")
        after = orc.source_snapshot(self.project, cfg=tracked_cfg)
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

    def _compose_runner(self, project, image_id, executed_image_id=None,
                        container_id="c" * 64):
        executed_image_id = executed_image_id or image_id
        ps_calls = {"count": 0}

        def runner(argv, **kwargs):
            if Path(str(argv[0])).name != "docker":
                raise AssertionError(f"Unexpected docker binary {argv[0]}")
            if argv[1:2] == ["compose"] and "config" in argv:
                return subprocess.CompletedProcess(
                    argv, 0, stdout=self.compose_config(project))
            if argv[1:2] == ["compose"] and argv[-2:] == ["ps", "-aq"]:
                ps_calls["count"] += 1
                # First observation is the pre-run snapshot; the second sees
                # exactly the one-off container the run created.
                stdout = "" if ps_calls["count"] == 1 else container_id + "\n"
                return subprocess.CompletedProcess(argv, 0, stdout=stdout)
            if argv[1:2] == ["image"] and "inspect" in argv:
                return subprocess.CompletedProcess(argv, 0, stdout=image_id + "\n")
            if argv[1:2] == ["inspect"]:
                return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({
                    "Id": container_id, "Name": "/demo_web_run_x",
                    "Image": executed_image_id,
                    "Config": {"Image": "demo:test", "WorkingDir": "/workspace",
                               "Env": ["A=1"], "User": "",
                               "Labels": {"com.docker.compose.service": "web",
                                          "com.docker.compose.oneoff": "True",
                                          "com.docker.compose.project": "demo"}},
                    "Mounts": [{"Type": "bind", "Source": str(project),
                                "Destination": "/workspace", "ReadOnly": False}],
                    "State": {"Status": "exited"}}))
            raise AssertionError(f"Unexpected Docker probe {argv}")
        return runner

    def test_compose_run_binds_the_actual_one_off_container(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            image_id = "sha256:" + "a" * 64
            with patch.object(orc.subprocess, "run",
                              side_effect=self._compose_runner(project, image_id)):
                proof = orc.check_docker_source(
                    project, ["docker", "compose", "run", "--rm", "web", "pytest"])
                self.assertFalse(proof["attested"])
                self.assertTrue(proof["pending_container_binding"])
                proof = orc.finalize_docker_source(proof, project)
            self.assertTrue(proof["attested"], proof)
            self.assertEqual(proof["image_id"], image_id)
            self.assertEqual(proof["service_image_id"], image_id)
            self.assertEqual(proof["container_id"], "c" * 64)
            self.assertEqual(proof["execution_context"]["image_id"], image_id)
            self.assertEqual(proof["execution_context"]["container_id"], "c" * 64)
            self.assertEqual(proof["working_dir"], "/workspace")
            self.assertEqual(proof["source_mount"]["source"],
                             str(project.resolve()))

    def test_compose_run_refuses_a_different_executed_image_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            service_image_id = "sha256:" + "a" * 64
            executed_image_id = "sha256:" + "b" * 64
            with patch.object(
                    orc.subprocess, "run",
                    side_effect=self._compose_runner(
                        project, service_image_id, executed_image_id)):
                proof = orc.check_docker_source(
                    project, ["docker", "compose", "run", "--rm", "web", "pytest"])
                proof = orc.finalize_docker_source(proof, project)
            self.assertFalse(proof["attested"])
            self.assertIn("differs", proof["binding_error"])

    def test_attestation_breaking_docker_overrides_are_neither_recipes_nor_attestable(self):
        options = (["--entrypoint", "/bin/sh"], ["-v", "/tmp:/work"],
                   ["--user", "1000"], ["--name", "fixed"],
                   ["--env-file", ".env"])
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            for option in options:
                with self.subTest(layer="attestation", option=option[0]):
                    with self.assertRaisesRegex(RuntimeError, "attestation-breaking"):
                        orc.check_docker_source(
                            project,
                            ["docker", "compose", "run", *option, "web", "pytest"])
        for argv in (
                ["docker", "compose", "run", "--user", "1000", "web", "pytest"],
                ["docker", "compose", "run", "-v", "/tmp:/work", "web", "pytest"],
                ["docker", "compose", "run", "--entrypoint", "/bin/sh", "web", "pytest"],
                ["docker", "compose", "run", "--env-file", ".env", "web", "pytest"]):
            with self.subTest(layer="policy", argv=argv):
                decision = orc.verification_command_policy(argv, shipped_config())
                self.assertFalse(decision["allowed"], decision)
        # Ordinary local Compose setup/cleanup and a shell-wrapped inner check
        # are admitted; evidence adaptation is covered separately.
        for argv in (["docker", "compose", "up", "-d", "web"],
                     ["docker", "compose", "down", "-v"],
                     ["docker", "compose", "run", "web", "bash", "-c", "pytest"]):
            with self.subTest(layer="ordinary", argv=argv):
                decision = orc.verification_command_policy(argv, shipped_config())
                self.assertTrue(decision["allowed"], decision)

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
                "service_image_id": "sha256:" + "b" * 64,
                "container_id": "c" * 64, "working_dir": "/workspace",
                "execution_bound": True, "binding_method": "attempt-label",
                "attempt_id": "attempt-1",
                "attempt_label": "abdullah.attempt=attempt-1",
                "service": "web", "source": str(project.resolve()),
                "source_mount": {"source": str(project.resolve()),
                                 "container": "/workspace", "read_only": False},
                "matching_mounts": [{"source": str(project.resolve()),
                                     "container": "/workspace",
                                     "read_only": False}],
                "execution_context": {"operation": "run", "service": "web",
                                      "image_id": "sha256:" + "b" * 64,
                                      "service_image_id": "sha256:" + "b" * 64,
                                      "container_id": "c" * 64,
                                      "working_dir": "/workspace",
                                      "attempt_id": "attempt-1",
                                      "attempt_label": "abdullah.attempt=attempt-1"},
                "attestation_overrides": [],
            }
            for label, proof in (
                    ("not_attested", {**good, "attested": False}),
                    ("no_image_id", {**good, "image_id": None}),
                    ("no_container", {**good, "container_id": None}),
                    ("wrong_executed_image",
                     {**good, "image_id": "sha256:" + "d" * 64}),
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
    def test_profiles_scope_env_access_by_role_and_allow_example(self):
        for dialect in ("v1", "v2"):
            for role in ("explorer", "reviewer", "implementer"):
                with self.subTest(dialect=dialect, role=role):
                    self.assertTrue(orc.validate_worker_profile(role, dialect))
                    profile = orc.opencode_profile(role, dialect)
                    if dialect == "v2":
                        rules = profile["permissions"]

                        def effective(action, path):
                            return orc.v2_effective_permission(rules, action, path)
                    else:
                        permission = profile["permission"]

                        def effective(action, path):
                            return orc._v1_effective_permission(
                                permission, action, path)
                    expected = "allow" if role == "implementer" else "deny"
                    for action in ("read", "glob", "grep"):
                        self.assertEqual(effective(action, ".env"), expected)
                        self.assertEqual(effective(action, ".env.example"), "allow")
                        if dialect == "v2":
                            self.assertEqual(
                                effective(action, "config/.env.production"),
                                expected)
                    if role == "implementer":
                        self.assertEqual(effective("edit", ".env"), "allow")
                    else:
                        self.assertEqual(effective("edit", ".env"), "deny")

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
    def test_credentials_are_scrubbed_from_env_diagnostics_and_installer(self):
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

        # Diagnostic projections drop URL credentials and secret query keys.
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

        # The installer diagnostic path applies the same redaction.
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
