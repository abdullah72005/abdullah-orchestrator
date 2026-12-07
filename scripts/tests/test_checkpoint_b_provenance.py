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

if __name__ == "__main__":
    unittest.main()
