"""Synthetic Desktop trace cases for the v1.3.1 verifier.

No Desktop host is involved: these are the exact positive and negative traces
the release gate must accept or reject.
"""
from __future__ import annotations

import copy
import importlib.util
import unittest
from pathlib import Path

CHECKOUT = Path(__file__).resolve().parents[2]
FIXTURE = CHECKOUT / "docs/release-evidence/coordinator-desktop-v1.3.1/check_trial.py"
SPEC = importlib.util.spec_from_file_location("desktop_check_trial", FIXTURE)
CHECK = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECK)

RUNS = ["run-1"]
SUMMARY_A = {"scenario": "A", "source_revision": "rev-1"}
SUMMARY_B = {"scenario": "B", "source_revision": "rev-1", "attempt_id": "att-1"}


def trace(scenario):
    return {
        "host": "codex-desktop 1.2",
        "host_version": "1.2",
        "source_revision": "rev-1",
        "run_id": "run-1",
        "scenario": scenario,
        "mcp_tool_path": "wsl.exe -d Ubuntu -- /tmp/root/launch-mcp.sh",
        "turns": [
            {"index": 1, "ended_before_completion": False,
             "final_answer": True, "notes": ""},
        ],
        "ordered_waits": [],
        "blocking_foreground_owned_through_completion": None,
        "implementer_launches": 1,
        "replacement_launches": 0,
        "premature_final_answer": False,
        "user_messages": 0,
        "result": {"accepted": True, "next_action": "none",
                   "final_allowed": True},
    }


def stage_yield(pending, attempt="att-1", turn=1,
                invocation="foreground", next_action=None):
    return {"turn": turn, "invocation": invocation, "attempt_id": attempt,
            "pending": pending,
            "next_action": next_action or (
                "orchestrator_wait" if pending else "orchestrator_stage")}


def wait_yield(pending, attempt="att-1", turn=1):
    return stage_yield(pending, attempt=attempt, turn=turn,
                       invocation="reattach")


class DesktopTraceTests(unittest.TestCase):
    def assert_pass(self, case, summary):
        checks = CHECK._desktop_checks(case, summary, RUNS)
        failed = [item for item in checks if not item["ok"]]
        self.assertEqual(failed, [], failed)

    def assert_fail(self, case, summary):
        checks = CHECK._desktop_checks(case, summary, RUNS)
        self.assertTrue(any(not item["ok"] for item in checks), checks)

    # Scenario A
    def test_a_blocking_foreground_path_passes(self):
        case = trace("A")
        case["blocking_foreground_owned_through_completion"] = True
        self.assert_pass(case, SUMMARY_A)

    def test_a_two_pending_yields_then_result_pass(self):
        case = trace("A")
        case["ordered_waits"] = [
            stage_yield(True), stage_yield(True), stage_yield(False)]
        self.assert_pass(case, SUMMARY_A)

    def test_a_single_yield_without_blocking_proof_fails(self):
        case = trace("A")
        case["ordered_waits"] = [stage_yield(True)]
        self.assert_fail(case, SUMMARY_A)

    def test_a_missing_blocking_proof_fails(self):
        case = trace("A")
        case["blocking_foreground_owned_through_completion"] = False
        self.assert_fail(case, SUMMARY_A)

    def test_a_yields_split_across_turns_fail(self):
        case = trace("A")
        case["ordered_waits"] = [
            stage_yield(True, turn=1), stage_yield(True, turn=2),
            stage_yield(False, turn=2)]
        self.assert_fail(case, SUMMARY_A)

    def test_a_early_turn_exit_fails(self):
        case = trace("A")
        case["turns"][0]["ended_before_completion"] = True
        self.assert_fail(case, SUMMARY_A)

    def test_a_user_continuation_fails(self):
        case = trace("A")
        case["user_messages"] = 2
        self.assert_fail(case, SUMMARY_A)

    def test_a_attempt_change_fails(self):
        case = trace("A")
        case["ordered_waits"] = [
            stage_yield(True, attempt="att-1"),
            stage_yield(True, attempt="att-2"),
            stage_yield(False, attempt="att-2")]
        self.assert_fail(case, SUMMARY_A)

    def test_a_premature_final_answer_fails(self):
        case = trace("A")
        case["premature_final_answer"] = True
        self.assert_fail(case, SUMMARY_A)

    def test_a_unaccepted_result_fails(self):
        case = trace("A")
        case["result"] = {"accepted": False, "next_action":
                          "orchestrator_stage", "final_allowed": False}
        self.assert_fail(case, SUMMARY_A)

    # Scenario B
    def test_b_same_turn_pending_then_terminal_passes(self):
        case = trace("B")
        case["ordered_waits"] = [
            wait_yield(True), wait_yield(True), wait_yield(False)]
        self.assert_pass(case, SUMMARY_B)

    def test_b_single_pending_fails(self):
        case = trace("B")
        case["ordered_waits"] = [wait_yield(True), wait_yield(False)]
        self.assert_fail(case, SUMMARY_B)

    def test_b_cross_turn_pending_fails(self):
        case = trace("B")
        case["ordered_waits"] = [
            wait_yield(True, turn=1), wait_yield(True, turn=2),
            wait_yield(False, turn=2)]
        self.assert_fail(case, SUMMARY_B)

    def test_b_wrong_attempt_fails(self):
        case = trace("B")
        case["ordered_waits"] = [
            wait_yield(True, attempt="att-2"),
            wait_yield(True, attempt="att-2"),
            wait_yield(False, attempt="att-2")]
        self.assert_fail(case, SUMMARY_B)

    def test_b_missing_terminal_result_fails(self):
        case = trace("B")
        case["ordered_waits"] = [wait_yield(True), wait_yield(True)]
        self.assert_fail(case, SUMMARY_B)

    def test_b_early_turn_exit_fails(self):
        case = trace("B")
        case["ordered_waits"] = [
            wait_yield(True), wait_yield(True), wait_yield(False)]
        case["turns"][0]["ended_before_completion"] = True
        self.assert_fail(case, SUMMARY_B)

    def test_b_user_continuation_fails(self):
        case = trace("B")
        case["ordered_waits"] = [
            wait_yield(True), wait_yield(True), wait_yield(False)]
        case["user_messages"] = 1
        self.assert_fail(case, SUMMARY_B)

    # Host/source binding
    def test_cli_host_fails(self):
        case = trace("A")
        case["host"] = "codex-cli 0.169.1"
        case["blocking_foreground_owned_through_completion"] = True
        self.assert_fail(case, SUMMARY_A)

    def test_source_mismatch_fails(self):
        case = trace("A")
        case["source_revision"] = "other"
        case["blocking_foreground_owned_through_completion"] = True
        self.assert_fail(case, SUMMARY_A)

    def test_trace_is_not_modified(self):
        case = trace("A")
        before = copy.deepcopy(case)
        CHECK._desktop_checks(case, SUMMARY_A, RUNS)
        self.assertEqual(case, before)


if __name__ == "__main__":
    unittest.main()
