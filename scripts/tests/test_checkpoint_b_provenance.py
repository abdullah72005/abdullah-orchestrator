"""Checkpoint B: verification provenance and command policy."""
from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import test_orchestrator as baseline

orc = baseline.orc


class CheckpointBProvenance(unittest.TestCase):
    def setUp(self):
        baseline.ControlTests.setUp(self)
        self.env_file = self.project / ".env"
        self.env_file.write_text("FEATURE=1\n")
        self.compose = self.project / "docker-compose.yml"
        self.compose.write_text("services:\n  web:\n    image: test\n")

    def test_source_snapshot_attests_runtime_inputs_and_environment(self):
        snap = orc.source_snapshot(self.project, cfg=self.cfg)
        self.assertEqual(snap["provenance_version"], orc.SOURCE_PROVENANCE_VERSION)
        self.assertTrue(snap["provenance_complete"])
        self.assertIn(".env", snap["runtime_inputs"]["files"])
        self.assertIn("docker-compose.yml", snap["runtime_inputs"]["files"])
        self.assertIn("PATH", snap["environment"]["values"])
        self.assertEqual(snap["configuration"]["available"], True)
        before = orc.signature(snap)
        self.env_file.write_text("FEATURE=2\n")
        self.assertNotEqual(before, orc.signature(orc.source_snapshot(self.project, cfg=self.cfg)))

    def test_ignored_nested_runtime_input_change_invalidates_evidence(self):
        (self.project / ".gitignore").write_text(".env.local\n")
        nested = self.project / "compose"
        nested.mkdir()
        (nested / ".env.local").write_text("FEATURE=one\n")
        evidence = orc.run_checks(
            self.rundir, self.state, self.cfg, self.project,
            {"title": "runtime", "checks": [[sys.executable, "-c", "print('ok')"]]})
        self.assertTrue(evidence["passed"])
        (nested / ".env.local").write_text("FEATURE=two\n")
        with self.assertRaisesRegex(ValueError, "stale|snapshot|fingerprint"):
            orc.verification_evidence_package(
                {"path": evidence["path"], "passed": True,
                 "candidate_hash": evidence["after_hash"]},
                orc.source_snapshot(self.project, cfg=self.cfg))

    def test_runtime_input_symlinks_bind_target_content_and_completeness(self):
        (self.project / ".gitignore").write_text(".env.link\n.env.outside\n")
        target = self.project / "runtime.env"
        target.write_text("TOKEN=one\n")
        link = self.project / ".env.link"
        link.symlink_to(target.name)
        first = orc.source_snapshot(self.project, cfg=self.cfg)
        self.assertIn(".env.link", first["runtime_inputs"]["files"])
        target.write_text("TOKEN=two\n")
        second = orc.source_snapshot(self.project, cfg=self.cfg)
        self.assertNotEqual(orc.signature(first), orc.signature(second))

        outside = self.root / "outside.env"
        outside.write_text("TOKEN=x\n")
        (self.project / ".env.outside").symlink_to(outside)
        manifest = orc.runtime_input_manifest(self.project, self.cfg)
        self.assertFalse(manifest["complete"])
        self.assertTrue(manifest["files"][".env.outside"]["target_outside_project"])

    def test_incomplete_runtime_manifest_blocks_verification(self):
        manifest = {"version": 2, "complete": False, "truncated": True, "files": {}}
        with patch.object(orc, "runtime_input_manifest", return_value=manifest):
            with self.assertRaisesRegex(RuntimeError, "runtime-input manifest"):
                orc.run_checks(
                    self.rundir, self.state, self.cfg, self.project,
                    {"title": "blocked", "checks": [[sys.executable, "-c", "print('no')"]]})
        self.assertIsNone(orc.read_json(self.rundir / "state.json").get("verification"))

    def test_verification_evidence_is_versioned_and_command_policy_recorded(self):
        evidence = orc.run_checks(
            self.rundir, self.state, self.cfg, self.project,
            {"title": "versioned", "checks": [[sys.executable, "-c", "print('ok')"]]})
        self.assertEqual(evidence["evidence_version"], 2)
        self.assertEqual(evidence["provenance"]["version"], orc.SOURCE_PROVENANCE_VERSION)
        command = evidence["commands"][0]
        self.assertTrue(command["command_policy"]["interpreter_string"])
        self.assertIn(command["command_policy"]["policy"],
                      {"ordinary", "recipe", "exception"})
        if command["command_policy"]["policy"] == "exception":
            exception = command["command_policy"]["exception"]
            self.assertIn(exception["authorized_by"],
                          {"test-operator", "test-harness"})
            self.assertTrue(exception["scope"])
            self.assertEqual(exception["source"], "run_scoped_exception")
        package = orc.verification_evidence_package(
            {"path": evidence["path"], "passed": True,
             "candidate_hash": evidence["after_hash"]},
            evidence["after"], run_id="test-run00")
        self.assertEqual(package["evidence_version"], 2)
        self.assertFalse(package["legacy_evidence"])
        self.assertTrue(package["provenance_complete"])

    def test_command_policy_records_wrappers_and_script_files_as_ordinary(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["verification"].setdefault("command_policy", {})["reject_shell_wrappers"] = True
        policy = orc.verification_command_policy(["bash", "-c", "pytest"], cfg)
        self.assertTrue(policy["shell_wrapper"])
        self.assertTrue(policy["allowed"], policy)
        for argv, key in ((["bash", "-lc", "x"], "shell_wrapper"),
                          (["bash", "-e", "-u", "-c", "x"], "shell_wrapper"),
                          (["python", "-B", "-I", "-c", "x"], "interpreter_string"),
                          (["node", "-p", "1"], "interpreter_string"),
                          (["node", "--eval", "1"], "interpreter_string"),
                          (["ruby", "--eval", "1"], "interpreter_string"),
                          (["python3.10", "-c", "x"], "interpreter_string"),
                          (["python3.11", "-B", "-c", "x"], "interpreter_string"),
                          (["python", "evil.py"], "arbitrary_script"),
                          (["env", "FOO=1", "./run.sh"], "arbitrary_script"),
                          (["docker", "compose", "run", "web", "bash", "-c", "x"],
                           "shell_wrapper")):
            plain = copy.deepcopy(self.cfg)
            plain["verification"]["command_policy"]["exceptions"] = []
            with self.subTest(argv=argv):
                policy = orc.verification_command_policy(argv, plain)
                self.assertTrue(policy[key], policy)
                self.assertTrue(policy["allowed"], policy)
                self.assertIn(key, policy["classification_reasons"])
        # A malformed token still fails before spawn with an actionable label.
        with self.assertRaisesRegex(RuntimeError, "command policy"):
            orc.run_checks(self.rundir, self.state, cfg, self.project,
                           {"title": "malformed", "checks": [["bash", ""]]})

    def test_compose_provenance_records_identity_and_rejects_outside_build(self):
        outside = subprocess.CompletedProcess([], 0, stdout=json.dumps({
            "name": "demo",
            "services": {"web": {
                "build": {"context": "/outside/project"},
                "working_dir": "/workspace",
                "volumes": [{"type": "bind", "source": str(self.project),
                             "target": "/workspace"}]}}}))
        with patch.object(orc.subprocess, "run", return_value=outside):
            with self.assertRaisesRegex(RuntimeError, "outside the candidate checkout"):
                orc.check_docker_source(
                    self.project, ["docker", "compose", "run", "--rm", "web", "pytest"])

        run_reply = subprocess.CompletedProcess([], 0, stdout=json.dumps({
            "name": "demo",
            "services": {"web": {
                "image": "demo:test",
                "build": {"context": ".", "dockerfile": "Dockerfile"},
                "working_dir": "/workspace",
                "user": "1000",
                "environment": {"TOKEN": "secret", "MODE": "test"},
                "volumes": [{"type": "bind", "source": str(self.project),
                             "target": "/workspace"}]}}}))
        image_id = "sha256:" + "a" * 64
        container_id = "c" * 64
        ps_calls = {"count": 0}

        def run_probe(argv, **kwargs):
            if "config" in argv:
                return run_reply
            if argv[-2:] == ["ps", "-aq"]:
                ps_calls["count"] += 1
                return subprocess.CompletedProcess(
                    argv, 0,
                    stdout="" if ps_calls["count"] == 1 else container_id + "\n")
            if Path(str(argv[0])).name == "docker" and argv[1:2] == ["image"]:
                return subprocess.CompletedProcess(argv, 0, stdout=image_id + "\n")
            if Path(str(argv[0])).name == "docker" and argv[1:2] == ["inspect"]:
                return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({
                    "Id": container_id, "Name": "/demo_web_run_x",
                    "Image": image_id,
                    "Config": {"Image": "demo:test", "WorkingDir": "/workspace",
                               "User": "1000", "Env": ["MODE=test", "TOKEN=secret"],
                               "Labels": {"com.docker.compose.service": "web",
                                          "com.docker.compose.oneoff": "True",
                                          "com.docker.compose.project": "demo"}},
                    "Mounts": [{"Type": "bind", "Source": str(self.project),
                                "Destination": "/workspace", "ReadOnly": False}],
                    "State": {"Status": "exited"}}))
            raise AssertionError(f"Unexpected Docker probe {argv}")

        with patch.object(orc.subprocess, "run", side_effect=run_probe):
            proof = orc.check_docker_source(
                self.project, ["docker", "compose", "-f", "docker-compose.yml",
                               "run", "--rm", "web", "pytest"])
            self.assertFalse(proof["attested"])
            proof = orc.finalize_docker_source(proof, self.project)
        self.assertTrue(proof["attested"], proof)
        self.assertEqual(proof["service"], "web")
        self.assertEqual(proof["image"], "demo:test")
        self.assertEqual(proof["build"]["dockerfile"], "Dockerfile")
        self.assertEqual(proof["compose_files"], ["docker-compose.yml"])
        self.assertEqual(proof["environment_keys"], ["MODE", "TOKEN"])
        self.assertNotIn("secret", json.dumps(proof))

        exec_replies = [
            subprocess.CompletedProcess([], 0, stdout="cid123\n"),
            subprocess.CompletedProcess([], 0, stdout=json.dumps({
                "Id": "cid123", "Name": "/demo_web_1",
                "Image": "sha256:" + "1" * 64,
                "Config": {"Image": "demo:test", "WorkingDir": "/workspace",
                           "User": "1000", "Env": ["MODE=test", "TOKEN=secret"],
                           "Labels": {
                               "com.docker.compose.service": "web",
                               "com.docker.compose.project": "demo",
                               "com.docker.compose.container-number": "1",
                               "com.docker.compose.oneoff": "False"}},
                "Mounts": [{"Type": "bind", "Source": str(self.project),
                            "Destination": "/workspace"}]}))]
        with patch.object(orc.subprocess, "run", side_effect=exec_replies):
            proof = orc.check_docker_source(
                self.project, ["docker", "compose", "-f", "docker-compose.yml",
                               "exec", "web", "pytest"])
        self.assertTrue(proof["attested"])
        self.assertEqual(proof["image_id"], "sha256:" + "1" * 64)
        self.assertEqual(proof["user"], "1000")
        self.assertEqual(proof["environment_keys"], ["MODE", "TOKEN"])
        self.assertNotIn("secret", json.dumps(proof))

    def test_signature_is_stable_across_environments_and_processes(self):
        snap = orc.source_snapshot(self.project, cfg=self.cfg)
        with patch.dict(os.environ, {"PYTHONPATH": "/tmp/changed-path"}):
            current = orc.source_snapshot(self.project, cfg=self.cfg)
        self.assertEqual(orc.signature(snap), orc.signature(current))
        self.assertNotEqual(snap.get("environment"), current.get("environment"))
        self.assertNotEqual(orc.content_hash({"invariants": ["a"]}),
                            orc.content_hash({"invariants": ["b"]}))
        self.assertNotEqual(orc.signature(snap), orc.content_hash({"invariants": ["a"]}))

        code = (
            "import importlib.util, json, sys\n"
            "from pathlib import Path\n"
            "spec=importlib.util.spec_from_file_location('o', sys.argv[1])\n"
            "o=importlib.util.module_from_spec(spec); spec.loader.exec_module(o)\n"
            "print(o.signature(o.source_snapshot(Path(sys.argv[2]), cfg=o.config())))\n")
        module = Path(orc.__file__)
        env = {**os.environ, "ABDULLAH_CONFIG": str(orc.HERE / "config.example.json")}
        one = subprocess.check_output([sys.executable, "-c", code, str(module),
                                       str(self.project)], env=env, text=True).strip()
        env["PYTHONPATH"] = "/tmp/different-path"
        two = subprocess.check_output([sys.executable, "-c", code, str(module),
                                       str(self.project)], env=env, text=True).strip()
        self.assertEqual(one, two)

    def test_evidence_rejects_missing_provenance_and_marks_legacy(self):
        snap = orc.source_snapshot(self.project, cfg=self.cfg)
        candidate = orc.signature(snap)
        log = self.root / "unprovenanced.log"
        log.write_text("ok")
        path = self.root / "unprovenanced.json"
        orc.atomic_json(path, {
            "evidence_version": 2, "candidate": snap, "after": snap,
            "candidate_hash": candidate, "after_hash": candidate,
            "passed": True, "source_unchanged": True,
            "commands": [{"argv": ["true"], "returncode": 0, "log": str(log)}]})
        with self.assertRaisesRegex(ValueError, "provenance|manifest"):
            orc.verification_evidence_package(
                {"path": str(path), "passed": True, "candidate_hash": candidate}, snap)

        legacy_log = self.root / "legacy.log"
        legacy_log.write_text("ok")
        legacy_path = self.root / "legacy-verification.json"
        orc.atomic_json(legacy_path, {
            "candidate": snap, "after": snap, "candidate_hash": candidate,
            "after_hash": candidate, "passed": True, "source_unchanged": True,
            "commands": [{"argv": ["true"], "returncode": 0, "log": str(legacy_log)}]})
        package = orc.verification_evidence_package(
            {"path": str(legacy_path), "passed": True, "candidate_hash": candidate}, snap)
        self.assertEqual(package["evidence_version"], 1)
        self.assertTrue(package["legacy_evidence"])
        self.assertFalse(package["provenance_complete"])

        accept_path = self.root / "legacy-accept.json"
        orc.atomic_json(accept_path, {
            "candidate": snap, "after": snap, "candidate_hash": candidate,
            "after_hash": candidate, "passed": True, "source_unchanged": True,
            "commands": [{"argv": ["true"], "returncode": 0, "log": str(legacy_log)}]})
        self.state.update(phase="accept",
                          plan={"batches": [{"title": "one", "checks": [["true"]]}]},
                          verification={"path": str(accept_path), "candidate_hash": candidate,
                                        "passed": True},
                          review={"status": "complete", "findings": []})
        with patch.object(orc, "run_checks") as checks:
            orc.advance(self.rundir, self.state, self.cfg)
        checks.assert_not_called()
        self.assertEqual(self.state["status"], "blocked")
        self.assertIn("Legacy verification", self.state["pause_reason"])

    def test_contract_v2_is_enforced_and_legacy_is_marked(self):
        with self.assertRaisesRegex(ValueError, "files|evidence"):
            orc.validate_report("implementer", {"contract_version": 2,
                                                "status": "complete", "summary": "x"})
        legacy = orc.validate_report("implementer", {"status": "complete", "summary": "x"})
        self.assertNotIn("legacy_contract", legacy)
        with self.assertRaisesRegex(ValueError, "invariants"):
            orc.validate_report("plan", {"contract_version": 2, "status": "complete",
                                         "summary": "x", "batches": [{"title": "x", "goal": "x",
                                         "acceptance": ["ok"], "checks": [["true"]],
                                         "risk": "ordinary"}], "blocker": ""})

    def test_legacy_acknowledgment_is_explicit_and_cannot_certify_completion(self):
        base = copy.deepcopy(self.state)
        snap = orc.source_snapshot(self.project, cfg=self.cfg)
        candidate = orc.signature(snap)
        path = self.root / "legacy-ack.json"
        orc.atomic_json(path, {})
        self.state.update(verification={"path": str(path), "candidate_hash": candidate,
                                       "passed": True})
        orc.save(self.rundir, self.state)
        result = orc.acknowledge_legacy_verification(
            "test-run00", "user inspected old evidence", "no re-run available")
        self.assertTrue(result["ok"])
        self.assertEqual(result["legacy_verification_acknowledged"]["reason"],
                         "user inspected old evidence")
        saved = orc.read_json(self.rundir / "state.json")
        saved["verification"]["evidence_version"] = 2
        orc.save(self.rundir, saved)
        with self.assertRaisesRegex(RuntimeError, "already attested"):
            orc.acknowledge_legacy_verification("test-run00", "x", "y")

        self.state = copy.deepcopy(base)
        batch = {"title": "one", "checks": [["true"]]}
        self.state.update(phase="accept", plan={"batches": [batch]},
                          verification={"path": str(path), "candidate_hash": candidate,
                                        "passed": True},
                          review={"status": "complete", "findings": []},
                          single_batch_fast_path=True)
        orc.save(self.rundir, self.state)
        orc.acknowledge_legacy_verification("test-run00", "legacy inspected", "accept")
        self.state = orc.read_json(self.rundir / "state.json")
        with patch.object(orc, "run_checks"), patch.object(orc, "strong_call"):
            orc.advance(self.rundir, self.state, self.cfg)
        self.assertNotEqual(self.state["status"], "complete")
        self.assertEqual(self.state["phase"], "verify")
        self.assertIn("Legacy verification", self.state["pause_reason"])
        self.assertIsNone(self.state["verification"])

    def test_baseline_environment_change_does_not_pause_implement(self):
        snap = orc.source_snapshot(self.project, cfg=self.cfg)
        batch = {"title": "one", "goal": "change", "acceptance": ["works"],
                 "checks": [["true"]], "risk": "ordinary"}
        self.state.update(phase="implement", plan={"batches": [batch]},
                          plan_version=orc.content_hash({"batches": [batch]}),
                          baseline=snap, batch_index=0,
                          handoff_authorization={"explicit_user_authorization": True})
        report = {"contract_version": 2, "status": "complete", "summary": "done",
                  "files": ["app.py"], "tests": [], "evidence": ["app.py:1"],
                  "unknowns": [], "blocker": ""}
        with patch.dict(os.environ, {"PYTHONPATH": "/tmp/only-env-change"}), \
                patch.object(orc, "call_model", return_value=(report, {"id": "job"})) as model:
            orc.advance(self.rundir, self.state, self.cfg)
        model.assert_called_once()
        self.assertEqual(self.state["phase"], "verify")


if __name__ == "__main__":
    unittest.main()
