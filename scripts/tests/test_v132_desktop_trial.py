"""Synthetic positive/negative traces for the v1.3.2 Desktop verifier."""
from __future__ import annotations

import copy
import importlib.util
import unittest
from pathlib import Path

CHECKOUT = Path(__file__).resolve().parents[2]
FIXTURE = CHECKOUT / "docs/release-evidence/coordinator-desktop-v1.3.2/check_trial.py"
SPEC = importlib.util.spec_from_file_location("desktop_check_trial_v132", FIXTURE)
CHECK = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECK)

RUNS = ["run-1"]
SUMMARY_A = {"scenario": "A", "source_revision": "rev-1"}
SUMMARY_B = {"scenario": "B", "source_revision": "rev-1", "attempt_id": "att-1"}
SUMMARY_C = {"scenario": "C", "source_revision": "rev-1"}


def stage_call(stage, **overrides):
    call = {
        "stage": stage,
        "announcement": {"actor": "Worker", "task": f"do {stage}",
                         "model": "m", "effort": "high"},
        "outcome": {"elapsed_seconds": 1.5, "result": f"{stage} complete",
                    "next_action": "orchestrator_stage"},
        "model_active": stage != "verify",
    }
    if stage == "verify":
        call["check_progress"] = {"completed": 7, "total": 7, "finished": True}
        call["announcement"] = {"actor": "Supervisor",
                                "task": "Run approved checks"}
    call.update(overrides)
    return call


def trace(scenario):
    return {
        "host": "codex-desktop 1.2", "host_version": "1.2",
        "source_revision": "rev-1", "run_id": "run-1",
        "scenario": scenario,
        "mcp_tool_path": "wsl.exe -d Ubuntu -- /tmp/root/launch-mcp.sh",
        "supervisor_state": "accepted",
        "turns": [{"index": 1, "ended_before_completion": False,
                   "final_answer": True, "notes": ""}],
        "ordered_waits": [], "blocking_foreground_owned_through_completion": None,
        "implementer_launches": 1, "replacement_launches": 0,
        "premature_final_answer": False, "user_messages": 0,
        "live_progress_visible": True,
        "calls": [stage_call(stage) for stage in
                  ("plan", "implement", "verify", "review", "accept")],
        "check_progress": [{"completed": 7, "total": 7}],
        "progress_replay": {"shown": False, "identified": False,
                            "bounded": True, "identity_stable": True},
        "recovery": {},
        "result": {"accepted": True, "next_action": "none",
                   "final_allowed": True},
    }


def stage_yield(pending, attempt="att-1", turn=1, invocation="foreground"):
    return {"turn": turn, "invocation": invocation, "attempt_id": attempt,
            "pending": pending,
            "next_action": "orchestrator_wait" if pending else "orchestrator_stage"}


class DesktopV132Tests(unittest.TestCase):
    def assert_pass(self, case, summary):
        failed = [item for item in CHECK._checks(case, summary, RUNS)
                  if not item["ok"]]
        self.assertEqual(failed, [], failed)

    def assert_fail(self, case, summary):
        self.assertTrue(any(not item["ok"]
                            for item in CHECK._checks(case, summary, RUNS)))

    def test_scenario_a_positive(self):
        case = trace("A")
        case["blocking_foreground_owned_through_completion"] = True
        self.assert_pass(case, SUMMARY_A)

    def test_scenario_b_positive(self):
        case = trace("B")
        case["ordered_waits"] = [stage_yield(True, invocation="reattach"),
                                 stage_yield(True, invocation="reattach"),
                                 stage_yield(False, invocation="reattach")]
        self.assert_pass(case, SUMMARY_B)

    def test_scenario_c_reviewer_reset_positive(self):
        case = trace("C")
        case["recovery"] = {"reviewer_reset": True, "reconciled": True,
                            "ordinary_mcp_resume": True,
                            "fabricated_approval": False,
                            "verification_preserved": True,
                            "reviewer_retries": 1}
        self.assert_pass(case, SUMMARY_C)

    def test_scenario_c_fabricated_approval_fails(self):
        case = trace("C")
        case["recovery"] = {"reviewer_reset": True, "reconciled": True,
                            "ordinary_mcp_resume": True,
                            "fabricated_approval": True,
                            "verification_preserved": True,
                            "reviewer_retries": 1}
        self.assert_fail(case, SUMMARY_C)

    def test_missing_announcement_fails(self):
        case = trace("A")
        case["blocking_foreground_owned_through_completion"] = True
        case["calls"][2]["announcement"] = {}
        self.assert_fail(case, SUMMARY_A)

    def test_missing_outcome_fails(self):
        case = trace("A")
        case["blocking_foreground_owned_through_completion"] = True
        del case["calls"][3]["outcome"]
        self.assert_fail(case, SUMMARY_A)

    def test_duplicate_stage_launch_fails(self):
        case = trace("A")
        case["blocking_foreground_owned_through_completion"] = True
        case["calls"].append(stage_call("implement"))
        self.assert_fail(case, SUMMARY_A)

    def test_false_acceptance_fails(self):
        case = trace("A")
        case["blocking_foreground_owned_through_completion"] = True
        case["supervisor_state"] = "changes_required"
        self.assert_fail(case, SUMMARY_A)

    def test_verification_without_check_progress_fails(self):
        case = trace("A")
        case["blocking_foreground_owned_through_completion"] = True
        case["calls"][2].pop("check_progress")
        self.assert_fail(case, SUMMARY_A)

    def test_unidentified_replay_fails(self):
        case = trace("A")
        case["blocking_foreground_owned_through_completion"] = True
        case["live_progress_visible"] = False
        case["progress_replay"] = {"shown": True, "identified": False,
                                   "bounded": True, "identity_stable": True}
        self.assert_fail(case, SUMMARY_A)

    def test_early_exit_recovery_is_separate_from_a_pass(self):
        case = trace("B")
        case["turns"][0]["ended_before_completion"] = True
        case["recovery"] = {"mode": "early_exit_reattach",
                            "early_exit": True, "reattached": True}
        case["ordered_waits"] = [stage_yield(True, invocation="reattach"),
                                 stage_yield(True, invocation="reattach"),
                                 stage_yield(False, invocation="reattach")]
        self.assert_pass(case, SUMMARY_B)


if __name__ == "__main__":
    unittest.main()
