"""v1.3.1: long-running OpenCode worker activity stays advisory and current."""
from __future__ import annotations

import json
import os
import time
import unittest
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
        self.write_events(job_dir, {
            "type": "reasoning", "sessionID": "ses-other",
            "timestamp": int(time.time() * 1000),
            "part": {"type": "reasoning"}})
        snapshot = orc.stage_snapshot(self.rundir, self.state)
        self.assertEqual(snapshot["worker_stream_session_status"], "mismatched")
        self.assertIsNone(snapshot["worker_stream_age_seconds"])
        self.assertEqual(snapshot["worker_stream_timestamp_status"],
                         "session_mismatch")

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
        control.unlink()
        stop = orc._stop_attribution(
            self.rundir, {"failed_jobs": []}, attempt,
            "implementer ran beyond configured 60s", {})
        self.assertEqual(stop["source"], "execution_deadline")
        state = {"failed_jobs": [{
            "id": "job-provider", "failure_class": "rate_limited",
            "error": "provider returned 429",
            "execution": {"returncode": 1}}]}
        stop = orc._stop_attribution(self.rundir, state, attempt, "failed", {})
        self.assertEqual(stop["source"], "provider_error")
        self.assertEqual(stop["job_id"], "job-provider")
        self.assertEqual(stop["returncode"], 1)
        stop = orc._stop_attribution(
            self.rundir, {"failed_jobs": [],
                          "active_job": {"id": "job-bare"}}, attempt,
            "worker exited with status 1", {})
        self.assertEqual(stop["source"], "unattributed_exit")


if __name__ == "__main__":
    unittest.main()
