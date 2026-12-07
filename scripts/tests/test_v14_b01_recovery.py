"""v1.4 batch 01: typed failures and durable quota/network recovery.

No live model, provider or network call is made.  The provider strings are
realistic synthetic samples; the clock is patched exactly where the production
policy reads wall time.
"""
from __future__ import annotations

import copy
import datetime as dt
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import test_orchestrator as baseline

orc = baseline.orc

AUTOMATIC = {"version": orc.CONTINUATION_VERSION, "enabled": True,
             "mode": "per_run_local_supervisor",
             "created_at": "2026-01-01T00:00:00+00:00",
             "reason": "test automatic"}


def recovery_state(phase="review", *, corrections=0):
    return {
        "id": "test-run00", "status": "paused", "phase": phase,
        "batch_index": 0, "plan_revision": 1, "amendment_epoch": 0,
        "corrections": corrections,
        "automatic_continuation": copy.deepcopy(AUTOMATIC),
        "retry_ledger": {"version": orc.RETRY_LEDGER_VERSION, "boundaries": {}},
        "automatic_recovery_by_boundary": {},
    }


def reserve(state):
    result = orc.reserve_stage_attempt(state)
    if not result.get("allowed"):
        raise AssertionError(result)
    return result["attempt"]


def close(state, attempt, failure_class, **kwargs):
    return orc.record_stage_attempt_outcome(
        state, attempt, outcome="failed", failure_class=failure_class,
        reason_code=kwargs.pop("reason_code", failure_class),
        stopped=True, source_intact=True, **kwargs)


class TypedFailureTests(unittest.TestCase):
    def test_claude_limit_result_is_quota_with_exit_zero_and_one(self):
        raw = json.dumps({
            "type": "result", "is_error": True,
            "result": "You've hit your limit · resets 5pm",
            "session_id": "ses_quota"})
        moment = orc._clock_moment("2026-12-06T10:00:00")
        with patch.object(orc, "now",
                          return_value="2026-12-06T10:00:00"):
            with self.assertRaises(orc.QuotaFailure) as raised:
                orc.extract_cli_report("claude", raw, Path("job"))
            self.assertEqual(raised.exception.failure_class, "quota")
            deadline = orc._clock_moment(raised.exception.wait_until)
            local_deadline = deadline.astimezone()
            self.assertEqual((local_deadline.hour, local_deadline.minute),
                             (17, 1))
            self.assertEqual(local_deadline.date(), moment.date())
            exit_one = orc.classify_cli_failure(raw, "claude")
            self.assertIsInstance(exit_one, orc.QuotaFailure)
            classification = orc.classify_dispatch_failure(
                exit_one, spawned=True)
            self.assertEqual(classification["failure_class"], "quota")
            self.assertFalse(classification["budgeted"])

    def test_reset_parsing_variants(self):
        now = orc._clock_moment("2026-12-06T10:00:00+00:00")
        epoch = int((now + dt.timedelta(hours=2)).timestamp())
        deadline, source = orc.parse_provider_reset(
            f"Claude AI usage limit reached|{epoch}", now_moment=now)
        self.assertEqual(source, "epoch suffix")
        self.assertAlmostEqual(
            (orc._clock_moment(deadline) - now).total_seconds(),
            2 * 3600 + 60, delta=5)
        probe, probe_source = orc.quota_wait_deadline(
            "API Error: 429 rate_limit_error", now_moment=now)
        self.assertAlmostEqual(
            (orc._clock_moment(probe) - now).total_seconds(),
            30 * 60, delta=5)
        self.assertEqual(probe_source, "unparsed re-probe")
        retry, retry_source = orc.quota_wait_deadline(
            "try again in 2 hours 13 minutes", now_moment=now)
        self.assertEqual(retry_source, "try again in")
        self.assertAlmostEqual(
            (orc._clock_moment(retry) - now).total_seconds(),
            2 * 3600 + 14 * 60, delta=10)
        unparsed = orc.claude_result_failure({
            "is_error": True, "result": "usage limit reached"})
        self.assertIsInstance(unparsed, orc.QuotaFailure)
        vague = orc.claude_result_failure({
            "is_error": True, "result": "You have no credits left"})
        self.assertIsInstance(vague, orc.QuotaFailure)

    def test_claude_http_5xx_is_network(self):
        for status in (529, 500):
            with self.subTest(status=status):
                failure = orc.claude_result_failure(
                    {"is_error": True, "api_error_status": status,
                     "result": "provider unavailable"})
                self.assertIsInstance(failure, orc.NetworkFailure)
                classification = orc.classify_dispatch_failure(
                    failure, spawned=True, elapsed_seconds=5)
                self.assertEqual(classification["failure_class"], "network")
                self.assertFalse(classification["budgeted"])

    def test_untyped_report_or_schema_wording_is_transient(self):
        for message in ("invalid report object", "report schema mismatch",
                        "the report was invalid"):
            with self.subTest(message=message):
                classification = orc.classify_dispatch_failure(
                    RuntimeError(message), spawned=True)
                self.assertEqual(classification["failure_class"], "transient")
                self.assertTrue(classification["budgeted"])

    def test_opencode_and_codex_limit_wording_is_quota(self):
        opencode_event = json.dumps({
            "type": "error", "sessionID": "ses_limit",
            "error": {"message": "try again in 2 hours 13 minutes"}})
        with self.assertRaises(orc.QuotaFailure):
            orc.extract_cli_report("jsonl", opencode_event, Path("job"),
                                   kind="implementer")
        with self.assertRaises(orc.QuotaFailure):
            orc.extract_cli_report(
                "codex", "try again in 2 hours 13 minutes", Path("job"))

    def test_contract_version_is_still_deterministic(self):
        classification = orc.classify_dispatch_failure(
            RuntimeError("contract_version must be 2"), spawned=True)
        self.assertEqual(classification["failure_class"], "deterministic")

    def test_successful_claude_results_are_never_quota(self):
        ok = {"type": "result", "is_error": False, "subtype": "success",
              "structured_output": {"verdict": "approved"},
              "session_id": "s"}
        for text in ("Added rate limit middleware; tests pass.",
                     "| batch | 1733500000 |",
                     "the client should try again in 5 minutes on 429."):
            with self.subTest(text=text):
                self.assertIsNone(
                    orc.claude_result_failure(dict(ok, result=text)))

    def test_opencode_model_text_does_not_classify_a_nonzero_exit(self):
        events = [
            {"type": "text", "sessionID": "ses-work",
             "part": {"text": "test: rate limit returns 429 ... FAIL"}},
            {"type": "tool", "sessionID": "ses-work",
             "part": {"type": "tool",
                      "state": {"output": "try again in 2 hours"}}},
        ]
        raw = "\n".join(json.dumps(event) for event in events)
        self.assertIsNone(orc.classify_cli_failure(raw, "jsonl"))

    def test_opencode_provider_error_event_still_sets_a_quota_deadline(self):
        raw = json.dumps({
            "type": "error", "sessionID": "ses-limit",
            "error": {"message": "Rate limit exceeded, try again in 2 hours"}})
        moment = orc._clock_moment("2026-12-06T10:00:00+00:00")
        with patch.object(orc, "now",
                          return_value="2026-12-06T10:00:00+00:00"):
            failure = orc.classify_cli_failure(raw, "jsonl")
            self.assertIsInstance(failure, orc.QuotaFailure)
            deadline = orc._clock_moment(failure.wait_until)
        self.assertAlmostEqual((deadline - moment).total_seconds(),
                               2 * 3600 + 60, delta=5)

    def test_untyped_limit_wording_is_budgeted_rate_limit(self):
        for message in ("rate limit", "provider said rate_limited",
                        "try again in 5 minutes"):
            with self.subTest(message=message):
                classification = orc.classify_dispatch_failure(
                    RuntimeError(message), spawned=True)
                self.assertEqual(classification["failure_class"], "rate_limit")
                self.assertTrue(classification["budgeted"])
                self.assertEqual(classification["outcome"], "failed")


class NetworkRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.state = recovery_state()
        self.moment = orc._clock_moment("2026-12-06T10:00:00+00:00")
        self.now_patch = patch.object(
            orc, "now",
            side_effect=lambda: self.moment.isoformat(timespec="seconds"))
        self.now_patch.start()
        self.addCleanup(self.now_patch.stop)

    def _advance(self, seconds):
        self.moment += dt.timedelta(seconds=seconds)

    def _clamp_wait_elapsed(self):
        record = orc._automatic_recovery_record(self.state, create=True)
        record["resume_not_before"] = orc._timestamp_at(
            self.moment - dt.timedelta(seconds=1))

    def test_fast_network_failures_back_off_without_budget(self):
        for index in range(20):
            expected = min(900, 30 * (2 ** index))
            attempt = reserve(self.state)
            close(self.state, attempt, "network", budgeted=False,
                  reason_code="network_fast")
            record = orc._automatic_recovery_record(self.state, create=True)
            wait = orc._automatic_recovery_view(
                self.state)["wait"]
            self.assertEqual(wait["class"], "network")
            self.assertAlmostEqual(
                orc._clock_moment(record["resume_not_before"])
                .__sub__(self.moment).total_seconds(), expected, delta=2)
            self.assertFalse(attempt["budgeted"])
            self.assertEqual(
                orc._automatic_recovery_view(self.state)["attempts"], 0)
            self._advance(expected + 1)
            self._clamp_wait_elapsed()
        boundary = self.state["retry_ledger"]["boundaries"][
            orc.retry_boundary_key(self.state)]
        self.assertTrue(all(not item["budgeted"]
                            for item in boundary["attempts"]))
        self.assertFalse(boundary["exhausted"])

    def test_fast_network_cumulative_cap_pauses_with_network_reason(self):
        record = orc._automatic_recovery_record(self.state, create=True)
        record["network_wait_seconds"] = orc.NETWORK_WAIT_MAX_SECONDS - 1
        attempt = reserve(self.state)
        close(self.state, attempt, "network", budgeted=False,
              reason_code="network_fast")
        view = orc._automatic_recovery_view(self.state)
        self.assertEqual(view["state"], "network_exhausted")
        decision = orc._automatic_owner_step(Path("unused"), self.state)
        self.assertEqual(decision["action"], "exhaust")

    def test_slow_network_failure_consumes_one_transient_attempt(self):
        fast = orc.classify_dispatch_failure(
            orc.NetworkFailure("ECONNRESET"), spawned=True,
            elapsed_seconds=119)
        self.assertFalse(fast["budgeted"])
        slow = orc.classify_dispatch_failure(
            orc.NetworkFailure("ECONNRESET"), spawned=True,
            elapsed_seconds=120)
        self.assertTrue(slow["budgeted"])
        attempt = reserve(self.state)
        close(self.state, attempt, "network", budgeted=True,
              reason_code="network_slow")
        self.assertTrue(attempt["budgeted"])
        view = orc._automatic_recovery_view(self.state)
        self.assertEqual(view["attempts"], 1)
        self.assertEqual(view["last_failure_class"], "network")

    def test_success_resets_budget_window_and_wait_totals(self):
        first = reserve(self.state)
        close(self.state, first, "transient")
        record = orc._automatic_recovery_record(self.state, create=True)
        record["quota_wait_seconds"] = 3600
        record["network_wait_seconds"] = 30
        self._advance(3600)
        success_before = reserve(self.state)
        orc.record_stage_attempt_outcome(
            self.state, success_before, outcome="complete",
            failure_class=None, reason_code="complete", budgeted=False,
            stopped=True, source_intact=True, attempt_state="completed")
        record = orc._automatic_recovery_record(self.state, create=True)
        self.assertEqual(record["attempts"], 0)
        self.assertEqual(record["quota_wait_seconds"], 0)
        self.assertEqual(record["network_wait_seconds"], 0)
        self.assertEqual(record["state"], "complete")
        # Seven hours later a new failure is attempt 1 of a fresh streak.
        self._advance(7 * 3600)
        attempt = reserve(self.state)
        close(self.state, attempt, "transient")
        view = orc._automatic_recovery_view(self.state)
        self.assertEqual(view["attempts"], 1)
        self.assertFalse(view["state"] == "expired")
        record = orc._automatic_recovery_record(self.state, create=True)
        record["next_attempt_at"] = orc._timestamp_at(
            self.moment - dt.timedelta(seconds=1))
        admission = orc._automatic_recovery_conditions(self.state)
        self.assertTrue(admission["allowed"], admission)

    def test_five_consecutive_budgeted_failures_exhaust(self):
        for _ in range(5):
            attempt = reserve(self.state)
            close(self.state, attempt, "transient")
            record = orc._automatic_recovery_record(self.state, create=True)
            record["next_attempt_at"] = orc._timestamp_at(
                self.moment - dt.timedelta(seconds=1))
        boundary = self.state["retry_ledger"]["boundaries"][
            orc.retry_boundary_key(self.state)]
        self.assertTrue(boundary["exhausted"])
        self.assertEqual(boundary["exhausted_reason"], "retry_budget")


class DurableWaitTests(unittest.TestCase):
    def test_worker_lost_retries_without_operator_retry_boundary(self):
        state = recovery_state()
        attempt = reserve(state)
        close(state, attempt, "worker_lost", reason_code="worker_lost")
        self.assertTrue(attempt["budgeted"])
        self.assertEqual(attempt["failure_class"], "worker_lost")
        boundary_view = orc.retry_boundary_exhausted(state)
        # A five-attempt budget is not exhausted by one lost worker, so no
        # operator retry-boundary reset is required.
        self.assertTrue(boundary_view is None
                        or boundary_view.get("reason_code") == "recovery_cooling")
        if boundary_view:
            self.assertNotIn("operator_action", boundary_view)
        record = orc._automatic_recovery_record(state, create=True)
        record["next_attempt_at"] = orc._timestamp_at(
            orc._clock_moment() - dt.timedelta(seconds=1))
        admission = orc._automatic_recovery_conditions(state)
        self.assertTrue(admission["allowed"], admission)

    def test_persisted_wait_survives_restart_and_suspend(self):
        state = recovery_state()
        moment = orc._clock_moment("2026-12-06T10:00:00+00:00")
        deadline = orc._timestamp_at(moment + dt.timedelta(hours=2))
        key = orc.retry_boundary_key(state)
        state["retry_ledger"]["boundaries"][key] = {
            "version": orc.RETRY_LEDGER_VERSION, "attempts": [],
            "exhausted": False, "auto_redispatches": 0}
        record = orc._automatic_recovery_record(state, create=True)
        record.update({"resume_not_before": deadline, "wait_class": "quota",
                       "wait_reason": "Claude usage limit",
                       "wait_source": "resets clock",
                       "quota_wait_seconds": 3600,
                       "state": "waiting"})
        # Restart: a fresh dict loaded from JSON behaves identically.
        restarted = json.loads(json.dumps(state))
        with patch.object(orc, "now",
                          return_value="2026-12-06T10:30:00+00:00"):
            decision = orc._automatic_owner_step(Path("unused"), restarted)
        self.assertEqual(decision["action"], "sleep")
        self.assertEqual(decision["deadline"], deadline)
        # Suspend: wall clock jumps past the deadline while monotonic stands
        # still.  The deadline, not the monotonic counter, must end the wait.
        with patch.object(orc, "now",
                          return_value="2026-12-06T12:01:00+00:00"), \
                patch.object(orc.time, "monotonic", return_value=123.0), \
                patch.object(orc.time, "sleep", return_value=None):
            self.assertTrue(orc._owner_sleep(
                Path("unused"), restarted, 9999, deadline=deadline))
            admission = orc._automatic_recovery_conditions(
                restarted, now_moment=orc._clock_moment())
            self.assertTrue(admission["allowed"], admission)
            decision = orc._automatic_owner_step(Path("unused"), restarted)
            self.assertEqual(decision["action"], "resume")

    def test_pause_and_cancel_end_wait_immediately(self):
        state = recovery_state()
        deadline = orc._timestamp_at(
            orc._clock_moment() + dt.timedelta(hours=1))
        folder = Path(self.id().replace(".", "-"))
        folder.mkdir()
        self.addCleanup(lambda: __import__("shutil").rmtree(folder, True))
        orc.atomic_json(folder / "control.json", {"action": "pause"})
        with patch.object(orc.time, "sleep", return_value=None):
            self.assertFalse(orc._owner_sleep(folder, state, 9999,
                                              deadline=deadline))
        orc.atomic_json(folder / "control.json", {"action": "cancel"})
        with patch.object(orc.time, "sleep", return_value=None):
            self.assertFalse(orc._owner_sleep(folder, state, 9999,
                                              deadline=deadline))

    def test_quota_cap_pauses_with_quota_reason(self):
        state = recovery_state()
        record = orc._automatic_recovery_record(state, create=True)
        record["quota_wait_seconds"] = 2 * 3600
        attempt = reserve(state)
        close(state, attempt, "quota", budgeted=False, reason_code="quota",
              wait_until=orc._timestamp_at(
                  orc._clock_moment() + dt.timedelta(hours=1)),
              wait_source="resets clock", quota_cap_seconds=3600)
        view = orc._automatic_recovery_view(state)
        self.assertEqual(view["state"], "quota_exhausted")
        self.assertIn("quota", view["wait"]["reason"].casefold())
        self.assertIn("of", view["wait"]["text"])
        decision = orc._automatic_owner_step(Path("unused"), state)
        self.assertEqual(decision["action"], "exhaust")


class QuotaVisibilityTests(unittest.TestCase):
    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

    def test_status_and_recap_show_class_deadline_reason_and_cumulative(self):
        moment = orc._clock_moment()
        deadline = orc._timestamp_at(moment + dt.timedelta(hours=3, minutes=10))
        self.state.update({
            "automatic_continuation": copy.deepcopy(AUTOMATIC),
            "automatic_recovery": {
                "version": orc.AUTOMATIC_RECOVERY_POLICY_VERSION,
                "enabled": True, "policy": orc._recovery_policy_descriptor(),
                "boundary_key": orc.retry_boundary_key(self.state),
                "attempts": 0, "window_started_at": orc.now(),
                "window_expires_at": orc._timestamp_at(
                    moment + dt.timedelta(hours=6)),
                "next_attempt_at": deadline,
                "last_failure_class": "quota", "last_failure_at": orc.now(),
                "exhausted": False, "state": "waiting",
                "resume_not_before": deadline, "wait_class": "quota",
                "wait_reason": "Claude usage limit",
                "wait_source": "resets clock",
                "quota_wait_seconds": 3 * 3600 + 10 * 60,
                "network_wait_seconds": 0,
                "quota_exhausted": False, "network_exhausted": False,
            }})
        orc.save(self.rundir, self.state)
        status = orc.status_run("test-run00")
        wait = status["recovery"]["wait"]
        self.assertEqual(wait["class"], "quota")
        self.assertIn("quota", wait["text"])
        self.assertIn("of", wait["text"])
        self.assertIn(wait["local_deadline"], status["status_line"]["detail"])
        recap = orc.recap_run("test-run00")
        self.assertIn("quota", recap["text"])
        self.assertIn(wait["local_deadline"], recap["text"])


if __name__ == "__main__":
    unittest.main()
