"""Synthetic binding/negative cases for the v1.3.2 Desktop verifier."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

CHECKOUT = Path(__file__).resolve().parents[2]
FIXTURE = CHECKOUT / "docs/release-evidence/coordinator-desktop-v1.3.2/check_trial.py"
SPEC = importlib.util.spec_from_file_location("desktop_check_trial_v132", FIXTURE)
CHECK = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECK)

REV = "rev-1"
TREE = "tree-1"


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def stage_call(stage, expected="Expected output", duration=1.5,
               result=None):
    call = {
        "stage": stage,
        "announcement": {"actor": "Worker", "task": f"do {stage}",
                         "expected": expected, "model": "m", "effort": "high"},
        "outcome": {"elapsed_seconds": duration,
                    "result": result or f"{stage} complete",
                    "next_action": ("none" if stage == "accept"
                                    else "orchestrator_stage")},
        "model_active": stage != "verify",
    }
    if stage == "verify":
        call["check_progress"] = {"completed": 1, "total": 1, "finished": True}
        call["announcement"] = {"actor": "Supervisor",
                                "task": "Run approved checks",
                                "expected": "Supervisor verification result"}
    return call


class DesktopV132Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.run_id = "run-1"
        self.run = self.root / "state" / self.run_id
        self.run.mkdir(parents=True)
        (self.run / "journal.jsonl").write_text("{}\n")
        (self.run / "state.json").write_text(json.dumps({
            "id": self.run_id, "status": "complete",
            "final_verdict": {"verdict": "approved"}}))

    def summary(self, scenario):
        data = {
            "fixture_version": "1.3.2", "scenario": scenario,
            "root": str(self.root), "run_id": self.run_id,
            "source_revision": REV, "source_tree": TREE,
            "supervisor_state": "accepted", "transport": "wsl2-mcp",
            "desktop_calls_expected": {
                "A": ["plan", "implement", "verify", "review", "accept"],
                "B": ["verify", "review", "accept"],
                "C": ["review", "review", "accept"]}[scenario],
            "verification_sha256": "vsha",
            "reviewer_attempts": [
                {"job_id": "r1", "outcome": "provider_reset"},
                {"job_id": "r2", "outcome": "complete"}],
            "attempt_id": "att-1",
            "attachment": {"mode": "prestarted", "attempt_id": "att-1",
                           "notice": "fixture started this attempt before the turn"},
        }
        (self.root / "summary.json").write_text(json.dumps(data))
        return data

    def trace(self, scenario):
        summary = self.summary(scenario)
        trace = {
            "fixture": {"version": "1.3.2", "source_revision": REV,
                        "source_tree": TREE, "run_id": self.run_id,
                        "scenario": scenario},
            "source_revision": REV, "source_tree": TREE,
            "host": "codex-desktop 1.2", "host_version": "1.2.3",
            "transport": "wsl2-mcp",
            "mcp_tool_path": "wsl.exe -d Ubuntu -- /tmp/root/launch-mcp.sh",
            "supervisor_state": "accepted",
            "evidence": {
                "state_sha256": _sha(self.run / "state.json"),
                "journal_sha256": _sha(self.run / "journal.jsonl"),
                "summary_sha256": _sha(self.root / "summary.json")},
            "turns": [{"index": 1, "ended_before_completion": False,
                       "final_answer": True, "notes": ""}],
            "ordered_waits": [],
            "blocking_foreground_owned_through_completion": None,
            "owner_attempt_id": "att-1",
            "implementer_launches": 1, "replacement_launches": 0,
            "premature_final_answer": False, "user_messages": 0,
            "live_progress_visible": True,
            "desktop_calls": [stage_call(stage) for stage in
                              summary["desktop_calls_expected"]],
            "progress_replay": {"shown": False, "identified": False,
                                "bounded": True, "identity_stable": True},
            "recovery": {},
            "result": {"accepted": True, "next_action": "none",
                       "final_allowed": True},
        }
        if scenario == "A":
            trace["blocking_foreground_owned_through_completion"] = True
        if scenario == "B":
            trace["attachment"] = summary["attachment"]
            trace["ordered_waits"] = [
                {"turn": 1, "invocation": "reattach", "attempt_id": "att-1",
                 "pending": True, "stage": "implement"},
                {"turn": 1, "invocation": "reattach", "attempt_id": "att-1",
                 "pending": True, "stage": "implement"},
                {"turn": 1, "invocation": "reattach", "attempt_id": "att-1",
                 "pending": False, "stage": "implement"}]
        if scenario == "C":
            trace["recovery"] = {
                "reviewer_reset": True, "reconciled": True,
                "ordinary_mcp_resume": True, "fabricated_approval": False,
                "verification_preserved": True,
                "verification_sha256": "vsha",
                "reviewer_attempts": summary["reviewer_attempts"],
                "reviewer_retries": 1, "checks_repeated": False,
                "reconcile_calls": 1, "resume_calls": 1}
        return trace, summary

    def assert_pass(self, trace, summary):
        failed = [item for item in CHECK._desktop_checks(
            trace, summary, str(self.root)) if not item["ok"]]
        self.assertEqual(failed, [], failed)

    def assert_fail(self, trace, summary):
        self.assertTrue(any(not item["ok"] for item in CHECK._desktop_checks(
            trace, summary, str(self.root))))

    def test_a_b_c_positive_traces(self):
        for scenario in ("A", "B", "C"):
            with self.subTest(scenario=scenario):
                trace, summary = self.trace(scenario)
                self.assert_pass(trace, summary)

    def test_architect_probe_a_is_rejected(self):
        trace, summary = self.trace("A")
        trace["turns"][0]["ended_before_completion"] = True
        trace["recovery"] = {"mode": "early_exit_reattach", "early_exit": True,
                             "reattached": True}
        trace["source_revision"] = "different"
        trace["host"] = "anything"
        trace["host_version"] = ""
        trace["owner_attempt_id"] = None
        trace["desktop_calls"][2]["outcome"]["elapsed_seconds"] = "unknown"
        self.assert_fail(trace, summary)

    def test_architect_probe_b_cross_attempt_wait_is_rejected(self):
        trace, summary = self.trace("B")
        trace["ordered_waits"][1]["attempt_id"] = "att-other"
        self.assert_fail(trace, summary)

    def test_missing_fixture_identity_and_build_fails(self):
        trace, summary = self.trace("A")
        trace["fixture"] = {}
        trace["host_version"] = "unknown"
        self.assert_fail(trace, summary)

    def test_acceptance_against_nonaccepted_durable_state_fails(self):
        trace, summary = self.trace("A")
        (self.run / "state.json").write_text(json.dumps({
            "id": self.run_id, "status": "paused",
            "final_verdict": {"verdict": "changes_required"}}))
        trace["evidence"]["state_sha256"] = _sha(self.run / "state.json")
        self.assert_fail(trace, summary)

    def test_missing_expected_output_or_duration_fails(self):
        trace, summary = self.trace("A")
        trace["desktop_calls"][1]["announcement"]["expected"] = ""
        trace["desktop_calls"][3]["outcome"]["elapsed_seconds"] = None
        self.assert_fail(trace, summary)

    def test_missing_or_misordered_c_recovery_fails(self):
        trace, summary = self.trace("C")
        trace["recovery"]["reviewer_attempts"] = list(
            reversed(summary["reviewer_attempts"]))
        self.assert_fail(trace, summary)
        trace, summary = self.trace("C")
        trace["recovery"]["ordinary_mcp_resume"] = False
        trace["recovery"]["fabricated_approval"] = True
        self.assert_fail(trace, summary)

    def test_missing_trace_binding_hashes_fails(self):
        trace, summary = self.trace("A")
        trace["evidence"]["journal_sha256"] = "0" * 64
        self.assert_fail(trace, summary)


class FixtureExecutionTests(unittest.TestCase):
    """The full fixture is executable without credentials or a Desktop host."""

    def test_supervisor_only_a_b_c_fixtures_and_verifier(self):
        import subprocess
        import sys
        script = CHECKOUT / "docs/release-evidence/coordinator-desktop-v1.3.2/desktop_trial.py"
        check = CHECKOUT / "docs/release-evidence/coordinator-desktop-v1.3.2/check_trial.py"
        with tempfile.TemporaryDirectory() as folder:
            for scenario in ("A", "B", "C"):
                root = Path(folder) / f"fixture-{scenario}"
                run = subprocess.run(
                    [sys.executable, str(script), "--root", str(root),
                     "--scenario", scenario, "--verify-supervisor"],
                    capture_output=True, text=True, timeout=180,
                    env={**dict(__import__("os").environ),
                         "OPENAI_API_KEY": "", "ANTHROPIC_API_KEY": ""})
                self.assertEqual(run.returncode, 0, run.stderr[-2000:])
                summary = json.loads((root / "summary.json").read_text())
                self.assertEqual(summary["scenario"], scenario)
                self.assertEqual(summary["supervisor_state"], "accepted")
                verdict = subprocess.run(
                    [sys.executable, str(check), "--root", str(root)],
                    capture_output=True, text=True, timeout=120)
                self.assertEqual(verdict.returncode, 0, verdict.stdout[-2000:])
                payload = json.loads(verdict.stdout)
                self.assertEqual(payload["supervisor_verification"], "PASS")
                self.assertEqual(payload["desktop_acceptance"], "NOT_ASSESSED")


if __name__ == "__main__":
    unittest.main()
