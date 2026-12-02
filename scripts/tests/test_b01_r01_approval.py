"""Batch-01 correction: terminal approval must confirm the displayed proposal."""
import contextlib
import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_orchestrator as baseline

orc = baseline.orc


class _TTY:
    def isatty(self):
        return True


def _plan(summary="one"):
    return {
        "contract_version": 2, "status": "complete", "summary": summary,
        "invariants": ["Keep behavior"], "blocker": "",
        "batches": [{"title": "one", "goal": "change", "acceptance": ["done"],
                     "checks": [["true"]], "risk": "ordinary"}]}


class ApprovalBindingTests(unittest.TestCase):
    def setUp(self):
        baseline.ControlTests.setUp(self)

    def _gate(self, *, summary="one", revision=2, amendment_epoch=0,
              plan_approval=True, approved=False):
        plan = _plan(summary)
        self.state.update({
            "phase": "implement", "status": "awaiting_plan_approval",
            "plan_approval": plan_approval, "plan": plan,
            "plan_version": orc.content_hash(plan), "plan_revision": revision,
            "amendment_epoch": amendment_epoch,
            "plan_authority": {"plan_version": orc.content_hash(plan),
                               "plan_revision": revision,
                               "amendment_epoch": amendment_epoch,
                               "approved": approved, "source": "architect_plan"}})
        self.state["consultation_request"] = orc._new_consultation_request(
            self.state)
        orc.save(self.rundir, self.state)
        folder, state = orc.load("test-run00")
        orc.ensure_checkout_lease(state, adopt_legacy=True)
        orc.save(folder, state)
        return orc.plan_approval_challenge(state)

    def _approve(self, confirmation):
        with patch.object(orc.sys, "stdin", _TTY()), \
                patch.object(orc, "permission_preflight",
                             return_value={"ok": True, "missing": []}):
            return orc.approve_plan_run("test-run00", confirmation)

    def test_current_exact_confirmation_is_accepted_once(self):
        challenge = self._gate()
        result = self._approve(challenge)
        self.assertTrue(result["ok"])
        folder, state = orc.load("test-run00")
        self.assertEqual(state["status"], "running")
        approval = state["plan_authority"]["approval"]
        self.assertEqual(approval["version"], orc.PLAN_APPROVAL_BINDING_VERSION)
        self.assertTrue(approval["confirmed"])
        self.assertEqual(approval["challenge"], challenge)
        self.assertEqual(approval["binding"],
                         orc._plan_approval_binding(state))

        # Replay of the same confirmation cannot advance the run again.
        with self.assertRaisesRegex(RuntimeError, "not awaiting"):
            self._approve(challenge)
        folder, replayed = orc.load("test-run00")
        self.assertEqual(replayed["status"], "running")
        self.assertEqual(replayed["plan_authority"], state["plan_authority"])

    def test_stale_confirmation_after_a_different_proposal_is_refused(self):
        stale = self._gate(summary="one")
        folder, state = orc.load("test-run00")
        replacement = _plan("two")
        state.update({"plan": replacement,
                      "plan_version": orc.content_hash(replacement),
                      "plan_revision": 3})
        orc.save(folder, state)

        with self.assertRaisesRegex(RuntimeError, "Confirmation mismatch"):
            self._approve(stale)
        folder, state = orc.load("test-run00")
        self.assertEqual(state["status"], "awaiting_plan_approval")
        self.assertFalse(state["plan_authority"]["approved"])

        current = orc.plan_approval_challenge(state)
        self.assertNotEqual(current, stale)
        self._approve(current)
        folder, state = orc.load("test-run00")
        self.assertEqual(state["status"], "running")
        self.assertEqual(state["plan_authority"]["approval"]["binding"]
                         ["proposal_sha256"], orc.content_hash(replacement))

    def test_cli_approve_plan_accepts_only_the_bound_challenge(self):
        challenge = self._gate()
        output = io.StringIO()
        with patch.object(orc.sys, "stdin", _TTY()), \
                patch.object(orc, "permission_preflight",
                             return_value={"ok": True, "missing": []}), \
                contextlib.redirect_stdout(output):
            code = orc.main(["approve-plan", "test-run00",
                             "--confirm", challenge])
        self.assertEqual(code, 0)
        payload = json.loads(output.getvalue())
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["approval"]["challenge"], challenge)

    def test_revision_and_lease_mismatch_are_refused(self):
        challenge = self._gate()
        folder, state = orc.load("test-run00")
        state["plan_revision"] = 4
        orc.save(folder, state)
        with self.assertRaisesRegex(RuntimeError, "Confirmation mismatch"):
            self._approve(challenge)

        # A changed lease identity is also a different confirmation target.
        challenge = self._gate()
        folder, state = orc.load("test-run00")
        identity = orc.checkout_identity(Path(state["project"]))
        state["project_lease"] = {
            "run_id": state["id"], "project": state["project"],
            "lease_id": "another-lease", "checkout_key": identity["key"],
            "inode": identity["inode"]}
        orc.save(folder, state)
        with self.assertRaisesRegex(RuntimeError, "Confirmation mismatch"):
            self._approve(challenge)
        folder, state = orc.load("test-run00")
        self.assertEqual(state["status"], "awaiting_plan_approval")
        self.assertFalse(state["plan_authority"]["approved"])

    def test_legacy_or_empty_approval_never_admits_a_worker(self):
        self._gate(approved=True)
        folder, state = orc.load("test-run00")
        # Simulate an upgraded saved record: the historical flag says approved,
        # but there is no bound confirmation data.  A running status must still
        # stop at downstream admission.
        state["status"] = "running"
        state["plan_authority"] = {"approved": True,
                                   "plan_revision": state["plan_revision"],
                                   "amendment_epoch": state["amendment_epoch"]}
        orc.save(folder, state)
        with patch.object(orc, "advance") as advance:
            result = orc.stage_run("test-run00")
        advance.assert_not_called()
        self.assertFalse(result["ok"])
        folder, state = orc.load("test-run00")
        self.assertEqual(state["status"], "awaiting_plan_approval")

        # The old bare run-id token is not a confirmation.
        with patch.object(orc.sys, "stdin", _TTY()):
            with self.assertRaisesRegex(RuntimeError, "bare run-id"):
                orc.require_human_operator(
                    "approve-plan", "test-run00", "approve-plan:test-run00")
        with self.assertRaisesRegex(RuntimeError, "Confirmation mismatch"):
            self._approve("approve-plan:test-run00")
        folder, state = orc.load("test-run00")
        self.assertFalse(state["plan_authority"]["approved"])

        # An old version-2 approval with no bound challenge is also not consent.
        state["status"] = "running"
        state["plan_authority"] = {
            "approved": True,
            "plan_revision": state["plan_revision"],
            "amendment_epoch": state["amendment_epoch"],
            "approval": {"version": 2, "approval_kind": "plan",
                         "confirmed": True,
                         "plan_revision": state["plan_revision"],
                         "amendment_epoch": state["amendment_epoch"]}}
        orc.save(folder, state)
        with patch.object(orc, "advance") as advance:
            result = orc.stage_run("test-run00")
        advance.assert_not_called()
        self.assertFalse(result["ok"])
        folder, state = orc.load("test-run00")
        self.assertEqual(state["status"], "awaiting_plan_approval")
        self.assertFalse(state["plan_authority"]["approved"])

    def test_ordinary_run_without_a_gate_dispatches(self):
        self.state.update({"phase": "plan", "status": "running",
                           "plan_approval": False})
        orc.save(self.rundir, self.state)
        with patch.object(orc, "advance") as advance:
            result = orc.stage_run("test-run00")
        advance.assert_called_once()
        self.assertTrue(result["ok"])

    def test_interrupt_and_resume_preserve_the_open_gate(self):
        challenge = self._gate()
        with patch.object(orc, "_state_containment_survivors", return_value=[]):
            result = orc.interrupt_run("test-run00", "pause for review")
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "awaiting_plan_approval")
        with self.assertRaisesRegex(RuntimeError, "consultation"):
            orc.resume_run("test-run00")
        folder, state = orc.load("test-run00")
        self.assertEqual(state["status"], "awaiting_plan_approval")
        self.assertFalse(state["plan_authority"]["approved"])
        self.assertEqual(orc.plan_approval_challenge(state), challenge)

    def test_material_amendment_reopens_consultation_for_the_new_proposal(self):
        stale = self._gate()
        orc.amend_run("test-run00", "Use SQLite instead.", architect_review=True)
        folder, state = orc.load("test-run00")
        self.assertGreaterEqual(state["amendment_epoch"], 1)
        self.assertIsNone(state["plan"])
        new_plan = _plan("amended")
        with patch.object(orc, "strong_call", return_value=new_plan), \
                patch.object(orc, "permission_preflight",
                             return_value={"ok": True, "missing": []}):
            orc.advance(self.rundir, state, self.cfg, deadline=None)
        folder, state = orc.load("test-run00")
        self.assertEqual(state["status"], "awaiting_plan_approval")
        current = orc.plan_approval_challenge(state)
        self.assertNotEqual(current, stale)
        with self.assertRaisesRegex(RuntimeError, "Confirmation mismatch"):
            self._approve(stale)
        self._approve(current)
        folder, state = orc.load("test-run00")
        self.assertEqual(state["status"], "running")
        self.assertEqual(state["plan_authority"]["approval"]["binding"]
                         ["proposal_sha256"], orc.content_hash(new_plan))


class ImportedHandoffBindingTests(unittest.TestCase):
    def setUp(self):
        baseline.ControlTests.setUp(self)
        (self.root / "handoff").mkdir()
        self.handoff_project = baseline.setup_repo(self.root / "handoff")

    def _handoff(self, summary="approved"):
        return {
            "goal": "Add a feature",
            "provenance": "Approved by user",
            "architectural_decisions": "Keep API stable",
            "execution_restrictions": "No deploy",
            "source": orc.source_snapshot(self.handoff_project),
            "plan": {"status": "complete", "summary": summary,
                     "invariants": ["Keep API stable"], "blocker": "",
                     "batches": [{"title": "one", "goal": "change",
                                  "acceptance": ["works"],
                                  "checks": [["true"]], "risk": "ordinary"}]}}

    def _create(self):
        handoff = self.root / "handoff.json"
        handoff.write_text(json.dumps(self._handoff()), encoding="utf-8")
        run_id, folder, state = orc.create_run(
            project=str(self.handoff_project), goal="Add a feature", host="codex",
            approved_handoff=str(handoff), authorize_handoff=True,
            skip_doctor=True, interactive=False)
        return run_id, state

    def test_imported_handoff_needs_the_bound_confirmation(self):
        run_id, state = self._create()
        self.assertEqual(state["status"], "awaiting_plan_approval")
        challenge = orc.plan_approval_challenge(state)
        self.assertIn(challenge, state["pause_reason"])
        with patch.object(orc, "advance") as advance:
            result = orc.stage_run(run_id)
        advance.assert_not_called()
        self.assertFalse(result["ok"])
        status = orc.status_run(run_id)
        self.assertTrue(status["consultation"]["required"])
        self.assertEqual(status["next_action"], "orchestrator_consult")
        with patch.object(orc, "require_human_operator",
                          side_effect=RuntimeError("no TTY")):
            refused = orc.answer_consultation(run_id, "approve")
        self.assertFalse(refused["ok"])
        self.assertEqual(refused["refusal"]["code"],
                         "human_confirmation_required")
        folder, state = orc.load(run_id)
        self.assertEqual(state["status"], "awaiting_plan_approval")
        self.assertFalse(state["handoff_authorization"]["confirmed"])

        # A stale confirmation for another revision is refused.
        folder, state = orc.load(run_id)
        state["plan_revision"] = int(state["plan_revision"]) + 1
        orc.save(folder, state)
        with patch.object(orc.sys, "stdin", _TTY()):
            with self.assertRaisesRegex(RuntimeError, "Confirmation mismatch"):
                orc.approve_plan_run(run_id, challenge)
        folder, state = orc.load(run_id)
        self.assertFalse(state["handoff_authorization"]["confirmed"])

        folder, state = orc.load(run_id)
        state["plan_revision"] = int(state["plan_revision"]) - 1
        state["handoff_authorization"]["plan_revision"] = state["plan_revision"]
        orc.save(folder, state)
        current = orc.plan_approval_challenge(state)
        with patch.object(orc.sys, "stdin", _TTY()), \
                patch.object(orc, "permission_preflight",
                             return_value={"ok": True, "missing": []}):
            result = orc.approve_plan_run(run_id, current)
        self.assertTrue(result["ok"])
        folder, approved = orc.load(run_id)
        self.assertTrue(approved["handoff_authorization"]["confirmed"])
        self.assertTrue(approved["handoff_authorization"]
                        ["explicit_user_authorization"])
        self.assertEqual(approved["plan_authority"]["approval"]["challenge"],
                         current)


if __name__ == "__main__":
    unittest.main()
