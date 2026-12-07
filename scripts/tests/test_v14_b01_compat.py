"""v1.4 batch 01: saved v1.3.5 runs load and v1 recovery upgrades to v2."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import test_orchestrator as baseline

orc = baseline.orc

SAVED_RUNS = (
    "20261128T144745-7a4d5a40",
    "20261205T203356-775e4a5a",
)
LIVE_ROOT = Path.home() / ".local/state/abdullah-orchestrator/runs"


class SavedRunCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        state_patch = patch.object(orc, "DEFAULT_STATE", self.root / "runs")
        state_patch.start()
        self.addCleanup(state_patch.stop)

    def test_saved_v135_runs_load_from_copies(self):
        loaded = 0
        for run_id in SAVED_RUNS:
            source = LIVE_ROOT / run_id
            if not source.is_dir():
                continue
            target = self.root / "runs" / run_id
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(source, target)
            folder, state = orc.load(run_id)
            self.assertEqual(folder, target)
            self.assertIsInstance(state, dict)
            self.assertEqual(state.get("schema_version"),
                             orc.STATE_SCHEMA_VERSION)
            self.assertIsInstance(orc.state_compatibility(state), dict)
            self.assertTrue(orc.retry_boundary_key(state))
            loaded += 1
        if loaded == 0:
            self.skipTest("no saved v1.3.5 runs are available on this host")

    def test_v1_recovery_record_upgrades_without_reopening_exhaustion(self):
        state = {
            "id": "test-run00", "status": "paused", "phase": "review",
            "batch_index": 0, "plan_revision": 1, "amendment_epoch": 0,
            "automatic_continuation": {
                "version": orc.CONTINUATION_VERSION, "enabled": True,
                "mode": "per_run_local_supervisor"},
            "automatic_recovery": {
                "version": 1, "enabled": True, "boundary_key": "review|0|1|0",
                "attempts": 5, "window_started_at": orc.now(),
                "window_expires_at": orc.now(), "next_attempt_at": None,
                "last_failure_class": "transient", "last_failure_at": orc.now(),
                "exhausted": True, "state": "exhausted"},
            "retry_ledger": {"version": orc.RETRY_LEDGER_VERSION, "boundaries": {
                "review|0|1|0": {
                    "version": orc.RETRY_LEDGER_VERSION, "attempts": [],
                    "exhausted": True,
                    "exhausted_reason": "retry_budget"}}}}
        changed = orc._upgrade_recovery_records(state)
        self.assertTrue(changed)
        record = state["automatic_recovery"]
        self.assertEqual(record["version"],
                         orc.AUTOMATIC_RECOVERY_POLICY_VERSION)
        self.assertTrue(record["exhausted"])
        self.assertEqual(record["upgraded_from_version"], 1)
        for field in ("resume_not_before", "wait_class", "quota_wait_seconds",
                      "network_wait_seconds"):
            self.assertIn(field, record)
        view = orc._automatic_recovery_view(state)
        self.assertEqual(view["state"], "exhausted")
        admission = orc._automatic_recovery_conditions(state)
        self.assertFalse(admission["allowed"])


if __name__ == "__main__":
    unittest.main()
