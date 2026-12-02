"""v3.1 schema-3 migration: recorded routes only, backup-first and reversible."""
from __future__ import annotations

import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import test_orchestrator as baseline
orc = baseline.orc


def recorded_routes():
    return {
        "architect": {"provider": "codex", "model": "gpt-6.1-sol",
                      "effort": "high", "billing": "subscription"},
        "explorer": {"provider": "opencode", "model": "opencode-go/small",
                     "effort": "low", "billing": "go"},
        "implementer": {"provider": "opencode", "model": "opencode-go/large",
                        "effort": "high", "billing": "go"},
        "reviewer": {"provider": "opencode", "model": "opencode-go/large",
                     "effort": "high", "billing": "go"},
    }


class RouteMigrationTests(unittest.TestCase):
    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

    def setUp(self):
        baseline.ControlTests.setUp(self)
        bin_dir = self.root / "migration-bin"
        bin_dir.mkdir()
        fake = bin_dir / "opencode"
        fake.write_text("#!/usr/bin/env python3\n"
                        "import sys\n"
                        "print('1.18.35' if '--version' in sys.argv else '--help')\n")
        fake.chmod(0o755)
        env_patch = patch.dict(os.environ, {
            "PATH": str(bin_dir) + ":" + os.environ["PATH"]})
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def legacy_state(self, **updates):
        self.state.update({
            "schema_version": 2,
            "config_schema_version": 2,
            "status": "paused",
            "phase": "accept",
            "plan": {"batches": [{"title": "one", "checks": [["true"]]}]},
            "plan_version": "plan-v1",
            "model_routes": recorded_routes(),
            "verification": {"path": "/old/verification.json", "passed": True},
            "review": {"status": "complete", "findings": []},
            "check_progress": {"identity": {}, "finished": True},
            "single_batch_verification": {"path": "/old/batch.json"},
            "architect_verdict": {"verdict": "approved"},
            "final_verdict": {"verdict": "approved"},
            "accepted_batches": [{"index": 0}],
            "completed_jobs": [
                {"id": "decision-1", "kind": "decision", "role": "architect",
                 "status": "complete", "path": "/old/decision"},
                {"id": "impl-1", "kind": "implementer", "role": "implementer",
                 "status": "complete", "path": "/old/impl",
                 "route": {"provider": "opencode", "model": "opencode-go/large",
                           "effort": "high", "billing": "go"}}],
        })
        self.state.update(updates)
        orc.save(self.rundir, self.state)
        return self.state

    def test_backup_first_migration_uses_recorded_routes_and_invalidates_approvals(self):
        for phase, expected_phase in (("accept", "verify"), ("integrate", "integrate")):
            with self.subTest(phase=phase):
                self.legacy_state(phase=phase, batch_index=2)
                before_bytes = (self.rundir / "state.json").read_bytes()
                before = orc.state_compatibility(self.state)
                self.assertEqual(before["status"], "migration_required")
                result = orc.migrate_run("test-run00", backup_dir=self.root / "backups")
                self.assertTrue(result["migrated"])
                self.assertTrue(Path(result["backup"]).is_file())
                self.assertEqual(Path(result["backup"]).read_bytes(), before_bytes)
                state = orc.read_json(self.rundir / "state.json")
                self.assertEqual(state["schema_version"], orc.STATE_SCHEMA_VERSION)
                self.assertEqual(state["config_schema_version"], orc.CONFIG_SCHEMA_VERSION)
                self.assertEqual(state["migration_route_source"], "recorded_routes")
                for role in ("explorer", "implementer", "reviewer"):
                    self.assertEqual(state["model_routes"][role]["worker_provider"],
                                     "opencode-go")
                self.assertIsNone(state["verification"])
                self.assertIsNone(state["review"])
                self.assertIsNone(state["check_progress"])
                self.assertIsNone(state["final_verdict"])
                self.assertEqual(state["phase"], expected_phase)
                self.assertIn("decision-1", [job["id"] for job in
                                             state["migration_invalidated_jobs"]])
                self.assertNotIn("decision-1", [job["id"] for job in
                                                state["completed_jobs"]])
                self.assertEqual(state["status"], "paused")
                self.assertEqual(state["accepted_batches"], [{"index": 0}])
                self.assertEqual(orc.state_compatibility(state)["status"], "current")

    def test_restore_refuses_corrupt_or_mismatched_backup_and_active_destination(self):
        self.legacy_state()
        before = (self.rundir / "state.json").read_bytes()
        bad = self.root / "bad-backup.json"
        bad.write_text("{invalid")
        with self.assertRaisesRegex(RuntimeError, "invalid JSON"):
            orc.restore_run("test-run00", bad, "restore")
        self.assertEqual((self.rundir / "state.json").read_bytes(), before)
        valid = orc.read_json(self.rundir / "state.json")
        cases = [
            ({**valid, "id": "other-run"}, "identity"),
            ({**valid, "project": str(self.root / "other-project")}, "project"),
            ({**valid, "status": "running"}, "running"),
            ({**valid, "status": "uncertain"}, "uncertain"),
            ({**valid, "status": "paused", "active_job": {"id": "live"}},
             "active or uncertain"),
            ({**valid, "schema_version": orc.STATE_SCHEMA_VERSION + 1}, "newer"),
        ]
        for index, (backup_state, pattern) in enumerate(cases):
            with self.subTest(pattern=pattern):
                path = self.root / f"invalid-{index}.json"
                orc.atomic_json(path, backup_state)
                with self.assertRaisesRegex((ValueError, RuntimeError), pattern):
                    orc.restore_run("test-run00", path, "restore")
                self.assertEqual((self.rundir / "state.json").read_bytes(), before)
        self.assertFalse((self.rundir / "restores").exists())
        # An active/uncertain destination is refused before the backup is read.
        active_backup = self.root / "valid-backup.json"
        orc.atomic_json(active_backup, valid)
        self.state["active_job"] = {"id": "live", "status": "uncertain"}
        self.state["status"] = "uncertain"
        orc.save(self.rundir, self.state)
        with self.assertRaisesRegex(RuntimeError, "active or uncertain"):
            orc.restore_run("test-run00", active_backup, "restore")
        state = orc.read_json(self.rundir / "state.json")
        self.assertEqual(state["active_job"]["id"], "live")
        self.assertNotEqual(before, (self.rundir / "state.json").read_bytes())

    def test_write_failure_keeps_pre_restore_state_and_audit(self):
        self.legacy_state()
        before = (self.rundir / "state.json").read_bytes()
        backup = self.root / "restore-backup.json"
        orc.atomic_json(backup, orc.read_json(self.rundir / "state.json"))
        original_atomic_json = orc.atomic_json

        def failing(path, value):
            if Path(path).name == "state.json":
                raise OSError("simulated disk failure")
            return original_atomic_json(path, value)

        with patch.object(orc, "atomic_json", side_effect=failing):
            with self.assertRaisesRegex(OSError, "simulated"):
                orc.restore_run("test-run00", backup, "restore")
        self.assertEqual((self.rundir / "state.json").read_bytes(), before)
        audits = list((self.rundir / "restores").glob("pre-restore-*.json"))
        self.assertEqual(len(audits), 1)
        self.assertTrue(audits[0].is_file())
        self.assertEqual(orc.read_json(backup)["id"], "test-run00")

    def test_valid_restore_records_provenance_and_reverses_the_migration(self):
        self.legacy_state()
        migrated = orc.migrate_run("test-run00", backup_dir=self.root / "backups")
        post_migration = (self.rundir / "state.json").read_bytes()
        before_iteration = orc.read_json(self.rundir / "state.json")
        result = orc.restore_run("test-run00", migrated["backup"], "restore")
        self.assertTrue(result["ok"])
        self.assertTrue(Path(result["pre_restore"]).is_file())
        audit = orc.read_json(Path(result["pre_restore"]))
        self.assertEqual(audit["backup"], migrated["backup"])
        self.assertEqual(audit["state"]["id"], "test-run00")
        self.assertNotEqual(post_migration, (self.rundir / "state.json").read_bytes())
        self.assertTrue(before_iteration["migrated_at"])
        restored = orc.read_json(self.rundir / "state.json")
        self.assertEqual(restored["restore_backup"], migrated["backup"])
        self.assertEqual(restored["schema_version"], 2)
        # Rollback restores the exact pre-migration evidence and approvals.
        self.assertEqual(restored["verification"], {"path": "/old/verification.json",
                                                    "passed": True})
        self.assertEqual(restored["review"], {"status": "complete", "findings": []})
        self.assertIn("decision-1", [job["id"] for job in restored["completed_jobs"]])
        self.assertEqual(result["compatibility"]["status"], "migration_required")

    def test_migration_refusals_leave_state_and_backups_untouched(self):
        inconsistent = recorded_routes()
        inconsistent["implementer"] = {"provider": "opencode",
                                       "worker_provider": "other",
                                       "model": "opencode-zen/model",
                                       "effort": "high", "billing": "api"}
        unbillable = recorded_routes()
        unbillable["implementer"] = {"provider": "opencode",
                                     "model": "opencode-zen/model",
                                     "effort": "high"}
        cases = [
            ("insufficient routes",
             {"model_routes": {}, "completed_jobs": []},
             "Insufficient recorded route"),
            ("unbillable saved route", {"model_routes": unbillable},
             "billing is required"),
            ("active job", {"active_job": {"id": "live"}}, "active or uncertain"),
            ("running status", {"active_job": None, "status": "running"},
             "Interrupt and pause"),
            ("newer schema", {"schema_version": orc.STATE_SCHEMA_VERSION + 1},
             "newer"),
            ("inconsistent route", {"model_routes": inconsistent},
             "contradicts model prefix"),
        ]
        for name, updates, pattern in cases:
            with self.subTest(name=name):
                self.legacy_state(**updates)
                before = (self.rundir / "state.json").read_bytes()
                backups = self.root / f"backups-{name.replace(' ', '-')}"
                with self.assertRaisesRegex((ValueError, RuntimeError), pattern):
                    orc.migrate_run("test-run00", backup_dir=backups)
                self.assertEqual((self.rundir / "state.json").read_bytes(), before)
                self.assertFalse(backups.exists())

    def test_explicit_and_job_supplied_routes_are_reviewed_and_applied(self):
        self.legacy_state(model_routes={}, completed_jobs=[])
        mapping = recorded_routes()
        mapping["implementer"] = {"provider": "opencode-zen",
                                  "model": "opencode-zen/model", "effort": "high",
                                  "billing": "api"}
        result = orc.migrate_run("test-run00", backup_dir=self.root / "backups",
                                 route_map=mapping)
        self.assertEqual(result["route_source"], "explicit_mapping")
        state = orc.read_json(self.rundir / "state.json")
        self.assertEqual(state["model_routes"]["implementer"]["worker_provider"],
                         "opencode-zen")
        self.assertEqual(state["model_routes"]["implementer"]["billing"], "api")
        # Without an explicit map, completed jobs supply the recorded routes.
        routes = recorded_routes()
        jobs = [{"id": role, "kind": role, "role": role, "status": "complete",
                 "route": route} for role, route in routes.items()]
        self.legacy_state(model_routes={}, completed_jobs=jobs)
        result = orc.migrate_run("test-run00", backup_dir=self.root / "backups")
        state = orc.read_json(self.rundir / "state.json")
        self.assertEqual(result["route_source"], "recorded_routes")
        self.assertEqual(state["model_routes"]["architect"]["model"], "gpt-6.1-sol")

    def test_legacy_config_normalization_and_newer_schema_rejection(self):
        cfg = orc.read_json(orc.HERE / "config.example.json")
        cfg["schema_version"] = 2
        for spec in cfg["workers"].values():
            spec.pop("provider", None)
            spec.pop("billing", None)
        orc.atomic_json(orc.CONFIG_PATH, cfg)
        before = Path(orc.CONFIG_PATH).read_bytes()
        loaded = orc.config()
        self.assertEqual(loaded["schema_version"], 2)
        route = orc.model_route(loaded, "codex", "implementer", project=self.project)
        self.assertEqual(route["worker_provider"], "opencode-go")
        self.assertEqual(route["billing"], "go")
        self.assertEqual(Path(orc.CONFIG_PATH).read_bytes(), before)
        cfg = orc.read_json(orc.HERE / "config.example.json")
        cfg["schema_version"] = orc.CONFIG_SCHEMA_VERSION + 1
        orc.atomic_json(orc.CONFIG_PATH, cfg)
        with self.assertRaisesRegex(ValueError, "newer"):
            orc.config()



if __name__ == "__main__":
    unittest.main()
