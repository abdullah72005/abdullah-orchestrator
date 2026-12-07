"""v3.1 whole-stage deadline: checks and strong calls share one budget."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

import test_orchestrator as baseline
orc = baseline.orc


class MarkerGatedBudget:
    """Test-only deadline value that clips only after a start marker exists.

    Under load, preflight work can consume the whole stage budget before the
    decision child is spawned, turning this test into the pre-spawn timeout
    branch.  Returning this object from ``remaining_budget`` lets the spawn
    happen; its first comparison waits (bounded) for the fake decision's
    marker and then applies the genuine remaining stage budget, or a minimal
    positive clip if the deadline already elapsed while starting up.
    """

    def __init__(self, marker, deadline, configured, wait=10.0, expired=0.05):
        self.marker = Path(marker)
        self.deadline = deadline
        self.configured = float(configured)
        self.wait = float(wait)
        self.expired = float(expired)

    def _clip(self):
        until = time.monotonic() + self.wait
        while time.monotonic() < until:
            if self.marker.exists():
                remaining = (self.deadline - time.monotonic()
                             if self.deadline is not None else self.configured)
                if remaining <= 0.05:
                    # The stage deadline elapsed during startup.  A
                    # prerequisite child gets a small positive window to
                    # finish; the child under test gets an immediate clip.
                    return self.expired
                return min(self.configured, remaining)
            time.sleep(0.01)
        raise AssertionError(
            f"decision start marker {self.marker} was not created within "
            f"{self.wait:.1f}s; refusing to clip a child that never started")

    def __lt__(self, elapsed):
        return elapsed > self._clip()

    def __float__(self):
        return self._clip()

    def __repr__(self):
        return f"MarkerGatedBudget({self.marker})"


SLEEPING_CODEX = r'''#!/usr/bin/env python3
import os, pathlib, sys, time
if '--version' in sys.argv:
    print('0.167.0')
    sys.exit(0)
if '--output-last-message' in sys.argv:
    pathlib.Path(os.environ['FAKE_DECISION_MARKER']).write_text(str(os.getpid()))
    time.sleep(10)
sys.exit(0)
'''


class StageDeadlineTests(unittest.TestCase):
    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

    def configure_stage(self, seconds):
        cfg = orc.read_json(orc.CONFIG_PATH)
        cfg.setdefault("limits", {})["max_stage_seconds"] = seconds
        cfg["limits"]["max_check_seconds"] = 60
        # Distinct from the check limit so a test can gate only the decision
        # child's remaining-budget call.
        cfg["limits"]["max_architect_seconds"] = 61
        orc.atomic_json(orc.CONFIG_PATH, cfg)
        self.cfg = orc.config()
        # The setup already adopted a policy record for the original config.
        # Drop it with the raw digest so save() re-adopts the policy of the
        # config this test just wrote instead of retaining the stale one.
        self.state.pop("config_policy", None)
        self.state["config_sha256"] = orc.configuration_provenance().get("sha256")
        orc.save(self.rundir, self.state)

    def test_expired_budget_before_next_child_blocks_verification(self):
        # Deterministic seam: a genuinely expired whole-stage deadline.  No
        # substring of the safe runtime wording is required.
        self.configure_stage(1.0)
        plan = {"contract_version": 2, "status": "complete", "summary": "plan",
                "invariants": ["Keep behavior"],
                "batches": [{"title": "one", "goal": "g", "acceptance": ["a"],
                             "checks": [[sys.executable, "-c", "pass"]],
                             "risk": "ordinary"}],
                "blocker": ""}
        self.state.update(phase="verify", plan=plan,
                          plan_version=orc.content_hash(plan), batch_index=0,
                          single_batch_fast_path=False)
        orc.save(self.rundir, self.state)
        expired = orc.time.monotonic() - 1.0
        with patch.object(orc, "stage_deadline", lambda cfg: expired):
            result = orc.stage_run("test-run00")
        self.assertFalse(result["ok"])
        self.assertEqual(result["stage"], "verify")
        self.assertTrue(result["pause_reason"])
        state = orc.read_json(self.rundir / "state.json")
        self.assertIn(state["status"], {"uncertain", "blocked"})
        self.assertEqual(state["phase"], "verify")
        self.assertIsNone(state.get("verification"))
        self.assertIsNone(state.get("active_job"))
        self.assertIsNone(state.get("active_check"))
        self.assertFalse(state.get("completed_jobs"))
        self.assertFalse(state.get("accepted_batches"))
        # No Reviewer/worker is dispatched after an expired pre-child budget.
        with patch.object(orc, "stage_deadline", lambda cfg: expired):
            again = orc.stage_run("test-run00")
        after = orc.read_json(self.rundir / "state.json")
        self.assertFalse(again["ok"])
        self.assertEqual(after["phase"], "verify")
        self.assertNotEqual(after["phase"], "review")
        self.assertFalse(after.get("completed_jobs"))
        self.assertIsNone(after.get("verification"))

if __name__ == "__main__":
    unittest.main()
