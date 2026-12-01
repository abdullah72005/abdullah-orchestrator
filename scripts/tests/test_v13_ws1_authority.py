"""Focused regressions for v1.3 workstream 1: authority and retry budgets."""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_orchestrator as baseline

orc = baseline.orc


def _finding(**overrides):
    finding = {
        "severity": "high",
        "confidence": "confirmed",
        "location": "app.py:10",
        "claim": "Unauthenticated writes reach storage.",
        "evidence": "app.py:10 stores the body before the identity check.",
        "disposition": "Reject unauthenticated writes before storage.",
    }
    finding.update(overrides)
    return finding


def _reviewer(findings, verdict="changes_required"):
    return {
        "contract_version": 2,
        "status": "complete",
        "summary": "Focused review",
        "files": ["app.py"],
        "tests": [],
        "evidence": ["app.py:10"],
        "unknowns": [],
        "blocker": "",
        "verdict": verdict,
        "findings": findings,
    }


def _decision(**overrides):
    report = {
        "contract_version": 2,
        "verdict": "changes_required",
        "reason": "The authorization bypass is still reachable.",
        "correction": "Reject unauthenticated writes before storage.",
        "inspected": ["app.py:10"],
        "dismissed_findings": [],
    }
    report.update(overrides)
    return report


class ReportAuthorityTests(unittest.TestCase):
    def test_reviewer_changes_required_needs_one_actionable_finding(self):
        with self.assertRaisesRegex(ValueError, "actionable finding"):
            orc.validate_report("reviewer", _reviewer([]))
        report = _reviewer([_finding()])
        self.assertIs(orc.validate_report("reviewer", report), report)

    def test_reviewer_locationless_finding_is_explicit(self):
        report = _reviewer([_finding(location="general")])
        self.assertIs(orc.validate_report("reviewer", report), report)
        # A blank location is not an explicit locationless marker.
        with self.assertRaisesRegex(ValueError, "Invalid reviewer finding"):
            orc.validate_report("reviewer", _reviewer([_finding(location="  ")]))

    def test_reviewer_finding_bounds_are_enforced(self):
        with self.assertRaisesRegex(ValueError, "character bound"):
            orc.validate_report(
                "reviewer",
                _reviewer([_finding(claim="x" * (orc.MAX_FINDING_FIELD_CHARS + 1))]))
        too_many = [_finding() for _ in range(orc.MAX_REPORT_FINDINGS + 1)]
        with self.assertRaisesRegex(ValueError, "finding bound"):
            orc.validate_report("reviewer", _reviewer(too_many))

    def test_architect_changes_required_needs_reason_and_correction(self):
        with self.assertRaisesRegex(ValueError, "substantive reason"):
            orc.validate_report("decision", _decision(reason="  "))
        with self.assertRaisesRegex(ValueError, "substantive reason"):
            orc.validate_report("decision", _decision(correction=""))
        report = _decision()
        self.assertIs(orc.validate_report("decision", report), report)

    def test_architect_report_schema_requires_correction(self):
        self.assertIn("correction", orc.REPORT_KEYS["decision"])
        with self.assertRaisesRegex(ValueError, "missing"):
            orc.validate_report("decision", {
                "verdict": "approved", "reason": "ok",
                "inspected": ["app.py"]})


class RepairBoundaryTests(unittest.TestCase):
    def setUp(self):
        baseline.ControlTests.setUp(self)

    def test_empty_correction_does_not_start_an_implement_cycle(self):
        state = dict(self.state)
        state.update(phase="verify", corrections=0, correction="")
        with self.assertRaisesRegex(ValueError, "non-empty corrective text"):
            orc.handle_repair(self.rundir, state, self.cfg, "   ")
        self.assertEqual(state["phase"], "verify")
        self.assertEqual(state["corrections"], 0)


class ConsultationAuthorityTests(unittest.TestCase):
    def setUp(self):
        baseline.ControlTests.setUp(self)

    def _awaiting_plan(self):
        plan = {
            "contract_version": 2, "status": "complete", "summary": "plan",
            "invariants": ["Keep behavior"], "blocker": "",
            "batches": [{"title": "one", "goal": "change", "acceptance": ["done"],
                         "checks": [["true"]], "risk": "ordinary"}]}
        self.state.update({
            "phase": "implement", "status": "awaiting_plan_approval",
            "plan_approval": True, "plan": plan,
            "plan_version": orc.content_hash(plan), "plan_revision": 2,
            "amendment_epoch": 0,
            "plan_authority": {"plan_version": orc.content_hash(plan),
                               "plan_revision": 2, "amendment_epoch": 0,
                               "approved": False, "source": "architect_plan"}})
        self.state["consultation_request"] = orc._new_consultation_request(
            self.state)
        orc.save(self.rundir, self.state)
        return plan

    def test_mcp_consult_cannot_advance_and_returns_typed_refusal(self):
        self._awaiting_plan()
        tool = next(item for item in orc.MCP_TOOLS
                    if item["name"] == "orchestrator_consult")
        self.assertNotIn("decision", tool["inputSchema"]["properties"])
        with patch.object(orc, "require_human_operator",
                          side_effect=RuntimeError("no interactive TTY")):
            result = orc._mcp_tool_call(
                "orchestrator_consult",
                {"run_id": "test-run00", "response": "approve"})
        self.assertFalse(result["ok"])
        self.assertEqual(result["refusal"]["code"],
                         "human_confirmation_required")
        self.assertEqual(result["next_action"],
                         "operator: approve-plan test-run00 --confirm "
                         "approve-plan:test-run00")
        folder, state = orc.load("test-run00")
        self.assertEqual(state["status"], "awaiting_plan_approval")
        self.assertFalse(state["plan_authority"]["approved"])
        self.assertEqual(len(state["consultation_discussion"]), 1)
        self.assertNotIn("answered_at", state["consultation_discussion"][0])

    def test_protected_approval_advances_exactly_once(self):
        self._awaiting_plan()
        authorization = {"actor": "operator",
                         "method": "interactive-tty-confirmation",
                         "confirmation_sha256": "abc"}
        with patch.object(orc, "require_human_operator",
                          return_value=authorization), \
                patch.object(orc, "permission_preflight",
                             return_value={"ok": True, "missing": []}):
            first = orc.approve_plan_run("test-run00", "approve-plan:test-run00")
        self.assertTrue(first["ok"])
        folder, state = orc.load("test-run00")
        self.assertEqual(state["status"], "running")
        approval = state["plan_authority"]["approval"]
        self.assertEqual(approval["approval_kind"], "plan")
        self.assertTrue(approval["confirmed"])
        self.assertEqual(approval["proposal_sha256"],
                         orc.content_hash(state["plan"]))
        self.assertEqual(approval["run_id"], "test-run00")
        self.assertEqual(approval["checkout"]["canonical_path"],
                         str(Path(state["project"]).resolve()))
        with self.assertRaisesRegex(RuntimeError, "not awaiting"):
            with patch.object(orc, "require_human_operator",
                              return_value=authorization):
                orc.approve_plan_run("test-run00", "approve-plan:test-run00")

    def test_stale_request_is_refused_after_revision_change(self):
        self._awaiting_plan()
        folder, state = orc.load("test-run00")
        state["plan_revision"] = 3
        orc.save(folder, state)
        with patch.object(orc, "require_human_operator",
                          return_value={"actor": "operator"}):
            result = orc.answer_consultation(
                "test-run00", "approve", confirmation="approve-plan:test-run00")
        self.assertFalse(result["ok"])
        self.assertEqual(result["refusal"]["code"], "consultation_stale")
        folder, state = orc.load("test-run00")
        self.assertEqual(state["status"], "awaiting_plan_approval")
        self.assertFalse(state["plan_authority"]["approved"])

    def test_approval_is_invalidated_by_a_new_revision(self):
        self._awaiting_plan()
        with patch.object(orc, "require_human_operator",
                          return_value={"actor": "operator"}), \
                patch.object(orc, "permission_preflight",
                             return_value={"ok": True, "missing": []}):
            orc.approve_plan_run("test-run00", "approve-plan:test-run00")
        folder, state = orc.load("test-run00")
        state["plan_revision"] = int(state.get("plan_revision", 0)) + 1
        orc.save(folder, state)
        with self.assertRaises(orc.VerificationEvidenceRejected) as caught:
            orc._review_plan_guard(state)
        self.assertEqual(caught.exception.code, "plan_changed")


class HandoffGateTests(unittest.TestCase):
    def setUp(self):
        baseline.ControlTests.setUp(self)
        # A separate checkout avoids racing the base fixture's own run.
        (self.root / "handoff").mkdir()
        self.handoff_project = baseline.setup_repo(self.root / "handoff")

    def _handoff(self):
        return {
            "goal": "Add a feature",
            "provenance": "Approved by user",
            "architectural_decisions": "Keep API stable",
            "execution_restrictions": "No deploy",
            "source": orc.source_snapshot(self.handoff_project),
            "plan": {"status": "complete", "summary": "approved",
                     "invariants": ["Keep API stable"], "blocker": "",
                     "batches": [{"title": "one", "goal": "change",
                                  "acceptance": ["works"],
                                  "checks": [["true"]], "risk": "ordinary"}]}}

    def test_handoff_remains_gated_until_confirmation(self):
        handoff = self.root / "handoff.json"
        handoff.write_text(json.dumps(self._handoff()), encoding="utf-8")
        run_id, folder, state = orc.create_run(
            project=str(self.handoff_project), goal="Add a feature", host="codex",
            approved_handoff=str(handoff), authorize_handoff=True,
            skip_doctor=True, interactive=False)
        self.assertEqual(state["status"], "awaiting_plan_approval")
        self.assertEqual(state["phase"], "plan")
        self.assertEqual(state["handoff_authorization"]["version"], 2)
        self.assertFalse(state["handoff_authorization"]["confirmed"])
        self.assertFalse(state["handoff_authorization"]["explicit_user_authorization"])
        self.assertFalse(state["plan_authority"]["approved"])
        with patch.object(orc, "advance") as advance:
            gate = orc.stage_run(run_id)
        advance.assert_not_called()
        self.assertFalse(gate["ok"])
        with patch.object(orc, "require_human_operator",
                          return_value={"actor": "operator"}), \
                patch.object(orc, "permission_preflight",
                             return_value={"ok": True, "missing": []}):
            orc.approve_plan_run(run_id, f"approve-plan:{run_id}")
        folder, approved = orc.load(run_id)
        self.assertEqual(approved["status"], "running")
        self.assertEqual(approved["phase"], "implement")
        self.assertTrue(approved["handoff_authorization"]["confirmed"])
        self.assertTrue(approved["handoff_authorization"]["explicit_user_authorization"])
        self.assertTrue(approved["plan_authority"]["approved"])
        with patch.object(orc, "advance") as advance:
            result = orc.stage_run(run_id)
        advance.assert_called_once()
        self.assertTrue(result["ok"])


class DecisionProjectionTests(unittest.TestCase):
    def setUp(self):
        baseline.ControlTests.setUp(self)

    def _projections(self):
        status = orc.status_run("test-run00")
        folder, state = orc.load("test-run00")
        preview = orc.next_stage_preview(state)
        recovery = orc.recovery_classification(state)
        return status, preview, recovery

    def _assert_agrees(self, reason_code, action=None):
        status, preview, recovery = self._projections()
        for name, payload in (("status", status.get("decision")),
                              ("preview", preview.get("decision")),
                              ("recovery", recovery.get("decision"))):
            self.assertIsNotNone(payload, name)
            self.assertEqual(payload["reason_code"], reason_code, name)
            if action is not None:
                self.assertEqual(payload["action"], action, name)
                self.assertEqual(payload["action"], payload["action"].strip(), name)
        self.assertEqual(status["next_action"], preview["action"])
        self.assertEqual(recovery["action"], preview["action"])

    def test_terminal_fixture(self):
        self.state.update(status="complete", phase="accept")
        orc.save(self.rundir, self.state)
        self._assert_agrees("terminal", "none")

    def test_lease_fixture(self):
        self.state.update(status="checkout_conflict", phase="implement",
                          pause_reason="Checkout ownership conflict")
        orc.save(self.rundir, self.state)
        self._assert_agrees("checkout_conflict", "orchestrator_runs")

    def test_authority_fixture(self):
        plan = {"status": "complete", "summary": "p", "invariants": ["x"],
                "blocker": "", "batches": [
                    {"title": "one", "goal": "g", "acceptance": ["x"],
                     "checks": [["true"]], "risk": "ordinary"}]}
        self.state.update(status="awaiting_plan_approval", phase="implement",
                          plan=plan, plan_version=orc.content_hash(plan),
                          plan_revision=1, plan_approval=True,
                          plan_authority={"approved": False})
        self.state["consultation_request"] = orc._new_consultation_request(
            self.state)
        orc.save(self.rundir, self.state)
        status, preview, recovery = self._projections()
        decision = status["decision"]
        self.assertEqual(decision["reason_code"], "approval_required")
        self.assertEqual(decision["capability"], "interactive_operator_terminal")
        self.assertIn("interactive_operator_terminal", decision["prerequisites"])
        self.assertEqual(preview["decision"]["reason_code"], "approval_required")
        self.assertEqual(recovery["decision"]["reason_code"], "approval_required")

    def test_rate_limit_fixture(self):
        self.state.update(status="rate_limited", phase="implement",
                          pause_reason="Model quota exhausted")
        orc.save(self.rundir, self.state)
        self._assert_agrees("rate_limited", "orchestrator_resume")

    def test_config_authorization_fixture(self):
        self.state.update(status="needs_fallback_approval", phase="implement",
                          pause_reason="Configured fallback approval is required")
        orc.save(self.rundir, self.state)
        self._assert_agrees("approval_required")

    def test_under_lock_blocker_refuses_dispatch(self):
        # The first decision is the pre-lock preview; the second is the
        # authoritative admission decision under exclusive(folder).
        real = orc.decision_view
        calls = {"count": 0}

        def blocker_after_preview(state, **kwargs):
            decision = real(state, **kwargs)
            calls["count"] += 1
            if calls["count"] >= 2:
                return {**decision,
                        "action": "operator: approve-plan test-run00",
                        "reason_code": "approval_required"}
            return decision

        with patch.object(orc, "decision_view",
                          side_effect=blocker_after_preview), \
                patch.object(orc, "advance") as advance:
            result = orc.stage_run("test-run00")
        advance.assert_not_called()
        self.assertFalse(result["ok"])
        self.assertGreaterEqual(calls["count"], 2)


class RetryLedgerTests(unittest.TestCase):
    def setUp(self):
        baseline.ControlTests.setUp(self)
        self.state["phase"] = "implement"
        orc.save(self.rundir, self.state)

    def _reserve(self, job_id):
        return orc.reserve_stage_attempt(
            self.state, phase="implement", batch_index=0, job_id=job_id)

    def test_one_transient_redispatch_then_exhausted(self):
        first = self._reserve("job-1")
        self.assertTrue(first["allowed"])
        self.assertFalse(first["automatic"])
        orc.record_stage_attempt_outcome(
            self.state, first["attempt"], outcome="failed",
            failure_class="transient", reason_code="transient_error",
            stopped=True, source_intact=True)
        second = self._reserve("job-2")
        self.assertTrue(second["allowed"])
        self.assertTrue(second["automatic"])
        self.assertEqual(second["boundary_key"], first["boundary_key"])
        orc.record_stage_attempt_outcome(
            self.state, second["attempt"], outcome="failed",
            failure_class="transient", reason_code="transient_error",
            stopped=True, source_intact=True)
        third = self._reserve("job-3")
        self.assertFalse(third["allowed"])
        self.assertEqual(third["reason_code"], "retry_exhausted")
        # A new job id, resume-like status flip or changed wording cannot reset.
        self.state["status"] = "running"
        self.assertFalse(self._reserve("job-4")["allowed"])
        self.assertEqual(orc.retry_boundary_exhausted(self.state)["reason_code"],
                         "retry_exhausted")

    def test_deterministic_failure_gets_zero_redispatch(self):
        first = self._reserve("job-1")
        orc.record_stage_attempt_outcome(
            self.state, first["attempt"], outcome="failed",
            failure_class="deterministic", reason_code="deterministic_error",
            stopped=True, source_intact=True)
        second = self._reserve("job-2")
        self.assertFalse(second["allowed"])
        self.assertEqual(second["reason_code"], "retry_exhausted")

    def test_reserved_but_not_launched_attempt_is_recovered(self):
        first = self._reserve("job-1")
        second = self._reserve("job-2")
        self.assertTrue(second["allowed"])
        self.assertTrue(second["recovered"])
        self.assertEqual(second["attempt"]["attempt_id"],
                         first["attempt"]["attempt_id"])
        _, boundary = orc._retry_boundary(
            self.state, phase="implement", batch_index=0)
        self.assertEqual(len(boundary["attempts"]), 1)

    def test_material_revision_change_opens_a_fresh_boundary(self):
        first = self._reserve("job-1")
        orc.record_stage_attempt_outcome(
            self.state, first["attempt"], outcome="failed",
            failure_class="deterministic", reason_code="deterministic_error",
            stopped=True, source_intact=True)
        self.assertFalse(self._reserve("job-2")["allowed"])
        self.state["plan_revision"] = int(self.state.get("plan_revision", 0)) + 1
        fresh = self._reserve("job-3")
        self.assertTrue(fresh["allowed"])
        self.assertNotEqual(fresh["boundary_key"], first["boundary_key"])

    def test_explicit_operator_reset_starts_a_fresh_boundary(self):
        first = self._reserve("job-1")
        orc.record_stage_attempt_outcome(
            self.state, first["attempt"], outcome="failed",
            failure_class="deterministic", reason_code="deterministic_error",
            stopped=True, source_intact=True)
        self.assertFalse(self._reserve("job-2")["allowed"])
        orc.reset_retry_boundary(
            self.state, phase="implement", batch_index=0,
            reason="Operator reviewed the deterministic failure", actor="operator")
        self.assertTrue(self._reserve("job-3")["allowed"])


if __name__ == "__main__":
    unittest.main()
