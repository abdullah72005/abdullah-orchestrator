"""v1.3.1: long-running OpenCode worker activity stays advisory and current."""
from __future__ import annotations

import json
import os
import time
import unittest
from unittest.mock import patch
import datetime as dt

import test_orchestrator as baseline
orc = baseline.orc


class LongRunningActivityTests(unittest.TestCase):
    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

    def start_attempt(self, elapsed=0.0, attempt="attempt-long"):
        identity = orc.process_identity(os.getpid()) or {}
        self.state["status"] = "running"
        orc.journal_event(
            self.rundir, self.state, "stage_start", stage="implement",
            role="implementer", agent_label="Implementer", task="write code",
            expected="focused change", attempt=attempt,
            monotonic_started=time.monotonic() - elapsed,
            boot_id=orc._boot_identity(), owner_pid=os.getpid(),
            owner_pid_start=identity.get("pid_start"),
            batch={"index": 0, "label": "batch 1"})
        job_dir = self.rundir / "jobs" / ("impl-" + attempt)
        job_dir.mkdir(parents=True)
        job = {"id": "impl-" + attempt, "role": "implementer",
               "status": "running", "path": str(job_dir),
               "session_id": "ses-long",
               "route": {"provider": "opencode"}}
        self.state["active_job"] = job
        self.state["active_attempt"] = attempt
        orc.atomic_json(self.rundir / orc.ACTIVE_ATTEMPT_FILE, {
            "attempt": attempt, "stage": "implement", "role": "implementer",
            "agent_label": "Implementer", "task": "write code",
            "monotonic_started": time.monotonic() - elapsed,
            "boot_id": orc._boot_identity(), "owner_pid": os.getpid(),
            "owner_pid_start": identity.get("pid_start"), "job_id": job["id"]})
        # Keep the supervisor's last lifecycle event old without sleeping.
        at = (dt.datetime.now(dt.timezone.utc)
              - dt.timedelta(seconds=max(0.0, elapsed))).isoformat()
        line = json.dumps({"at": at, "event": "stage_activity",
                           "activity": "worker_launched", "job_id": job["id"],
                           "role": "implementer", "attempt": attempt})
        with (self.rundir / orc.JOURNAL_FILE).open("a") as stream:
            stream.write(line + "\n")
        orc.save(self.rundir, self.state)
        return attempt, job, job_dir

    def write_events(self, job_dir, *records):
        (job_dir / "events.log").write_text(
            "\n".join(json.dumps(record) for record in records) + "\n")

    def test_worker_age_is_independent_at_45_60_and_180_minutes(self):
        for minutes in (45, 60, 180):
            with self.subTest(minutes=minutes):
                attempt, job, job_dir = self.start_attempt(
                    elapsed=minutes * 60, attempt=f"attempt-{minutes}")
                self.write_events(job_dir, {
                    "type": "reasoning", "sessionID": "ses-long",
                    "timestamp": int(time.time() * 1000) - 4000,
                    "part": {"type": "reasoning"}})
                snapshot = orc.stage_snapshot(self.rundir, self.state)
                self.assertEqual(snapshot["attempt_id"], attempt)
                self.assertTrue(snapshot["active"])
                self.assertEqual(snapshot["next_action"],
                                 "orchestrator_status")
                self.assertFalse(snapshot["final_allowed"])
                self.assertTrue(snapshot["long_running"])
                self.assertIn("never authorize interrupt, retry, completion "
                              "or redispatch",
                              snapshot["long_running_marker"])
                self.assertGreaterEqual(
                    snapshot["supervisor_activity_age_seconds"], minutes * 60)
                self.assertEqual(snapshot["quiet_source"],
                                 "supervisor_journal")
                self.assertLess(snapshot["worker_stream_age_seconds"], 10)
                self.assertEqual(snapshot["worker_stream_timestamp_status"],
                                 "valid")
                self.assertEqual(snapshot["worker_stream_activity"],
                                 "worker reasoning")
                self.assertEqual(snapshot["worker_stream_job_id"], job["id"])
                self.assertEqual(snapshot["worker_stream_session_status"],
                                 "matched")
                message = orc.stage_progress_message(snapshot)
                self.assertIn("worker stream", message)

    def test_fresh_event_updates_age_even_when_the_label_is_unchanged(self):
        attempt, job, job_dir = self.start_attempt(elapsed=2700)
        old = int(time.time() * 1000) - 120000
        self.write_events(job_dir, {
            "type": "reasoning", "sessionID": "ses-long",
            "timestamp": old, "part": {"type": "reasoning"}})
        first = orc.stage_snapshot(self.rundir, self.state)
        self.write_events(job_dir, {
            "type": "reasoning", "sessionID": "ses-long",
            "timestamp": int(time.time() * 1000),
            "part": {"type": "reasoning"}})
        second = orc.stage_snapshot(self.rundir, self.state)
        self.assertEqual(first["worker_stream_activity"],
                         second["worker_stream_activity"])
        self.assertLess(second["worker_stream_age_seconds"],
                        first["worker_stream_age_seconds"])
        self.assertNotEqual(first["worker_stream_event_at"],
                            second["worker_stream_event_at"])
        self.assertNotEqual(first["worker_stream_age_bucket"],
                            second["worker_stream_age_bucket"])
        self.assertTrue(second["active"])
        self.assertEqual(second["next_action"], "orchestrator_status")

    def test_missing_or_invalid_timestamp_is_unknown_not_fresh(self):
        for name, record in (
                ("missing", {"type": "reasoning", "sessionID": "ses-long"}),
                ("invalid", {"type": "reasoning", "timestamp": "not-a-time"}),
                ("future", {"type": "reasoning",
                            "timestamp": int(time.time() * 1000) + 600000})):
            with self.subTest(name=name):
                attempt, job, job_dir = self.start_attempt(
                    attempt="attempt-" + name)
                self.write_events(job_dir, record)
                snapshot = orc.stage_snapshot(self.rundir, self.state)
                self.assertIsNone(snapshot["worker_stream_age_seconds"])
                self.assertIn(snapshot["worker_stream_timestamp_status"],
                              {"unavailable", "future"})
                self.assertTrue(snapshot["active"])
                self.assertEqual(snapshot["next_action"],
                                 "orchestrator_status")

    def test_mismatched_worker_session_cannot_claim_freshness(self):
        attempt, job, job_dir = self.start_attempt()
        self.write_events(
            job_dir,
            {"type": "reasoning", "sessionID": "ses-other",
             "timestamp": int(time.time() * 1000),
             "part": {"type": "reasoning"}},
            {"type": "reasoning", "sessionID": "ses-long",
             "part": {"type": "reasoning"}})
        snapshot = orc.stage_snapshot(self.rundir, self.state)
        self.assertIsNone(snapshot["worker_stream_age_seconds"])
        self.assertEqual(snapshot["worker_stream_activity"],
                         "worker reasoning")
        self.assertEqual(snapshot["worker_stream_timestamp_status"],
                         "unavailable")
        self.assertEqual(snapshot["worker_stream_session_status"],
                         "matched")

    def test_neighboring_job_cannot_claim_this_attempts_freshness(self):
        attempt, job, job_dir = self.start_attempt(elapsed=2700)
        self.write_events(job_dir, {
            "type": "reasoning", "sessionID": "ses-long",
            "timestamp": int(time.time() * 1000) - 600000,
            "part": {"type": "reasoning"}})
        other_dir = self.rundir / "jobs" / "neighbor"
        other_dir.mkdir(parents=True)
        (other_dir / "events.log").write_text(json.dumps({
            "type": "step_finish", "sessionID": "ses-neighbor",
            "timestamp": int(time.time() * 1000)}) + "\n")
        self.state["active_job"] = {
            "id": "neighbor", "role": "implementer", "status": "running",
            "path": str(other_dir), "route": {"provider": "opencode"}}
        orc.save(self.rundir, self.state)
        snapshot = orc.stage_snapshot(self.rundir, self.state)
        self.assertEqual(snapshot["attempt_id"], attempt)
        self.assertTrue(snapshot["active"])
        self.assertIsNone(snapshot["worker_stream_age_seconds"])
        self.assertIsNone(snapshot["worker_stream_activity"])
        self.assertEqual(snapshot["worker_stream_timestamp_status"],
                         "unavailable")


    def test_wait_is_read_only_bounded_and_attempt_scoped(self):
        attempt, job, job_dir = self.start_attempt()
        self.write_events(job_dir, {
            "type": "reasoning", "sessionID": "ses-long",
            "timestamp": int(time.time() * 1000),
            "part": {"type": "reasoning"}})
        state_before = (self.rundir / "state.json").read_bytes()
        journal_before = (self.rundir / orc.JOURNAL_FILE).read_bytes()
        result = orc.wait_run("test-run00", attempt_id=attempt,
                              timeout_seconds=0.2)
        self.assertTrue(result["pending"])
        self.assertTrue(result["attached"])
        self.assertEqual(result["attempt_id"], attempt)
        self.assertEqual(result["next_action"], "orchestrator_wait")
        self.assertFalse(result["final_allowed"])
        self.assertEqual((self.rundir / "state.json").read_bytes(), state_before)
        self.assertEqual((self.rundir / orc.JOURNAL_FILE).read_bytes(),
                         journal_before)
        mismatch = orc.wait_run("test-run00", attempt_id="attempt-other",
                                timeout_seconds=0.2)
        self.assertFalse(mismatch["attached"])
        self.assertFalse(mismatch["pending"])
        self.assertEqual(mismatch["current_attempt_id"], attempt)

    def test_attempt_survives_heartbeat_pressure_across_180_minutes(self):
        attempt, job, job_dir = self.start_attempt(elapsed=45 * 60)
        self.write_events(job_dir, {
            "type": "reasoning", "sessionID": "ses-long",
            "timestamp": int(time.time() * 1000),
            "part": {"type": "reasoning"}})
        bucket = 0
        for minutes in (45, 60, 120, 180):
            target = minutes * 2  # one coalesced heartbeat per 30s bucket
            while bucket < target:
                orc._coalesced_heartbeat(
                    self.rundir, self.state, attempt, bucket * 30)
                bucket += 1
            with self.subTest(minutes=minutes):
                snapshot = orc.stage_snapshot(self.rundir, self.state)
                self.assertEqual(snapshot["attempt_id"], attempt)
                self.assertTrue(snapshot["active"])
                self.assertEqual(snapshot["worker_stream_activity"],
                                 "worker reasoning")
                self.assertIsNotNone(snapshot["worker_stream_age_seconds"])
                self.assertEqual(snapshot["next_action"],
                                 "orchestrator_status")
                self.assertFalse(snapshot["final_allowed"])
                self.assertTrue(snapshot["long_running"])
                self.assertEqual(len(list((self.rundir / "jobs").iterdir())), 1)

        # A late event for a replaced attempt cannot clear the live one.
        recent = orc.journal_tail_bounded(self.rundir, 200)
        self.assertFalse([event for event in recent
                          if event.get("event") == "stage_start"],
                         "fixture did not rotate stage_start out of the tail")
        orc.journal_event(
            self.rundir, self.state, "stage_end", attempt="attempt-old",
            outcome="complete", next_action="none", elapsed_seconds=1.0)
        snapshot = orc.stage_snapshot(self.rundir, self.state)
        self.assertEqual(snapshot["attempt_id"], attempt)
        self.assertTrue(snapshot["active"])
        self.assertEqual(snapshot["worker_stream_activity"],
                         "worker reasoning")

    def test_finished_anchor_returns_its_terminal_result_under_pressure(self):
        attempt, job, job_dir = self.start_attempt(elapsed=45 * 60)
        self.write_events(job_dir, {
            "type": "reasoning", "sessionID": "ses-long",
            "timestamp": int(time.time() * 1000),
            "part": {"type": "reasoning"}})
        for bucket in range(180 * 2):  # 180 simulated minutes of heartbeats
            orc._coalesced_heartbeat(
                self.rundir, self.state, attempt, bucket * 30)
        recent = orc.journal_tail_bounded(self.rundir, 200)
        self.assertFalse([event for event in recent
                          if event.get("event") == "stage_start"],
                         "fixture did not rotate stage_start out of the tail")
        # The same supervisor finishes the Implementer, clears the job and lets
        # the workflow advance to verification.
        self.state["active_job"] = None
        self.state["phase"] = "verify"
        orc.save(self.rundir, self.state)
        end_event = orc.journal_event(
            self.rundir, self.state, "stage_end", stage="implement",
            role="implementer", attempt=attempt, outcome="complete",
            next_action="orchestrator_stage", elapsed_seconds=10800.0)
        # stage_run persists this immediately after the authoritative end row.
        orc._record_anchor_terminal(self.rundir, attempt, end_event)

        snapshot = orc.stage_snapshot(self.rundir, self.state)
        self.assertEqual(snapshot["attempt_id"], attempt)
        self.assertFalse(snapshot["active"])
        self.assertEqual(snapshot["outcome"], "complete")
        self.assertEqual(snapshot["next_action"], "orchestrator_stage")
        self.assertFalse(snapshot["final_allowed"])
        self.assertEqual(snapshot["ownership"], "complete")
        self.assertEqual(len(list((self.rundir / "jobs").iterdir())), 1)

        waited = orc.wait_run("test-run00", attempt_id=attempt,
                              timeout_seconds=0.2)
        self.assertFalse(waited["pending"])
        self.assertFalse(waited["timed_out"])
        self.assertTrue(waited["attached"])
        self.assertEqual(waited["outcome"], "complete")
        self.assertEqual(waited["next_action"], "orchestrator_stage")
        self.assertFalse(waited["final_allowed"])

        # Later unrelated journal events cannot resurrect the finished anchor.
        for index in range(40):
            orc.journal_event(self.rundir, self.state, "stage_activity",
                              attempt=attempt, activity="worker reasoning",
                              job_id=job["id"])
        again = orc.stage_snapshot(self.rundir, self.state)
        self.assertFalse(again["active"])
        self.assertEqual(again["outcome"], "complete")

        # Even after the terminal row itself rotates out of the bounded tail,
        # the durable terminal beside the anchor keeps the result readable.
        for index in range(220):
            orc._coalesced_heartbeat(self.rundir, self.state, attempt, index * 30)
        recent = orc.journal_tail_bounded(self.rundir, 200)
        self.assertFalse([event for event in recent
                          if event.get("event") == "stage_end"],
                         "fixture did not rotate stage_end out of the tail")
        rotated = orc.stage_snapshot(self.rundir, self.state)
        self.assertFalse(rotated["active"])
        self.assertEqual(rotated["attempt_id"], attempt)
        self.assertEqual(rotated["outcome"], "complete")
        self.assertEqual(rotated["next_action"], "orchestrator_stage")
        self.assertFalse(orc.wait_run("test-run00", attempt_id=attempt,
                                      timeout_seconds=0.1)["pending"])

        # An old terminal row leaves a genuinely newer attempt untouched.
        orc.journal_event(
            self.rundir, self.state, "stage_start", stage="verify",
            role=None, agent_label="Supervisor", task="run checks",
            expected="checks", attempt="attempt-verify-new",
            monotonic_started=time.monotonic(), boot_id=orc._boot_identity(),
            owner_pid=os.getpid(),
            owner_pid_start=(orc.process_identity(os.getpid()) or {}
                             ).get("pid_start"))
        newest = orc.stage_snapshot(self.rundir, self.state)
        self.assertEqual(newest["attempt_id"], "attempt-verify-new")
        self.assertTrue(newest["active"])

    def test_failed_terminal_write_cannot_resurrect_completed_attempt(self):
        self.state["phase"] = "plan"
        orc.save(self.rundir, self.state)
        original_atomic = orc.atomic_json
        failed = {"used": False}

        def flaky_atomic(path, value):
            if (not failed["used"]
                    and str(path).endswith(orc.ACTIVE_ATTEMPT_FILE)
                    and isinstance(value, dict) and "terminal" in value):
                failed["used"] = True
                raise OSError("synthetic terminal projection failure")
            return original_atomic(path, value)

        def finish_after_pressure(folder, state, cfg, deadline=None):
            # The real admitted attempt survives 180 simulated minutes, then
            # finishes normally and advances the workflow.
            admitted = orc.read_json(folder / orc.ACTIVE_ATTEMPT_FILE)["attempt"]
            for bucket in range(180 * 2):
                orc._coalesced_heartbeat(folder, state, admitted, bucket * 30)
            state["phase"] = "implement"
            orc.save(folder, state)

        with patch.object(orc, "advance", side_effect=finish_after_pressure), \
                patch.object(orc, "atomic_json", side_effect=flaky_atomic):
            result = orc.stage_run("test-run00")
        self.assertTrue(failed["used"], "terminal projection failure not exercised")
        self.assertEqual(result["stage"], "plan")
        self.assertEqual(result["outcome"], "complete")

        events = orc.journal_tail_bounded(self.rundir, 200)
        starts = [event for event in events if event.get("event") == "stage_start"]
        self.assertEqual(len(starts), 0,
                         "fixture did not rotate stage_start out of the tail")
        anchor = orc.read_json(self.rundir / orc.ACTIVE_ATTEMPT_FILE)
        attempt = anchor["attempt"]
        self.assertNotIn("terminal", anchor)
        state = orc.read_json(self.rundir / "state.json")
        snapshot = orc.stage_snapshot(self.rundir, state)
        self.assertEqual(snapshot["attempt_id"], attempt)
        self.assertFalse(snapshot["active"])
        self.assertEqual(snapshot["outcome"], "complete")
        self.assertEqual(snapshot["terminal_source"], "journal")
        self.assertEqual(snapshot["next_action"], "orchestrator_stage")

        # Both the start and the authoritative end leave the bounded tail.
        for index in range(210):
            orc.journal_event(self.rundir, self.state, "stage_activity",
                              attempt="attempt-unrelated",
                              activity="worker reasoning")
        recent = orc.journal_tail_bounded(self.rundir, 200)
        self.assertFalse([event for event in recent
                          if event.get("event") == "stage_end"],
                         "fixture did not rotate stage_end out of the tail")

        state = orc.read_json(self.rundir / "state.json")
        recovered = orc.stage_snapshot(self.rundir, state)
        self.assertEqual(recovered["attempt_id"], attempt)
        self.assertFalse(recovered["active"])
        self.assertEqual(recovered["outcome"], "complete")
        self.assertEqual(recovered["terminal_source"], "ownership")
        self.assertFalse(recovered["recovery_required"])
        self.assertEqual(recovered["next_action"], "orchestrator_stage")
        self.assertEqual(recovered["ownership"], "complete")

        waited = orc.wait_run("test-run00", attempt_id=attempt,
                              timeout_seconds=0.1)
        self.assertFalse(waited["pending"])
        self.assertFalse(waited["timed_out"])
        self.assertEqual(waited["outcome"], "complete")
        self.assertEqual(waited["next_action"], "orchestrator_stage")

        # The authoritative journal record itself is never rewritten or lost.
        journal = [json.loads(line) for line
                   in (self.rundir / orc.JOURNAL_FILE).read_text().splitlines()]
        ends = [event for event in journal
                if event.get("event") == "stage_end"
                and event.get("attempt") == attempt]
        self.assertEqual(len(ends), 1)
        self.assertEqual(ends[0]["outcome"], "complete")

    def test_state_derives_when_durable_terminals_are_missing(self):
        attempt, job, job_dir = self.start_attempt()
        for bucket in range(210):
            orc._coalesced_heartbeat(self.rundir, self.state, attempt, bucket * 30)
        # A persisted completion whose journal rows and optional terminal
        # records are all gone: the cleared marker plus phase is the last
        # bounded evidence.
        state = orc.read_json(self.rundir / "state.json")
        state["phase"] = "verify"
        state["active_attempt"] = None
        state["active_job"] = None
        orc.save(self.rundir, state)
        snapshot = orc.stage_snapshot(self.rundir, state)
        self.assertEqual(snapshot["attempt_id"], attempt)
        self.assertFalse(snapshot["active"])
        self.assertEqual(snapshot["outcome"], "complete")
        self.assertEqual(snapshot["terminal_source"], "state")
        self.assertEqual(snapshot["next_action"], "orchestrator_stage")
        self.assertFalse(orc.wait_run("test-run00", attempt_id=attempt,
                                      timeout_seconds=0.1)["pending"])

    def test_exceptional_finalization_never_resurrects_attempt(self):
        self.state["phase"] = "plan"
        orc.save(self.rundir, self.state)
        original_atomic = orc.atomic_json
        failed = {"used": False}

        def flaky_atomic(path, value):
            if (not failed["used"]
                    and str(path).endswith(orc.ACTIVE_ATTEMPT_FILE)
                    and isinstance(value, dict) and "terminal" in value):
                failed["used"] = True
                raise OSError("synthetic terminal projection failure")
            return original_atomic(path, value)

        def crash_after_pressure(folder, state, cfg, deadline=None):
            admitted = orc.read_json(folder / orc.ACTIVE_ATTEMPT_FILE)["attempt"]
            for bucket in range(180 * 2):
                orc._coalesced_heartbeat(folder, state, admitted, bucket * 30)
            # Mutations that an unexpected exception must never persist.
            state["phase"] = "verify"
            state["implementation"] = {"partial": True}
            raise KeyError("synthetic unexpected stage exception")

        with patch.object(orc, "advance", side_effect=crash_after_pressure), \
                patch.object(orc, "atomic_json", side_effect=flaky_atomic):
            with self.assertRaises(KeyError):
                orc.stage_run("test-run00")
        self.assertTrue(failed["used"], "terminal projection failure not exercised")

        anchor = orc.read_json(self.rundir / orc.ACTIVE_ATTEMPT_FILE)
        attempt = anchor["attempt"]
        self.assertNotIn("terminal", anchor)
        state = orc.read_json(self.rundir / "state.json")
        # The workflow state was not saved after the crash: no phase promotion,
        # no partial implementation, and the in-memory clear did not persist.
        self.assertEqual(state["phase"], "plan")
        self.assertIsNone(state.get("implementation"))
        self.assertEqual(state["status"], "running")
        self.assertEqual(state["active_attempt"], attempt)

        end = orc.read_json(self.rundir / orc.ATTEMPT_TERMINAL_FILE)
        self.assertEqual(end["attempt"], attempt)
        self.assertEqual(end["outcome"], "error")
        self.assertEqual(end["source"], "ownership")
        events = orc.journal_tail_bounded(self.rundir, 200)
        journal_ends = [event for event in events
                        if event.get("event") == "stage_end"]
        self.assertEqual(len(journal_ends), 1)
        self.assertEqual(journal_ends[0]["attempt"], attempt)
        self.assertEqual(journal_ends[0]["outcome"], "error")
        self.assertIn("KeyError", journal_ends[0]["error"])

        # Both the start and end rows leave the bounded tail.
        for index in range(210):
            orc.journal_event(self.rundir, self.state, "stage_activity",
                              attempt="attempt-unrelated",
                              activity="worker reasoning")
        recent = orc.journal_tail_bounded(self.rundir, 200)
        self.assertFalse([event for event in recent
                          if event.get("event") in {"stage_start", "stage_end"}],
                         "fixture did not rotate the stage rows out")

        snapshot = orc.stage_snapshot(self.rundir, state)
        self.assertEqual(snapshot["attempt_id"], attempt)
        self.assertFalse(snapshot["active"])
        self.assertEqual(snapshot["outcome"], "error")
        self.assertEqual(snapshot["terminal_source"], "ownership")
        self.assertFalse(snapshot["recovery_required"])
        self.assertNotEqual(snapshot["next_action"], "orchestrator_wait")
        self.assertFalse(snapshot["final_allowed"])

        waited = orc.wait_run("test-run00", attempt_id=attempt,
                              timeout_seconds=0.1)
        self.assertFalse(waited["pending"])
        self.assertFalse(waited["timed_out"])
        self.assertEqual(waited["outcome"], "error")

    def test_legacy_anchor_without_marker_still_uses_phase(self):
        attempt, job, job_dir = self.start_attempt()
        for bucket in range(210):
            orc._coalesced_heartbeat(self.rundir, self.state, attempt, bucket * 30)
        self.assertFalse([event for event in
                          orc.journal_tail_bounded(self.rundir, 200)
                          if event.get("event") == "stage_start"])
        # A pre-marker run has no active_attempt key; the recorded phase is its
        # only bounded corroboration and must keep a genuinely live attempt live.
        state = orc.read_json(self.rundir / "state.json")
        state.pop("active_attempt", None)
        state["phase"] = "implement"
        snapshot = orc.stage_snapshot(self.rundir, state)
        self.assertEqual(snapshot["attempt_id"], attempt)
        self.assertTrue(snapshot["active"])
        self.assertEqual(snapshot["next_action"], "orchestrator_status")

    def test_unrecoverable_anchor_is_typed_and_not_live(self):
        attempt, job, job_dir = self.start_attempt()
        for bucket in range(210):
            orc._coalesced_heartbeat(self.rundir, self.state, attempt, bucket * 30)
        # Durable state lost the phase that could prove completion.
        state = {"id": "test-run00", "status": "running"}
        snapshot = orc.stage_snapshot(self.rundir, state)
        self.assertEqual(snapshot["attempt_id"], attempt)
        self.assertFalse(snapshot["active"])
        self.assertEqual(snapshot["outcome"], "unknown")
        self.assertEqual(snapshot["terminal_source"], "unavailable")
        self.assertTrue(snapshot["recovery_required"])
        self.assertEqual(snapshot["next_action"], "orchestrator_status")
        self.assertFalse(snapshot["final_allowed"])

    def test_malformed_stop_receipt_cannot_skip_stage_end(self):
        orc.save(self.rundir, self.state)
        original_read = orc.read_json

        def read(path):
            if "attempt-stops" in str(path):
                raise json.JSONDecodeError("malformed receipt", "{}", 0)
            return original_read(path)

        with patch.object(orc, "advance",
                          side_effect=RuntimeError("synthetic failure")), \
                patch.object(orc, "read_json", side_effect=read):
            result = orc.stage_run("test-run00")
        self.assertFalse(result["ok"])
        events = orc.journal_tail_bounded(self.rundir, 50)
        starts = [event for event in events if event.get("event") == "stage_start"]
        ends = [event for event in events if event.get("event") == "stage_end"]
        self.assertEqual(len(starts), 1)
        self.assertEqual(len(ends), 1)
        self.assertEqual(starts[0]["attempt"], ends[0]["attempt"])
        state = original_read(self.rundir / "state.json")
        self.assertEqual(state["status"], "blocked")
        self.assertIsNone(state["active_job"])
        anchor = original_read(self.rundir / orc.ACTIVE_ATTEMPT_FILE)
        self.assertEqual(anchor.get("terminal", {}).get("attempt"),
                         starts[0]["attempt"])
        self.assertEqual(anchor.get("terminal", {}).get("outcome"), "error")

    def test_stop_attribution_distinguishes_observed_sources(self):
        attempt = "attempt-stop"
        control = self.rundir / "control.json"
        self.assertIsNone(orc._stop_attribution(
            self.rundir, {"failed_jobs": []}, attempt, None, {}))
        orc.publish_attempt_cancel(self.rundir, attempt, "Host cancelled",
                                   source="mcp_cancel")
        receipt = orc._attempt_stop_record(self.rundir, attempt)
        stop = orc._stop_attribution(
            self.rundir, {"failed_jobs": []}, attempt,
            "Run pause requested", receipt)
        self.assertEqual(stop["source"], "mcp_cancel")
        orc.consume_attempt_control(self.rundir, attempt)
        orc.publish_attempt_cancel(self.rundir, attempt,
                                   orc.MCP_EOF_CANCEL_REASON,
                                   source="mcp_cancel")
        receipt = orc._attempt_stop_record(self.rundir, attempt)
        stop = orc._stop_attribution(
            self.rundir, {"failed_jobs": []}, attempt, None, receipt)
        self.assertEqual(stop["source"], "mcp_eof")
        orc.consume_attempt_control(self.rundir, attempt)
        orc._atomic_control_json(self.rundir, {
            "action": "pause", "attempt": None, "source": "operator_interrupt",
            "interrupt": {"reason": "user asked"}})
        stop = orc._stop_attribution(
            self.rundir, {"failed_jobs": []}, attempt, None, {})
        self.assertEqual(stop["source"], "operator_interrupt")
        self.assertEqual(stop["reason"], "user asked")
        binding = orc._control_binding(
            orc._control_record(self.rundir), orc._read_run_stop(self.rundir))
        cleared, _current = orc._clear_run_control_if_unchanged(
            self.rundir, binding)
        self.assertTrue(cleared)
        stop = orc._stop_attribution(
            self.rundir, {"failed_jobs": []}, attempt,
            "implementer ran beyond configured 60s", {})
        self.assertEqual(stop["source"], "execution_deadline")
        state = {"failed_jobs": [{
            "id": "job-provider", "attempt": attempt,
            "failure_class": "rate_limited",
            "error": "provider returned 429",
            "execution": {"returncode": 1}}]}
        stop = orc._stop_attribution(self.rundir, state, attempt, "failed", {})
        self.assertEqual(stop["source"], "provider_error")
        self.assertEqual(stop["job_id"], "job-provider")
        self.assertEqual(stop["returncode"], 1)
        # A previous attempt's failure can never label the current attempt.
        state = {
            "failed_jobs": [{
                "id": "job-old", "attempt": "attempt-old",
                "failure_class": "rate_limited",
                "error": "old provider limit"}],
            "active_job": {"id": "job-current", "attempt": attempt}}
        stop = orc._stop_attribution(
            self.rundir, state, attempt, "current deterministic failure", {})
        self.assertEqual(stop["source"], "unattributed_exit")
        self.assertEqual(stop["job_id"], "job-current")
        self.assertIsNone(stop["failure_class"])
        stop = orc._stop_attribution(
            self.rundir, {"failed_jobs": [],
                          "active_job": {"id": "job-bare",
                                         "attempt": attempt}}, attempt,
            "worker exited with status 1", {})
        self.assertEqual(stop["source"], "unattributed_exit")


if __name__ == "__main__":
    unittest.main()
