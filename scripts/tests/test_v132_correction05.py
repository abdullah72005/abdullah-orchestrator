"""v1.3.2 correction 05: control ordering and per-boundary recovery timing."""
from __future__ import annotations

import copy
import unittest
from pathlib import Path
from unittest.mock import patch

import test_orchestrator as baseline

orc = baseline.orc

AUTOMATIC = {"version": orc.CONTINUATION_VERSION, "enabled": True,
             "mode": "per_run_local_supervisor",
             "created_at": "2026-01-01T00:00:00+00:00",
             "reason": "test automatic"}


def _plan(summary="one"):
    return {
        "contract_version": 2, "status": "complete", "summary": summary,
        "invariants": ["Keep behavior"], "blocker": "",
        "batches": [{"title": "one", "goal": "change", "acceptance": ["done"],
                     "checks": [["true"]], "risk": "ordinary"}]}


class _TTY:
    def isatty(self):
        return True


def transient_attempt(key, attempt_id="a1", *, finished_at=None,
                      stopped=True, source_intact=True):
    finished = finished_at or orc.now()
    return {"attempt_id": attempt_id, "boundary_key": key, "at": finished,
            "finished_at": finished, "job_id": "job-" + attempt_id,
            "reason_code": "transient_error", "attempt_state": "incomplete",
            "dispatched": True, "outcome": "failed", "budgeted": True,
            "failure_class": "transient", "stopped": stopped,
            "source_intact": source_intact}


class Correction05Tests(unittest.TestCase):
    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

    def setUp(self):
        baseline.ControlTests.setUp(self)
        baseline.fast_route_resolution(self)

    def reload(self):
        return orc.read_json(self.rundir / "state.json")

    def paused_automatic(self):
        return self.save_state(
            status="paused", phase="review", pause_reason="proven transient",
            automatic_continuation=copy.deepcopy(AUTOMATIC),
            plan=_plan(), plan_version="plan-version", plan_revision=1,
            amendment_epoch=0,
            plan_authority={"approved": True, "plan_version": "plan-version",
                            "plan_revision": 1, "amendment_epoch": 0},
            active_job=None, active_check=None)

    def save_state(self, **updates):
        self.state.update(updates)
        orc.save(self.rundir, self.state)
        return self.state

    def boundary(self, attempts=(), *, exhausted=False):
        key = orc.retry_boundary_key(self.state)
        self.state["retry_ledger"] = {
            "version": orc.RETRY_LEDGER_VERSION,
            "boundaries": {key: {
                "version": orc.RETRY_LEDGER_VERSION,
                "attempts": list(attempts), "exhausted": exhausted,
                "auto_redispatches": 0}}}
        orc.save(self.rundir, self.state)
        return key

    # -- 1. one control ordering ----------------------------------------
    def test_stop_published_in_clear_commit_window_survives(self):
        self.paused_automatic()
        self.boundary([])
        real_atomic = orc.atomic_json
        injected = {"done": False}

        def inject_fallback(path, value):
            path = Path(path)
            if (path.name == getattr(orc, "CONTROL_ACK_FILE", "control-ack.json")
                    and not injected["done"]):
                injected["done"] = True
                raw = orc._control_record(self.rundir)
                stop = (orc._read_run_stop(self.rundir)
                        if hasattr(orc, "_read_run_stop") else {})
                revision = max(orc._control_revision(raw),
                               orc._control_revision(stop)) + 1
                record = {"action": "pause", "revision": revision,
                          "interrupt": {"reason": "fresh stop",
                                        "at": orc.now()}}
                # The real lock-free fallback: durable receipt first, then the
                # primary document without the control lock.
                real_atomic(self.rundir / getattr(
                    orc, "RUN_STOP_FILE", "run-stop.json"), record)
                real_atomic(self.rundir / "control.json", record)
            return real_atomic(path, value)

        with patch.object(orc, "atomic_json", side_effect=inject_fallback), \
                patch.object(orc, "permission_preflight",
                             return_value={"ok": True, "missing": []}), \
                patch.object(orc, "call_model") as model, \
                patch.object(orc, "run_checks") as checks:
            resumed = orc.resume_run("test-run00")
        self.assertTrue(injected["done"])
        self.assertTrue(resumed.get("ok"), resumed)
        self.assertEqual(orc._run_cancel_action(self.rundir), "pause")
        self.assertEqual(orc.control(self.rundir), "run",
                         "the older clear may finish its primary write")
        with patch.object(orc, "advance") as advance:
            blocked = orc.stage_run("test-run00", _owner=True)
        advance.assert_not_called()
        model.assert_not_called()
        checks.assert_not_called()
        self.assertIn("stop", (blocked.get("error") or "").casefold())

    def test_check_policy_revalidation_stop_blocks_the_real_spawn(self):
        self.state.update({
            "status": "running", "phase": "verify", "batch_index": 0,
            "plan_revision": 1, "amendment_epoch": 0, "authority_epoch": 0,
            "plan_version": "plan-version", "plan": _plan()})
        orc.save(self.rundir, self.state)
        batch = {"title": "check", "checks": [["true"]]}

        def stop_after_policy(policy):
            orc._atomic_control_json(self.rundir, {
                "action": "pause",
                "interrupt": {"reason": "policy barrier", "at": orc.now()}})

        with patch.object(orc, "revalidate_command_policy",
                          side_effect=stop_after_policy), \
                patch.object(orc, "_spawn_guarded") as spawn:
            with self.assertRaises(InterruptedError):
                orc.run_checks(self.rundir, self.state, self.cfg,
                               self.project, batch)
        spawn.assert_not_called()
        self.assertIsNone(self.reload().get("active_check"),
                          "a prelaunch refusal leaves no live check marker")

    def _gate(self):
        plan = _plan()
        self.state.update({
            "phase": "implement", "status": "awaiting_plan_approval",
            "plan_approval": True, "plan": plan,
            "plan_version": orc.content_hash(plan), "plan_revision": 2,
            "amendment_epoch": 0,
            "plan_authority": {"plan_version": orc.content_hash(plan),
                               "plan_revision": 2, "amendment_epoch": 0,
                               "approved": False,
                               "source": "architect_plan"}})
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

    def test_protected_plan_approval_clears_only_an_observed_stop(self):
        challenge = self._gate()
        orc._atomic_control_json(self.rundir, {
            "action": "pause",
            "interrupt": {"reason": "stop before approval", "at": orc.now()}})
        approved = self._approve(challenge)
        self.assertTrue(approved["ok"], approved)
        self.assertEqual(orc._run_cancel_action(self.rundir), "run")
        self.assertEqual(self.reload()["status"], "running")

    def test_new_stop_racing_plan_approval_keeps_authority(self):
        challenge = self._gate()

        def stop_during_preflight(*_args, **_kwargs):
            orc._atomic_control_json(self.rundir, {
                "action": "pause",
                "interrupt": {"reason": "fresh approval stop",
                              "at": orc.now()}})
            return {"ok": True, "missing": []}

        with patch.object(orc.sys, "stdin", _TTY()), \
                patch.object(orc, "permission_preflight",
                             side_effect=stop_during_preflight), \
                patch.object(orc, "call_model") as model:
            with self.assertRaisesRegex(RuntimeError, "did not clear"):
                orc.approve_plan_run("test-run00", challenge)
        model.assert_not_called()
        state = self.reload()
        self.assertNotEqual(state["status"], "running")
        self.assertEqual(orc._run_cancel_action(self.rundir), "pause")

    def test_fallback_approval_uses_the_same_observed_stop_rule(self):
        self.state.update({
            "status": "blocked", "phase": "implement", "batch_index": 0,
            "plan_revision": 1, "amendment_epoch": 0, "authority_epoch": 0,
            "host": "codex",
            "host_fallback_route": {"model": "gpt-fallback",
                                    "effort": "high"}})
        orc.save(self.rundir, self.state)
        orc._atomic_control_json(self.rundir, {
            "action": "pause",
            "interrupt": {"reason": "stop before fallback", "at": orc.now()}})
        folder, state = orc.load("test-run00")
        with orc.exclusive(folder):
            self.assertTrue(orc.modify_locked(
                folder, state, "test-run00", "approve-fallback",
                role="implementer"))
        self.assertEqual(orc._run_cancel_action(self.rundir), "run")

        self.state.update({"status": "blocked", "pause_reason": "waiting"})
        orc.save(self.rundir, self.state)
        orc._atomic_control_json(self.rundir, {"action": "run"})
        real_clear = orc._clear_run_control_if_unchanged

        def race(folder, binding):
            orc._atomic_control_json(folder, {
                "action": "pause",
                "interrupt": {"reason": "fresh fallback stop",
                              "at": orc.now()}})
            return real_clear(folder, binding)

        folder, state = orc.load("test-run00")
        with orc.exclusive(folder):
            with patch.object(orc, "_clear_run_control_if_unchanged",
                              side_effect=race):
                with self.assertRaisesRegex(RuntimeError, "did not clear"):
                    orc.modify_locked(folder, state, "test-run00",
                                      "approve-fallback", role="implementer")
        self.assertEqual(orc._run_cancel_action(self.rundir), "pause")

    # -- 2. retry timing stays with its boundary ------------------------
    def test_expired_review_timing_survives_a_diagnose_boundary(self):
        self.paused_automatic()
        review_key = self.boundary([])
        state = self.reload()
        review_key = orc.retry_boundary_key(state)
        reservation = orc.reserve_stage_attempt(state)
        self.assertTrue(reservation["allowed"], reservation)
        orc.save(self.rundir, state)
        orc.record_stage_attempt_outcome(
            state, reservation["attempt"], outcome="failed",
            failure_class="transient", reason_code="transient_error",
            stopped=True, source_intact=True, budgeted=True,
            attempt_state="incomplete")
        # Controlled clock: the persisted Review window has elapsed.
        history = state["automatic_recovery_by_boundary"]
        review_record = history[review_key]
        review_record["window_expires_at"] = orc._timestamp_at(
            orc._clock_moment() - orc.dt.timedelta(hours=1))
        state["automatic_recovery"] = review_record
        state["status"] = "paused"
        state["phase"] = "diagnose"
        orc.save(self.rundir, state)

        diagnose = self.reload()
        diagnose_key = orc.retry_boundary_key(diagnose)
        diagnose_reservation = orc.reserve_stage_attempt(diagnose)
        self.assertTrue(diagnose_reservation["allowed"], diagnose_reservation)
        orc.save(self.rundir, diagnose)
        orc.record_stage_attempt_outcome(
            diagnose, diagnose_reservation["attempt"], outcome="complete",
            reason_code="complete", attempt_state="completed")
        diagnose["status"] = "paused"
        diagnose["phase"] = "review"
        orc.save(self.rundir, diagnose)

        returned = self.reload()
        history = returned["automatic_recovery_by_boundary"]
        self.assertEqual(history[review_key]["window_expires_at"],
                         review_record["window_expires_at"])
        self.assertNotIn(diagnose_key, history,
                         "an intermediate boundary did not replace Review")
        refused = orc.reserve_stage_attempt(returned)
        self.assertFalse(refused["allowed"], refused)
        self.assertEqual(refused["reason_code"], "recovery_expired")

    def test_cooling_expired_unproven_and_reconcilable_actions_agree(self):
        self.paused_automatic()
        key = self.boundary([transient_attempt("agree")])
        state = self.reload()
        state["automatic_recovery"] = {
            "version": orc.AUTOMATIC_RECOVERY_POLICY_VERSION,
            "enabled": True, "policy": orc._recovery_policy_descriptor(),
            "boundary_key": key, "attempts": 1,
            "window_started_at": orc._timestamp_at(
                orc._clock_moment() - orc.dt.timedelta(hours=2)),
            "window_expires_at": orc._timestamp_at(
                orc._clock_moment() + orc.dt.timedelta(hours=1)),
            "next_attempt_at": orc._timestamp_at(
                orc._clock_moment() + orc.dt.timedelta(minutes=5)),
            "last_failure_class": "transient", "last_failure_at": orc.now(),
            "exhausted": False, "state": "cooling"}
        state["automatic_recovery_by_boundary"] = {key: state["automatic_recovery"]}
        orc.save(self.rundir, state)

        cooling = self.reload()
        decision = orc.decision_view(cooling)
        self.assertEqual(decision["reason_code"], "recovery_cooling")
        self.assertEqual(orc.next_action_for(cooling), decision["action"])
        self.assertEqual(decision["action"], "orchestrator_status")
        self.assertIn("cooling", orc._display_pause_reason(cooling).casefold())

        expired = copy.deepcopy(cooling)
        expired["automatic_recovery"]["window_expires_at"] = orc._timestamp_at(
            orc._clock_moment() - orc.dt.timedelta(minutes=1))
        expired["automatic_recovery_by_boundary"][key] = \
            expired["automatic_recovery"]
        decision = orc.decision_view(expired)
        self.assertEqual(decision["reason_code"], "recovery_expired")
        self.assertEqual(orc.next_action_for(expired), decision["action"])
        self.assertEqual(decision["action"], "none")
        self.assertTrue(orc.final_answer_allowed(
            expired, orc.next_action_for(expired)))
        self.assertIn("expired", orc._display_pause_reason(expired).casefold())

        unproven = copy.deepcopy(cooling)
        boundary = unproven["retry_ledger"]["boundaries"][key]
        boundary["attempts"][0]["stopped"] = False
        decision = orc.decision_view(unproven)
        self.assertEqual(decision["reason_code"], "recovery_unproven")
        self.assertEqual(orc.next_action_for(unproven), decision["action"])

        reconcilable = copy.deepcopy(cooling)
        reconcilable["status"] = "uncertain"
        reconcilable["active_job"] = {
            "id": "j1", "kind": "reviewer", "role": "reviewer",
            "status": "uncertain", "path": str(self.rundir / "jobs/j1"),
            "created_at": orc.now(), "pid": 999999}
        decision = orc.decision_view(reconcilable)
        self.assertEqual(decision["action"], "orchestrator_reconcile")
        self.assertEqual(orc.next_action_for(reconcilable),
                         "orchestrator_reconcile")


if __name__ == "__main__":
    unittest.main()
