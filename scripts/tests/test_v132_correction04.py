"""v1.3.2 correction 04: atomic stops, exact owner custody and retry timing."""
from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import test_orchestrator as baseline

orc = baseline.orc

AUTOMATIC = {"version": orc.CONTINUATION_VERSION, "enabled": True,
             "mode": "per_run_local_supervisor", "created_at": "2026-01-01T00:00:00+00:00",
             "reason": "test automatic"}

AGENT_MARKERS = ("ABDULLAH_JOB_ID", "ABDULLAH_RUN_ID", "ABDULLAH_CHECK_TOKEN",
                 "ABDULLAH_PARENT_JOB", "ABDULLAH_AGENT_CONTEXT")


class _FakeTty:
    def isatty(self):
        return True


def wait_for(predicate, timeout=20.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = predicate()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError("condition not met in time")


def owner_record(pid, *, start=None, status="live", boot=True):
    identity = orc.process_identity(pid) or {}
    return {"version": orc.CONTINUATION_VERSION,
            "mode": "per_run_local_supervisor",
            "run_id": "test-run00", "pid": pid,
            "pid_start": identity.get("pid_start") if start is None else start,
            "boot_id": orc._boot_identity() if boot else None,
            "status": status, "started_at": orc.now(),
            "heartbeat_at": orc.now(), "updated_at": orc.now()}


def transient_attempt(key, attempt_id="a1", *, finished_at=None,
                      failure_class="transient", budgeted=True,
                      stopped=True, source_intact=True):
    finished = finished_at or orc.now()
    return {"attempt_id": attempt_id, "boundary_key": key, "at": finished,
            "finished_at": finished, "job_id": "job-" + attempt_id,
            "reason_code": "transient_error", "attempt_state": "incomplete",
            "dispatched": True, "outcome": "failed", "budgeted": budgeted,
            "failure_class": failure_class, "stopped": stopped,
            "source_intact": source_intact}


class Correction04Tests(unittest.TestCase):
    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

    def setUp(self):
        baseline.ControlTests.setUp(self)
        baseline.fast_route_resolution(self)

    # -- helpers ---------------------------------------------------------
    def save_state(self, **updates):
        self.state.update(updates)
        orc.save(self.rundir, self.state)
        return self.state

    def reload(self):
        return orc.read_json(self.rundir / "state.json")

    def paused_automatic(self, *, status="paused", reason="proven transient"):
        return self.save_state(
            status=status, phase="review", pause_reason=reason,
            automatic_continuation=copy.deepcopy(AUTOMATIC),
            plan={"contract_version": 2, "status": "complete", "summary": "plan",
                  "invariants": [], "blocker": "",
                  "batches": [{"title": "batch", "goal": "change",
                               "acceptance": ["done"], "checks": [["true"]],
                               "risk": "ordinary"}]},
            plan_version="plan-version", plan_revision=1, amendment_epoch=0,
            plan_authority={"approved": True, "plan_version": "plan-version",
                            "plan_revision": 1, "amendment_epoch": 0},
            active_job=None, active_check=None)

    def boundary(self, attempts, *, exhausted=False, reason=None):
        key = orc.retry_boundary_key(self.state)
        self.state["retry_ledger"] = {
            "version": orc.RETRY_LEDGER_VERSION,
            "boundaries": {key: {
                "version": orc.RETRY_LEDGER_VERSION,
                "attempts": list(attempts), "exhausted": exhausted,
                "exhausted_reason": reason, "auto_redispatches": 1}}}
        return key

    def recovery_record(self, key, *, state="cooling", attempts=1,
                        next_attempt_at=None, expires_at=None):
        self.state["automatic_recovery"] = {
            "version": orc.AUTOMATIC_RECOVERY_POLICY_VERSION,
            "enabled": True, "policy": orc._recovery_policy_descriptor(),
            "boundary_key": key, "attempts": attempts,
            "window_started_at": orc._timestamp_at(
                orc._clock_moment() - orc.dt.timedelta(hours=1)),
            "window_expires_at": expires_at or orc._timestamp_at(
                orc._clock_moment() + orc.dt.timedelta(hours=1)),
            "next_attempt_at": next_attempt_at,
            "last_failure_class": "transient",
            "last_failure_at": orc.now(), "exhausted": False,
            "state": state}
        orc.save(self.rundir, self.state)

    def legacy_eligible(self):
        plan = {"contract_version": 2, "status": "complete", "summary": "plan",
                "invariants": [], "blocker": "",
                "batches": [{"title": "batch", "goal": "change",
                             "acceptance": ["done"], "checks": [["true"]],
                             "risk": "ordinary"}]}
        self.state.update({
            "status": "paused", "phase": "review", "pause_reason": "transition",
            "plan": plan, "plan_version": orc.content_hash(plan),
            "plan_revision": 1, "amendment_epoch": 0,
            "plan_authority": {"approved": True,
                               "plan_version": orc.content_hash(plan),
                               "plan_revision": 1, "amendment_epoch": 0},
            "active_job": None, "active_check": None})
        self.state.pop("automatic_continuation", None)
        key = self.boundary([transient_attempt("legacy-key")])
        orc.save(self.rundir, self.state)
        return key

    # -- 1. fresh Stop beats resume/attach ------------------------------
    def test_stop_published_during_resume_preflight_wins(self):
        for automatic in (True, False):
            with self.subTest(automatic=automatic):
                mode = copy.deepcopy(AUTOMATIC) if automatic else {
                    "version": orc.CONTINUATION_VERSION, "enabled": False,
                    "mode": "foreground"}
                self.save_state(status="paused", phase="review",
                                pause_reason="reconciled proven stop",
                                automatic_continuation=mode)
                orc._atomic_control_json(self.rundir, {"action": "run"})
                before = orc.decision_view(self.reload())["boundary"]
                published = {}

                def stop_during_preflight(*args, **kwargs):
                    published.update(orc._control_record(self.rundir))
                    orc._atomic_control_json(self.rundir, {
                        "action": "pause",
                        "interrupt": {"reason": "fresh operator stop",
                                      "at": orc.now()}})
                    return {"ok": True, "missing": []}

                with patch.object(orc, "permission_preflight",
                                  side_effect=stop_during_preflight), \
                        patch.object(orc, "call_model") as model, \
                        patch.object(orc, "run_checks") as checks, \
                        patch.object(orc, "_ensure_continuation_owner") as owner:
                    result = orc.resume_run("test-run00")
                self.assertFalse(result["ok"], result)
                self.assertEqual(result["reason_code"], "newer_stop")
                self.assertEqual(orc._control_record(self.rundir)["action"],
                                 "pause")
                state = self.reload()
                self.assertEqual(state["status"], "paused")
                self.assertIn("newer control request", state["pause_reason"])
                self.assertEqual(orc.decision_view(state)["boundary"],
                                 before, "the current checkpoint survives")
                model.assert_not_called()
                checks.assert_not_called()
                owner.assert_not_called()
                journal_path = self.rundir / orc.JOURNAL_FILE
                events = []
                if journal_path.exists():
                    for line in journal_path.read_text(encoding="utf-8").splitlines():
                        try:
                            events.append(json.loads(line).get("event"))
                        except ValueError:
                            continue
                self.assertIn("resume_stopped_by_newer_control", events)

    def test_explicit_resume_clears_the_exact_observed_stop(self):
        self.paused_automatic(status="paused",
                              reason="operator asked to pause")
        orc._atomic_control_json(
            self.rundir, {"action": "pause",
                          "interrupt": {"reason": "operator", "at": orc.now()}})
        with patch.object(orc, "_ensure_continuation_owner") as owner:
            resumed = orc.resume_run("test-run00")
        self.assertTrue(resumed["ok"], resumed)
        self.assertEqual(orc._control_record(self.rundir)["action"], "run")
        self.assertEqual(self.reload()["status"], "running")
        owner.assert_called_once()

    def test_attach_returns_current_status_when_run_lock_is_held(self):
        self.legacy_eligible()
        before = (self.rundir / "state.json").read_bytes()
        lock_path = self.rundir / "supervisor.lock"
        code = (
            "import fcntl,sys,time,pathlib\n"
            "f=open(pathlib.Path(sys.argv[1]),'a+')\n"
            "fcntl.flock(f,fcntl.LOCK_EX)\n"
            "print('locked',flush=True)\n"
            "time.sleep(30)\n")
        holder = subprocess.Popen([sys.executable, "-c", code, str(lock_path)],
                                  stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(holder.stdout.readline().strip(), "locked")
            with contextlib.redirect_stdout(io.StringIO()), \
                    patch.object(orc, "advance") as advance:
                attached = orc.attach_run("test-run00")
            advance.assert_not_called()
            self.assertEqual(attached["attachment_deferred"], "run_lock_held")
            self.assertIsNone(attached["adoption"])
            self.assertEqual((self.rundir / "state.json").read_bytes(), before,
                             "a contended attach writes nothing")
        finally:
            holder.kill()
            holder.wait(timeout=5)
            holder.stdout.close()

    def test_pause_published_before_legacy_adoption_blocks_it(self):
        self.legacy_eligible()
        orc._atomic_control_json(
            self.rundir, {"action": "pause",
                          "interrupt": {"reason": "operator", "at": orc.now()}})
        before = (self.rundir / "state.json").read_bytes()
        with patch.object(orc, "_spawn_continuation_owner",
                          return_value={"state": "live", "live": True}) as spawn:
            attached = orc.attach_run("test-run00")
        self.assertIsNone(attached["adoption"])
        self.assertEqual((self.rundir / "state.json").read_bytes(), before)
        self.assertNotIn("automatic_continuation", self.reload())
        spawn.assert_not_called()

    def test_two_legacy_attaches_record_at_most_one_adoption(self):
        self.legacy_eligible()
        fake = {"state": "live", "live": True,
                "mode": "per_run_local_supervisor"}
        with patch.object(orc, "_spawn_continuation_owner", return_value=fake):
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda _: orc.attach_run("test-run00"),
                                        range(2)))
        adoptions = [item for item in results if item.get("adoption")]
        self.assertLessEqual(len(adoptions), 1)
        state = self.reload()
        self.assertTrue(state["automatic_continuation"]["enabled"])
        self.assertIsNotNone(state.get("automatic_recovery_adoption"))
        self.assertTrue(state["automatic_recovery"]["adopted_from_legacy"])
        self.assertEqual(len([item for item in results
                              if item.get("attachment_deferred")]) <= 1, True,
                         "a contended attach observes rather than rewriting")

    # -- 2. owner custody ------------------------------------------------
    def test_zombie_owner_is_stopped_and_recovered_once(self):
        zombie = subprocess.Popen(["true"])
        try:
            wait_for(lambda: (orc.process_stat(zombie.pid) or {}
                              ).get("state") == "Z")
            orc.atomic_json(self.rundir / orc.CONTINUATION_OWNER_FILE,
                            owner_record(zombie.pid))
            status = orc.continuation_owner_status("test-run00")
            self.assertFalse(status["live"])
            self.assertEqual(status["state"], "stopped")
            self.assertEqual(status["identity"]["reason"], "zombie")

            def recover(run_id, *, reason="attach"):
                record = owner_record(os.getpid(), status="live")
                orc.atomic_json(self.rundir / orc.CONTINUATION_OWNER_FILE,
                                record)
                return orc.continuation_owner_status(
                    run_id, folder=self.rundir,
                    state=orc.read_json(self.rundir / "state.json"))

            self.save_state(status="running", phase="plan",
                            automatic_continuation=copy.deepcopy(AUTOMATIC))
            with patch.object(orc, "_spawn_continuation_owner",
                              side_effect=recover) as spawn, \
                    patch.object(orc, "advance") as advance:
                first = orc.attach_run("test-run00")
            second = orc.attach_run("test-run00")
            self.assertEqual(spawn.call_count, 1)
            advance.assert_not_called()
            self.assertTrue(first["continuation"]["live"])
            self.assertTrue(second["continuation"]["live"])
            self.assertEqual(first["continuation"]["pid"],
                             second["continuation"]["pid"])
        finally:
            zombie.wait(timeout=5)

    def test_ambiguous_owner_blocks_a_second_spawn(self):
        self.save_state(status="running", phase="plan",
                        automatic_continuation=copy.deepcopy(AUTOMATIC))
        orc.atomic_json(self.rundir / orc.CONTINUATION_OWNER_FILE,
                        owner_record(os.getpid(), start=None)
                        | {"pid_start": None})
        status = orc.continuation_owner_status("test-run00")
        self.assertEqual(status["state"], "ambiguous")
        self.assertFalse(status["live"])
        record_path = self.rundir / orc.CONTINUATION_OWNER_FILE
        before = record_path.read_bytes()
        with patch.object(orc, "_spawn_continuation_owner",
                          wraps=orc._spawn_continuation_owner) as spawn:
            attached = orc.attach_run("test-run00")
        spawn.assert_called_once()
        self.assertEqual(record_path.read_bytes(), before,
                         "ambiguous custody is never replaced by a new owner")
        self.assertEqual(attached["continuation"]["state"], "ambiguous")

    def test_ownership_lease_serializes_serve_and_foreground_stage(self):
        self.save_state(status="running", phase="plan",
                        automatic_continuation={"version": 1,
                                                "enabled": False,
                                                "mode": "foreground"})
        lease = orc._ownership_lease(self.rundir)
        self.assertTrue(lease.__enter__())
        try:
            with patch.object(orc, "advance") as advance:
                result = orc.stage_run("test-run00")
            advance.assert_not_called()
            self.assertIn("another dispatcher", result["error"].casefold())
            with patch.object(orc, "advance") as advance, \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                orc.serve("test-run00")
            advance.assert_not_called()
            self.assertIn("owner_present", out.getvalue())
        finally:
            lease.__exit__(None, None, None)

    def test_chat_manual_flag_cannot_hijack_an_automatic_run(self):
        self.save_state(status="running", phase="plan",
                        automatic_continuation=copy.deepcopy(AUTOMATIC))
        with patch.object(orc, "_spawn_continuation_owner",
                          return_value={"state": "live", "live": True}), \
                patch.object(orc, "advance") as advance:
            result = orc.stage_run("test-run00", manual=True)
        advance.assert_not_called()
        self.assertTrue(result["attached"])
        self.assertTrue(result["automatic"])

    def test_status_and_wait_do_not_spawn_or_advance(self):
        self.save_state(status="running", phase="plan",
                        automatic_continuation=copy.deepcopy(AUTOMATIC))
        before = (self.rundir / "state.json").read_bytes()
        with patch.object(orc, "_spawn_continuation_owner") as spawn, \
                patch.object(orc, "advance") as advance:
            orc.status_run("test-run00")
            orc.wait_run("test-run00", timeout_seconds=1)
        spawn.assert_not_called()
        advance.assert_not_called()
        self.assertEqual((self.rundir / "state.json").read_bytes(), before)

    # -- 3. retry timing at admission -----------------------------------
    def test_expired_and_cooling_windows_deny_resume_and_reservation(self):
        self.paused_automatic()
        key = self.boundary([transient_attempt("expired-key")])
        self.recovery_record(
            key, state="expired", attempts=1,
            expires_at=orc._timestamp_at(
                orc._clock_moment() - orc.dt.timedelta(minutes=1)))
        saved = self.reload()
        before_count = len(saved["retry_ledger"]["boundaries"][key]["attempts"])
        with patch.object(orc, "call_model") as model, \
                patch.object(orc, "run_checks") as checks:
            admission = orc._automatic_recovery_conditions(saved)
            reserved = orc.reserve_stage_attempt(saved)
            refused = orc.resume_run("test-run00")
        self.assertFalse(admission["allowed"])
        self.assertEqual(admission["reason_code"], "recovery_expired")
        self.assertFalse(reserved["allowed"])
        self.assertEqual(reserved["reason_code"], "recovery_expired")
        self.assertFalse(refused["ok"])
        self.assertEqual(refused["reason_code"], "recovery_expired")
        self.assertEqual(len(saved["retry_ledger"]["boundaries"][key]["attempts"]),
                         before_count)
        self.assertEqual(orc.decision_view(saved)["reason_code"],
                         "recovery_expired")
        model.assert_not_called()
        checks.assert_not_called()

        self.recovery_record(
            key, state="cooling", attempts=1,
            next_attempt_at=orc._timestamp_at(
                orc._clock_moment() + orc.dt.timedelta(minutes=5)))
        saved = self.reload()
        self.assertEqual(
            orc._automatic_recovery_conditions(saved)["reason_code"],
            "recovery_cooling")
        self.assertEqual(orc.reserve_stage_attempt(saved)["reason_code"],
                         "recovery_cooling")
        self.assertFalse(orc.resume_run("test-run00")["ok"])

    def test_timing_survives_reload_and_allows_the_retry_after_cooldown(self):
        self.paused_automatic()
        key = self.boundary([transient_attempt("reload-key")])
        self.recovery_record(
            key, state="cooling", attempts=1,
            next_attempt_at=orc._timestamp_at(
                orc._clock_moment() + orc.dt.timedelta(minutes=5)))
        # A process restart/reload must not reset the saved cooldown.
        self.assertFalse(orc.reserve_stage_attempt(self.reload())["allowed"])
        self.assertFalse(orc.reserve_stage_attempt(self.reload())["allowed"])
        # Advance the durable clock only.
        state = self.reload()
        history = state.get("automatic_recovery_by_boundary")
        record = (history.get(key) if isinstance(history, dict)
                  else state.get("automatic_recovery")) or {}
        record["next_attempt_at"] = orc._timestamp_at(
            orc._clock_moment() - orc.dt.timedelta(seconds=1))
        state["automatic_recovery"] = record
        orc.save(self.rundir, state)
        state = self.reload()
        reservation = orc.reserve_stage_attempt(state)
        self.assertTrue(reservation["allowed"], reservation)
        self.assertTrue(reservation["automatic"])
        orc.save(self.rundir, state)
        orc.record_stage_attempt_outcome(state, reservation["attempt"],
                                         outcome="complete",
                                         reason_code="complete",
                                         attempt_state="completed")
        orc.save(self.rundir, state)
        self.assertEqual(self.reload()["automatic_recovery"]["state"],
                         "complete")

    def test_permanent_outage_uses_exactly_the_persisted_attempt_cap(self):
        self.paused_automatic()
        key = self.boundary([])
        self.recovery_record(key, state="idle", attempts=0)
        for index in range(orc.AUTOMATIC_RECOVERY_MAX_ATTEMPTS):
            state = self.reload()
            history = state.get("automatic_recovery_by_boundary")
            record = (history.get(key) if isinstance(history, dict)
                      else state.get("automatic_recovery")) or {}
            record["next_attempt_at"] = orc._timestamp_at(
                orc._clock_moment() - orc.dt.timedelta(seconds=1))
            state["automatic_recovery"] = record
            orc.save(self.rundir, state)
            state = self.reload()
            reservation = orc.reserve_stage_attempt(state)
            self.assertTrue(reservation["allowed"], (index, reservation))
            orc.save(self.rundir, state)
            orc.record_stage_attempt_outcome(
                state, reservation["attempt"], outcome="failed",
                failure_class="transient", reason_code="transient_error",
                stopped=True, source_intact=True, budgeted=True,
                attempt_state="incomplete")
            orc.save(self.rundir, state)
        denied = orc.reserve_stage_attempt(self.reload())
        self.assertFalse(denied["allowed"])
        self.assertEqual(denied["reason_code"], "retry_exhausted")
        state = self.reload()
        self.assertEqual(len(state["retry_ledger"]["boundaries"][key]["attempts"]),
                         orc.AUTOMATIC_RECOVERY_MAX_ATTEMPTS)

    def test_operator_reset_reopens_ledger_and_recovery_together(self):
        self.paused_automatic(status="blocked", reason="recovery exhausted")
        key = self.boundary(
            [transient_attempt("reset-%d" % i)
             for i in range(orc.AUTOMATIC_RECOVERY_MAX_ATTEMPTS)],
            exhausted=True, reason="retry_budget")
        self.recovery_record(
            key, state="exhausted",
            attempts=orc.AUTOMATIC_RECOVERY_MAX_ATTEMPTS,
            expires_at=orc._timestamp_at(
                orc._clock_moment() - orc.dt.timedelta(hours=1)))
        state = self.reload()
        state["automatic_recovery"]["exhausted"] = True
        orc.save(self.rundir, state)
        self.assertFalse(orc.reserve_stage_attempt(self.reload())["allowed"])
        with patch.dict(os.environ, {marker: "" for marker in AGENT_MARKERS}), \
                patch.object(orc.sys, "stdin", _FakeTty()):
            result = orc.reset_retry_boundary_run(
                "test-run00", "operator accepted the material change",
                confirmation="retry-boundary:test-run00")
        self.assertTrue(result["ok"], result)
        state = self.reload()
        boundary = state["retry_ledger"]["boundaries"][key]
        self.assertEqual(boundary["attempts"], [])
        self.assertFalse(boundary["exhausted"])
        record = state["automatic_recovery"]
        self.assertEqual(record["attempts"], 0)
        self.assertFalse(record["exhausted"])
        self.assertIsNone(record["next_attempt_at"])
        self.assertEqual(record["state"], "idle")
        reservation = orc.reserve_stage_attempt(self.reload())
        self.assertTrue(reservation["allowed"], reservation)

    def test_permission_source_and_deterministic_blocks_survive_recovery(self):
        self.paused_automatic()
        key = self.boundary([transient_attempt("gate-key")])
        past = orc._timestamp_at(orc._clock_moment() - orc.dt.timedelta(seconds=1))
        self.recovery_record(key, state="ready", attempts=1,
                             next_attempt_at=past)
        state = self.reload()
        self.assertTrue(orc._automatic_recovery_conditions(state)["allowed"])
        state["permission_blocked"] = {"reason": "missing authority"}
        self.assertEqual(
            orc._automatic_recovery_conditions(state)["reason_code"],
            "recovery_blocked")
        self.assertFalse(orc.reserve_stage_attempt(state)["allowed"])
        state["permission_blocked"] = None
        state["source_mutation"] = {"kind": "implementer"}
        self.assertEqual(
            orc._automatic_recovery_conditions(state)["reason_code"],
            "recovery_blocked")
        state["source_mutation"] = None
        state["retry_ledger"]["boundaries"][key]["attempts"].append(
            transient_attempt("det", failure_class="deterministic"))
        self.assertEqual(
            orc._automatic_recovery_conditions(state)["reason_code"],
            "retry_exhausted")


if __name__ == "__main__":
    unittest.main()
