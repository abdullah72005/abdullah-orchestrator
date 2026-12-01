"""Live stage progress: attempt identity, read-only observation and transport.

Deterministic; no paid model calls.  Real installed clients are checked
separately (see docs/validation.md).
"""
from __future__ import annotations

import contextlib
import io
import json
from contextlib import contextmanager
import os
from pathlib import Path
import queue
import re
import select
import shutil
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

import test_interactive_recovery as recovery
from test_interactive_recovery import _install_fake_clis, _wait_for
from test_orchestrator import SRC, dead_process_identity, orc


def _records(run_dir):
    return [json.loads(line) for line in
            (Path(run_dir) / orc.JOURNAL_FILE).read_text().splitlines() if line.strip()]


def _append(run_dir, record):
    with (Path(run_dir) / orc.JOURNAL_FILE).open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record) + "\n")


def _identity(pid=None):
    pid = pid or os.getpid()
    stat = orc.process_stat(pid)
    return {"boot_id": orc._boot_identity(), "owner_pid": pid,
            "owner_pid_start": stat["starttime"]}


def _check_identity(pid=None):
    """A live check process identity in the shape persisted by active_check."""
    pid = pid or os.getpid()
    stat = orc.process_stat(pid)
    return {"pid": pid, "pid_start": stat["starttime"]}


class ProgressFixture(unittest.TestCase):
    """A real start_run state with a fake CLI on PATH."""

    def setUp(self):
        recovery.ControlTests.setUp(self)
        self.runs = self.root / "progress-runs"
        self.fakebin = _install_fake_clis(self.root)
        self.env = {"PATH": str(self.fakebin) + ":" + os.environ["PATH"],
                    "FAKE_HISTORY": str(self.root / "progress-history"),
                    "OPENAI_API_KEY": ""}
        self._state_patch = patch.object(orc, "DEFAULT_STATE", self.runs)
        self._state_patch.start()
        self.addCleanup(self._state_patch.stop)
        self._env_patch = patch.dict(os.environ, self.env)
        self._env_patch.start()
        self.addCleanup(self._env_patch.stop)
        started = orc.start_run(project=str(self.project), goal="Show live progress",
                                host="codex", skip_doctor=True, interactive=True)
        self.run_id = started["run_id"]
        self.folder = self.runs / self.run_id

    def stage(self, **kwargs):
        with patch.object(orc, "DEFAULT_STATE", self.runs), \
                patch.dict(os.environ, self.env):
            return orc.stage_run(self.run_id, **kwargs)

    def snapshot(self):
        with patch.object(orc, "DEFAULT_STATE", self.runs), \
                patch.dict(os.environ, self.env):
            return orc.stage_progress(self.run_id)

    def synthetic_start(self, **overrides):
        record = {"event": "stage_start", "stage": "implement", "role": "architect",
                  "agent_label": "Architect", "task": "Implement batch 1",
                  "expected": "Structured workflow result", "started_at": "now",
                  "started_at_offset": 0, "batch": {"label": "Batch 1/1", "index": 0,
                                                   "total": 1},
                  "attempt": "synthetic0001",
                  "monotonic_started": round(time.monotonic(), 3),
                  "route": {"provider": "codex", "model": "gpt-5.1", "effort": "high",
                            "effective": {"model": "gpt-5.1", "effort": "high"},
                            "billing": "subscription"}}
        record.update(_identity())
        record.update(overrides)
        _append(self.folder, record)
        return record


class AttemptIdentityTests(ProgressFixture):
    def test_phase_transition_keeps_one_matching_attempt(self):
        result = self.stage()
        self.assertEqual(result["stage"], "plan")
        records = _records(self.folder)
        starts = [row for row in records if row.get("event") == "stage_start"]
        ends = [row for row in records if row.get("event") == "stage_end"]
        self.assertEqual(len(starts), 1)
        self.assertEqual(len(ends), 1)
        self.assertTrue(starts[0]["attempt"])
        self.assertEqual(starts[0]["attempt"], ends[0]["attempt"])
        self.assertTrue(starts[0]["boot_id"])
        snapshot = self.snapshot()
        self.assertTrue(snapshot["available"])
        self.assertEqual(snapshot["attempt_id"], starts[0]["attempt"])
        self.assertEqual(snapshot["ownership"], "complete")
        self.assertFalse(snapshot["active"])
        self.assertEqual(snapshot["elapsed_source"], "recorded")
        self.assertEqual(snapshot["elapsed_seconds"], ends[0]["elapsed_seconds"])
        self.assertEqual(snapshot["stage"], "plan")
        self.assertEqual(snapshot["phase"], "implement")
        self.assertIsNotNone(snapshot["next_action"])
        status = orc.status_run(self.run_id)
        self.assertEqual(status["stage_progress"]["attempt_id"], starts[0]["attempt"])

    def test_legacy_rows_without_attempt_identity_stay_readable(self):
        _append(self.folder, {"event": "stage_start", "stage": "plan",
                              "role": "architect", "agent_label": "Architect",
                              "task": "Legacy plan", "started_at": "then"})
        _append(self.folder, {"event": "stage_end", "stage": "plan",
                              "elapsed_seconds": 4.0, "outcome": "complete",
                              "next_action": "orchestrator_stage"})
        snapshot = self.snapshot()
        self.assertTrue(snapshot["available"])
        self.assertIsNone(snapshot["attempt_id"])
        self.assertEqual(snapshot["ownership"], "complete")
        self.assertEqual(snapshot["elapsed_seconds"], 4.0)
        self.assertEqual(snapshot["task"], "Legacy plan")

    def test_quiet_live_attempt_ticks_then_stops_at_recorded_elapsed(self):
        self.synthetic_start(monotonic_started=round(time.monotonic() - 3.0, 3))
        first = self.snapshot()
        self.assertTrue(first["active"], first)
        self.assertEqual(first["elapsed_source"], "live")
        self.assertGreaterEqual(first["elapsed_seconds"], 2.9)
        self.assertTrue(first["activity"])
        time.sleep(0.25)
        second = self.snapshot()
        self.assertGreater(second["elapsed_seconds"], first["elapsed_seconds"])
        _append(self.folder, {"event": "stage_end", "stage": "implement",
                              "attempt": "synthetic0001", "elapsed_seconds": 7.5,
                              "outcome": "complete", "next_action": "orchestrator_stage"})
        ended = self.snapshot()
        self.assertFalse(ended["active"])
        self.assertEqual(ended["elapsed_source"], "recorded")
        self.assertEqual(ended["elapsed_seconds"], 7.5)

    def test_foreign_boot_and_pid_reuse_never_look_active(self):
        self.synthetic_start(boot_id="another-boot", monotonic_started=1.0)
        stale = self.snapshot()
        self.assertFalse(stale["active"])
        self.assertEqual(stale["ownership"], "stale")
        self.assertIsNone(stale["elapsed_seconds"])
        self.assertIn("no longer running", stale["activity"])
        _append(self.folder, {"event": "stage_end", "stage": "implement",
                              "attempt": "synthetic0001", "outcome": "complete"})
        self.synthetic_start(attempt="synthetic0002", owner_pid_start="1",
                             monotonic_started=round(time.monotonic() - 1, 3))
        reused = self.snapshot()
        self.assertFalse(reused["active"])
        self.assertEqual(reused["ownership"], "stale")
        self.assertIsNone(reused["elapsed_seconds"])
        _append(self.folder, {"event": "stage_end", "attempt": "synthetic0002",
                              "outcome": "complete"})
        self.synthetic_start(attempt="synthetic0003", owner_pid_start=None,
                             monotonic_started=round(time.monotonic() - 1, 3))
        unproven = self.snapshot()
        self.assertFalse(unproven["active"])
        self.assertEqual(unproven["ownership"], "unknown")
        self.assertIn("could not be proven", unproven["activity"])

    def test_paused_run_does_not_tick(self):
        self.synthetic_start(monotonic_started=round(time.monotonic() - 5, 3))
        state = json.loads((self.folder / "state.json").read_text())
        state["status"] = "paused"
        state["pause_reason"] = "operator paused"
        (self.folder / "state.json").write_text(json.dumps(state))
        snapshot = self.snapshot()
        self.assertFalse(snapshot["active"])
        self.assertIsNone(snapshot["elapsed_seconds"])
        self.assertIn("paused", snapshot["activity"])

    def test_observer_read_is_side_effect_free(self):
        self.stage()
        before = {path: path.read_bytes() for path in self.folder.iterdir()
                  if path.is_file()}
        before_stat = {path: path.stat().st_mtime_ns for path in self.folder.iterdir()
                       if path.is_file()}
        for _ in range(3):
            self.snapshot()
            orc.status_run(self.run_id)
        after = {path: path.read_bytes() for path in self.folder.iterdir()
                 if path.is_file()}
        after_stat = {path: path.stat().st_mtime_ns for path in self.folder.iterdir()
                      if path.is_file()}
        self.assertEqual(before, after)
        self.assertEqual(before_stat, after_stat)

    def test_unexpected_failure_keeps_no_partial_save_and_records_error(self):
        before = (self.folder / "state.json").read_bytes()
        with patch.object(orc, "advance", side_effect=TypeError("boom")):
            with self.assertRaises(TypeError):
                self.stage()
        self.assertEqual((self.folder / "state.json").read_bytes(), before)
        ends = [row for row in _records(self.folder) if row.get("event") == "stage_end"]
        self.assertTrue(ends)
        self.assertEqual(ends[-1]["outcome"], "error")
        self.assertIn("TypeError", ends[-1]["error"])
        snapshot = self.snapshot()
        self.assertFalse(snapshot["active"])
        self.assertEqual(snapshot["outcome"], "error")

    @staticmethod
    @contextmanager
    def failing_activity_journal():
        original = orc.journal_event

        def journal(run_dir, state, event, **fields):
            if event == "stage_activity":
                raise OSError("injected advisory activity failure")
            return original(run_dir, state, event, **fields)

        with patch.object(orc, "journal_event", side_effect=journal):
            yield

    def test_activity_write_failure_during_admission_and_worker_does_not_abort(self):
        with patch.object(orc, "DEFAULT_STATE", self.runs), \
                patch.dict(os.environ, self.env), \
                self.failing_activity_journal():
            result = orc.stage_run(self.run_id)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["stage"], "plan")
        self.assertEqual(result["phase"], "implement")
        self.assertIsNone(orc._current_attempt())
        records = _records(self.folder)
        starts = [row for row in records if row.get("event") == "stage_start"]
        ends = [row for row in records if row.get("event") == "stage_end"]
        self.assertEqual(starts[-1]["attempt"], ends[-1]["attempt"])
        self.assertEqual(ends[-1]["outcome"], "complete")
        self.assertTrue(ends[-1]["elapsed_seconds"] > 0)
        snapshot = self.snapshot()
        self.assertFalse(snapshot["active"])
        self.assertEqual(snapshot["ownership"], "complete")
        self.assertIn("stage finished", snapshot["activity"])

    def test_activity_write_failure_during_verification_preserves_evidence(self):
        self.stage()  # plan
        self.stage()  # implement
        self.assertIn("# implemented", (self.project / "app.py").read_text())
        with patch.object(orc, "DEFAULT_STATE", self.runs), \
                patch.dict(os.environ, self.env), \
                self.failing_activity_journal():
            result = orc.stage_run(self.run_id)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["stage"], "verify")
        self.assertTrue(result["report"]["passed"])
        self.assertIsNone(orc._current_attempt())
        state = json.loads((self.folder / "state.json").read_text())
        self.assertTrue(state["verification"]["passed"])
        self.assertIn("# implemented", (self.project / "app.py").read_text())
        ends = [row for row in _records(self.folder) if row.get("event") == "stage_end"]
        self.assertEqual(ends[-1]["outcome"], "complete")

    def test_task_metadata_is_bounded_and_terminal_safe(self):
        hostile = ("Implement \x1b[31mred\x1b[0m\nsecond\ttab"
                   "\x9b31mC1\x9d" + "x" * 400)
        self.synthetic_start(task=hostile, expected="ok\nAlso bad \x07" + "y" * 400)
        snapshot = self.snapshot()
        for value in (snapshot["task"], snapshot["expected"]):
            self.assertNotIn("\x1b", value)
            self.assertNotIn("\n", value)
            self.assertNotIn("\t", value)
            self.assertFalse(any(127 <= ord(char) <= 159 for char in value))
            self.assertLessEqual(len(value), 200)
        self.assertNotIn("\x1b", snapshot["activity"])

    def test_verification_task_never_embeds_check_argv(self):
        state = json.loads((self.folder / "state.json").read_text())
        state["phase"] = "verify"
        state["plan"] = {"batches": [{"title": "b", "goal": "g",
                                      "checks": [["echo", "SECRET-CHECK-ARGV"]]}]}
        (self.folder / "state.json").write_text(json.dumps(state))
        raw = ('Run supervisor verification: [["echo", '
               '"TEST-ONLY-ARGV-MARKER"]]')
        _append(self.folder, {"event": "stage_start", "stage": "verify",
                              "role": None, "agent_label": "Supervisor",
                              "task": raw,
                              "attempt": "synthetic-verify",
                              "monotonic_started": round(time.monotonic(), 3),
                              **_identity()})
        snapshot = self.snapshot()
        self.assertEqual(snapshot["task"], orc._VERIFICATION_TASK)
        self.assertNotIn("TEST-ONLY-ARGV-MARKER", snapshot["task"])
        # The upcoming stage preview must be safe even when the phase is verify.
        self.assertEqual(snapshot["next"]["task"], orc._VERIFICATION_TASK)
        self.assertNotIn("SECRET-CHECK-ARGV", json.dumps(snapshot["next"]))

    def test_activity_never_inherits_a_previous_attempt(self):
        _append(self.folder, {"event": "stage_start", "stage": "verify",
                              "attempt": "old-attempt",
                              "monotonic_started": round(time.monotonic() - 20, 3),
                              **_identity()})
        _append(self.folder, {"event": "stage_activity",
                              "activity": "verification_complete",
                              "attempt": "old-attempt"})
        _append(self.folder, {"event": "stage_end", "stage": "verify",
                              "attempt": "old-attempt", "outcome": "complete",
                              "elapsed_seconds": 3.0})
        self.synthetic_start()
        self.assertEqual(self.snapshot()["activity"], "preparing the stage")

    def test_worker_stream_activity_is_bounded_and_content_free(self):
        job_dir = self.folder / "jobs" / "job-1"
        job_dir.mkdir(parents=True)
        payload = "\n".join([
            '{"type":"unknown","part":{"text":"private reasoning"}}',
            '{"type":"tool","part":{"input":"SECRET ARG"}}',
            '{"type":"tool","part":{"input":"' + "z" * 40000 + '"}}',
            '{"type":"step_start","part":{}}',
            "not-json",
        ])
        (job_dir / "events.log").write_text(payload)
        job = {"path": str(job_dir), "route": {"provider": "opencode"}}
        label = orc._worker_stream_activity(self.folder, job)
        self.assertEqual(label, "worker step running")
        self.assertNotIn("SECRET", label)
        (job_dir / "events.log").write_text('{"type":"unknown"}\nnot json\n')
        self.assertIsNone(orc._worker_stream_activity(self.folder, job))

    def test_malformed_structured_worker_records_are_ignored(self):
        job_dir = self.folder / "jobs" / "job-1"
        job_dir.mkdir(parents=True)
        (job_dir / "events.log").write_text(
            '{"type":{"unexpected":true}}\n'
            '{"type":["tool"]}\n'
            '{"type":null}\n'
            '{"type":"tool","part":{"input":"SECRET"}}\n')
        job = {"path": str(job_dir), "route": {"provider": "opencode"}}
        self.assertEqual(orc._worker_stream_activity(self.folder, job),
                         "worker using a tool")

    def test_plain_worker_providers_are_never_parsed(self):
        job_dir = self.folder / "jobs" / "job-1"
        job_dir.mkdir(parents=True)
        (job_dir / "events.log").write_text('{"type":"tool"}\n')
        for provider in ("codex", "claude"):
            job = {"path": str(job_dir), "route": {"provider": provider}}
            self.assertIsNone(orc._worker_stream_activity(self.folder, job))

    def test_worker_stream_outside_the_jobs_dir_is_not_read(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "events.log").write_text('{"type":"tool"}\n')
        job = {"path": str(outside), "route": {"provider": "opencode"}}
        self.assertIsNone(orc._worker_stream_activity(self.folder, job))

    def test_full_journal_reads_preserve_rows_after_large_newer_records(self):
        first = {"event": "run_created", "attempt": "old"}
        _append(self.folder, first)
        huge = {"event": "stage_start", "stage": "implement", "attempt": "huge",
                "payload": "x" * (200 * 1024)}
        with (self.folder / orc.JOURNAL_FILE).open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(huge) + "\n")
        _append(self.folder, {"event": "stage_end", "attempt": "last"})
        tail = orc.journal_tail(self.folder, 50)
        self.assertEqual(tail[-1]["attempt"], "last")
        self.assertIn("old", [row.get("attempt") for row in tail])
        bounded = orc.journal_tail_bounded(self.folder, 50, tail_bytes=64 * 1024)
        self.assertEqual(bounded[-1]["attempt"], "last")
        self.assertNotIn("old", [row.get("attempt") for row in bounded])

    def test_bounded_tail_never_reads_past_its_window(self):
        path = self.folder / "tail.bin"
        path.write_bytes(b"a" * 5000 + b"\n" + b"b" * 5000)
        data = orc._read_tail_bytes(path, 1024)
        self.assertLessEqual(len(data), 1024)
        self.assertFalse(data.startswith(b"a"), data[:20])

    def test_missing_worker_stream_keeps_waiting_activity(self):
        self.synthetic_start()
        snapshot = self.snapshot()
        self.assertEqual(snapshot["activity"], "preparing the stage")


class ProgressMessageTests(unittest.TestCase):
    def test_message_is_bounded_and_hides_control_bytes(self):
        snapshot = {"agent_label": "Implementer", "stage": "implement",
                    "batch": {"label": "Batch 1/2"}, "model": "gpt-5.1", "effort": "high",
                    "activity": "worker running\x1b[2J\n" + "x" * 500,
                    "elapsed_seconds": 3.0, "outcome": None}
        message = orc.stage_progress_message(snapshot)
        self.assertNotIn("\x1b", message)
        self.assertNotIn("\n", message)
        self.assertLessEqual(len(message), 240)
        self.assertIn("3s", message)

    def test_blocked_reviewer_keeps_actor_next_action_and_elapsed(self):
        snapshot = {
            "agent_label": "Reviewer", "stage": "review", "model": "deepseek",
            "effort": "high", "activity": "reviewing the candidate",
            "elapsed_seconds": 42.0, "elapsed_source": "live",
            "next_action": "orchestrator_resume",
            "launch": {"state": "blocked", "actor_label": "operator",
                       "blocked_by": {"code": "transport_too_large"},
                       "statement": ("zero launches · worker not started · blocked by "
                                     "transport_too_large · "
                                     + "mandatory handoff context is very large " * 8)},
            "milestone": "review packet prepared " * 10,
            "heartbeat": "no new progress for 90s",
        }
        message = orc.stage_progress_message(snapshot)
        self.assertLessEqual(len(message), 240)
        self.assertIn("42s", message)
        self.assertIn("actor: operator", message)
        self.assertIn("next: orchestrator_resume", message)
        self.assertIn("blocked", message)
        self.assertIn("transport_too_large", message)
        self.assertIn("mandatory handoff context", message)
        snapshot.update({"available": True, "next_action": "orchestrator_resume",
                         "attempt_id": "blocked-attempt"})
        lines = orc._viewer_lines({"id": "run", "status": "blocked",
                                   "phase": "review"}, snapshot)
        viewer = "\n".join(lines)
        self.assertIn("transport_too_large", viewer)
        self.assertIn("actor: operator", viewer)
        self.assertIn("next: orchestrator_resume", viewer)

    def test_token_validation_rejects_booleans_and_objects(self):
        self.assertTrue(orc._valid_progress_token(1))
        self.assertTrue(orc._valid_progress_token("abc"))
        self.assertFalse(orc._valid_progress_token(True))
        self.assertFalse(orc._valid_progress_token(False))
        self.assertFalse(orc._valid_progress_token(None))
        self.assertFalse(orc._valid_progress_token({"a": 1}))
        self.assertFalse(orc._valid_progress_token("   "))


class ProgressEmitterTests(unittest.TestCase):
    def _snapshot(self, *, attempt="attempt-A", active=True, ownership="active",
                  elapsed=1.0, source="live", outcome=None):
        return {"available": True, "active": active, "ownership": ownership,
                "attempt_id": attempt, "elapsed_seconds": elapsed,
                "elapsed_source": source, "outcome": outcome, "stage": "implement",
                "agent_label": "Implementer", "batch": {"label": "Batch 1/1"},
                "model": "gpt-5.1", "effort": "high", "activity": "worker running"}

    def test_updates_are_ordered_and_bounded(self):
        sent = []
        stop = threading.Event()
        reads = {"count": 0}

        def reader(_run_id):
            reads["count"] += 1
            value = self._snapshot()
            value["elapsed_seconds"] = round(time.monotonic() % 100, 1)
            # Lifecycle changes are immediate; elapsed-only ticks coalesce.
            value["activity"] = f"worker running step {reads['count']}"
            return value

        def send(token, sequence, message):
            sent.append((token, sequence, message))
            if sequence >= 2:
                stop.set()
            return True

        orc._emit_stage_progress(send, 7, "run", {"attempt": "attempt-A"}, stop,
                                 snapshot_reader=reader, interval=0.05)
        self.assertGreaterEqual(len(sent), 2)
        self.assertEqual([row[1] for row in sent], list(range(1, len(sent) + 1)))
        self.assertTrue(all(row[0] == 7 for row in sent))
        self.assertTrue(all(len(row[2]) <= 240 for row in sent))

    def test_other_attempt_is_never_reported(self):
        sent = []
        stop = threading.Event()
        threading.Timer(0.3, stop.set).start()
        orc._emit_stage_progress(
            lambda *row: sent.append(row), 1, "run", {"attempt": "attempt-A"}, stop,
            snapshot_reader=lambda _run_id: self._snapshot(attempt="attempt-B"),
            interval=0.05)
        self.assertEqual(sent, [])

    def test_no_admission_means_no_updates(self):
        sent = []
        stop = threading.Event()
        threading.Timer(0.3, stop.set).start()
        orc._emit_stage_progress(
            lambda *row: sent.append(row), 1, "run", {}, stop,
            snapshot_reader=lambda _run_id: self._snapshot(), interval=0.05,
            admission_timeout=1.0)
        self.assertEqual(sent, [])

    def test_unavailable_snapshot_is_not_reported(self):
        sent = []
        stop = threading.Event()
        threading.Timer(0.3, stop.set).start()
        orc._emit_stage_progress(
            lambda *row: sent.append(row), 1, "run", {"attempt": "attempt-A"}, stop,
            snapshot_reader=lambda _run_id: {"available": False}, interval=0.05)
        self.assertEqual(sent, [])

    def test_completion_sends_one_final_update(self):
        sent = []
        orc._emit_stage_progress(
            lambda *row: sent.append(row), "tok", "run", {"attempt": "attempt-A"},
            threading.Event(),
            snapshot_reader=lambda _run_id: self._snapshot(
                active=False, ownership="complete", elapsed=2.5,
                source="recorded", outcome="complete"),
            interval=0.05)
        self.assertEqual(len(sent), 1)
        self.assertIn("complete", sent[0][2])


class ProgressSinkTests(unittest.TestCase):
    def test_send_is_dropped_after_close(self):
        stream = io.StringIO()
        send, close = orc._progress_sink(stream, threading.Lock())
        self.assertTrue(send("tok", 1, "first"))
        close()
        self.assertFalse(send("tok", 2, "second"))
        self.assertIn("first", stream.getvalue())
        self.assertNotIn("second", stream.getvalue())

    def test_close_does_not_wait_for_a_stalled_notification_write(self):
        released = threading.Event()
        entered = threading.Event()

        class BlockingStream:
            def __init__(self):
                self.writes = []

            def write(self, text):
                entered.set()
                released.wait(5)
                self.writes.append(text)

            def flush(self):
                pass

        stream = BlockingStream()
        send, close = orc._progress_sink(stream, threading.Lock())
        sender = threading.Thread(target=send, args=("tok", 1, "in flight"))
        sender.start()
        self.assertTrue(entered.wait(5))
        started = time.monotonic()
        close()
        self.assertLess(time.monotonic() - started, 0.2,
                        "close blocked on the stalled write")
        self.assertTrue(sender.is_alive())
        self.assertFalse(send("tok", 2, "late"))
        released.set()
        sender.join(5)
        self.assertEqual(len(stream.writes), 1)

    def test_sender_waiting_on_the_output_lock_is_dropped_after_close(self):
        stream = io.StringIO()
        lock = threading.Lock()
        send, close = orc._progress_sink(stream, lock)
        lock.acquire()  # hold the shared serialization a response would use
        result = {}
        sender = threading.Thread(
            target=lambda: result.setdefault("value", send("tok", 1, "queued")))
        sender.start()
        time.sleep(0.1)
        close()
        lock.release()
        sender.join(5)
        self.assertIs(result.get("value"), False)
        self.assertEqual(stream.getvalue(), "")


class _LineInput:
    """Blocking line source for an in-process mcp_serve call."""

    def __init__(self):
        self.items = queue.Queue()

    def push(self, request):
        self.items.put(json.dumps(request) + "\n")

    def close(self):
        self.items.put(None)

    def __iter__(self):
        while True:
            item = self.items.get()
            if item is None:
                return
            yield item


class _LineOutput:
    def __init__(self):
        self.items = queue.Queue()

    def write(self, text):
        self.items.put(text)

    def flush(self):
        pass

    def messages(self, timeout=5.0, count=None):
        collected = []
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                text = self.items.get(timeout=0.05)
            except queue.Empty:
                if count is not None and len(collected) >= count:
                    break
                continue
            for line in text.splitlines():
                if line.strip():
                    collected.append(json.loads(line))
            if count is not None and len(collected) >= count:
                break
        return collected

    def quiet(self, seconds=0.4):
        try:
            text = self.items.get(timeout=seconds)
        except queue.Empty:
            return True
        return not text.strip()


class McpAdmissionBindingTests(unittest.TestCase):
    def _snapshot(self, attempt="attempt-A", *, active=True):
        return {"available": True, "active": active, "ownership": "active",
                "attempt_id": attempt, "elapsed_seconds": 1.0,
                "elapsed_source": "live", "outcome": None, "stage": "implement",
                "agent_label": "Implementer", "batch": {"label": "Batch 1/1"},
                "model": "gpt-5.1", "effort": "high", "activity": "worker running"}

    def test_only_the_admitted_attempt_reports_and_the_refused_call_is_silent(self):
        admitted = threading.Event()
        release = threading.Event()

        def tool(name, arguments, on_admit=None):
            if arguments["run_id"] == "won":
                on_admit({"attempt": "attempt-A"})
                admitted.set()
                release.wait(10)
                return {"ok": True}
            raise RuntimeError("Another supervisor owns this run")

        instream, outstream = _LineInput(), _LineOutput()
        thread = threading.Thread(target=orc.mcp_serve,
                                  args=(instream, outstream), daemon=True)
        with patch.object(orc, "_mcp_tool_call", side_effect=tool), \
                patch.object(orc, "stage_progress",
                             side_effect=lambda _run: self._snapshot()):
            thread.start()
            try:
                instream.push({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                               "params": {"name": "orchestrator_stage",
                                          "arguments": {"run_id": "won"},
                                          "_meta": {"progressToken": "t1"}}})
                self.assertTrue(admitted.wait(5), "admission was not reported")
                instream.push({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                               "params": {"name": "orchestrator_stage",
                                          "arguments": {"run_id": "refused"},
                                          "_meta": {"progressToken": "t2"}}})
                collected = []

                def until(request_id, timeout=5.0):
                    end = time.monotonic() + timeout
                    while time.monotonic() < end:
                        for message in outstream.messages(timeout=0.2, count=None):
                            collected.append(message)
                            if message.get("id") == request_id:
                                return message
                    raise AssertionError("no response for %r" % (request_id,))

                # Progress updates are consumed even when a batch also carries
                # the refused call's response.
                backlog = []

                def next_message(timeout=5.0):
                    if backlog:
                        return backlog.pop(0)
                    end = time.monotonic() + timeout
                    while time.monotonic() < end:
                        batch = outstream.messages(timeout=0.2, count=None)
                        if batch:
                            collected.extend(batch)
                            backlog.extend(batch)
                            return backlog.pop(0)
                    raise AssertionError("no MCP message arrived")

                refused = None
                saw_progress = False
                end = time.monotonic() + 5
                while time.monotonic() < end and not saw_progress:
                    message = next_message(1.0)
                    if message.get("method") == "notifications/progress":
                        saw_progress = True
                        self.assertEqual(message["params"]["progressToken"], "t1")
                    elif message.get("id") == 2:
                        refused = message
                    elif message.get("id") == 1:
                        raise AssertionError("stage finished before any update")
                self.assertTrue(saw_progress, "the admitted call produced no update")
                while refused is None:
                    message = next_message(1.0)
                    if message.get("id") == 2:
                        refused = message
                self.assertTrue(refused["result"]["isError"])
                release.set()
                final = until(1)
                self.assertEqual(final.get("id"), 1)
                tokens = [row["params"].get("progressToken")
                          for row in collected
                          if row.get("method") == "notifications/progress"]
                self.assertNotIn("t2", tokens)
                self.assertTrue(outstream.quiet(0.4))
            finally:
                instream.close()
                thread.join(timeout=10)
        self.assertFalse(thread.is_alive())

    def test_read_held_past_the_reply_is_dropped(self):
        read_entered = threading.Event()
        allow_read = threading.Event()

        def tool(name, arguments, on_admit=None):
            on_admit({"attempt": "attempt-A"})
            read_entered.wait(5)
            return {"ok": True}

        def reader(_run_id):
            read_entered.set()
            allow_read.wait(10)
            return self._snapshot()

        instream, outstream = _LineInput(), _LineOutput()
        thread = threading.Thread(target=orc.mcp_serve,
                                  args=(instream, outstream), daemon=True)
        with patch.object(orc, "_mcp_tool_call", side_effect=tool), \
                patch.object(orc, "stage_progress", side_effect=reader):
            thread.start()
            try:
                instream.push({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                               "params": {"name": "orchestrator_stage",
                                          "arguments": {"run_id": "run"},
                                          "_meta": {"progressToken": 9}}})
                self.assertTrue(read_entered.wait(5))
                messages = outstream.messages(timeout=5, count=1)
                self.assertEqual(messages[0].get("id"), 1)
                allow_read.set()
                self.assertTrue(outstream.quiet(0.6),
                                "progress was sent after the final response")
            finally:
                instream.close()
                thread.join(timeout=10)

    def test_cancellation_starts_containment_while_a_progress_write_is_stalled(self):
        interrupted = threading.Event()
        allow_tool_end = threading.Event()

        def tool(name, arguments, on_admit=None):
            on_admit({"attempt": "attempt-A"})
            allow_tool_end.wait(10)
            return {"ok": True}

        class GatedOutput(_LineOutput):
            def __init__(self):
                super().__init__()
                self.gate = threading.Event()
                self.entered = threading.Event()

            def write(self, text):
                self.entered.set()
                self.gate.wait(10)
                super().write(text)

        instream, outstream = _LineInput(), GatedOutput()
        thread = threading.Thread(target=orc.mcp_serve,
                                  args=(instream, outstream), daemon=True)
        with patch.object(orc, "_mcp_tool_call", side_effect=tool), \
                patch.object(orc, "stage_progress",
                             side_effect=lambda _run: self._snapshot()), \
                patch.object(orc, "interrupt_run",
                             side_effect=lambda *args, **kwargs: interrupted.set()):
            thread.start()
            try:
                instream.push({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                               "params": {"name": "orchestrator_stage",
                                          "arguments": {"run_id": "run"},
                                          "_meta": {"progressToken": "tok"}}})
                self.assertTrue(outstream.entered.wait(5),
                                "progress write never started")
                instream.push({"jsonrpc": "2.0", "method": "notifications/cancelled",
                               "params": {"requestId": 1, "reason": "user stop"}})
                self.assertTrue(interrupted.wait(2),
                                "containment waited for stalled output")
            finally:
                allow_tool_end.set()
                outstream.gate.set()
                instream.close()
                thread.join(timeout=10)
        self.assertFalse(thread.is_alive())

    def test_eof_starts_emergency_stop_while_a_progress_write_is_stalled(self):
        stopped = threading.Event()
        allow_tool_end = threading.Event()

        def tool(name, arguments, on_admit=None):
            on_admit({"attempt": "attempt-A"})
            allow_tool_end.wait(10)
            return {"ok": True}

        class GatedOutput(_LineOutput):
            def __init__(self):
                super().__init__()
                self.gate = threading.Event()
                self.entered = threading.Event()

            def write(self, text):
                self.entered.set()
                self.gate.wait(10)
                super().write(text)

        instream, outstream = _LineInput(), GatedOutput()
        thread = threading.Thread(target=orc.mcp_serve,
                                  args=(instream, outstream), daemon=True)
        with patch.object(orc, "_mcp_tool_call", side_effect=tool), \
                patch.object(orc, "stage_progress",
                             side_effect=lambda _run: self._snapshot()), \
                patch.object(orc, "_emergency_stop",
                             side_effect=lambda _run: stopped.set()):
            thread.start()
            try:
                instream.push({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                               "params": {"name": "orchestrator_stage",
                                          "arguments": {"run_id": "run"},
                                          "_meta": {"progressToken": 3}}})
                self.assertTrue(outstream.entered.wait(5))
                instream.close()  # host EOF
                self.assertTrue(stopped.wait(2),
                                "teardown waited for stalled output")
            finally:
                allow_tool_end.set()
                outstream.gate.set()
                thread.join(timeout=10)
        self.assertFalse(thread.is_alive())

    def test_malformed_meta_or_invalid_token_disables_progress(self):
        seen = {}

        def tool(name, arguments, on_admit=None):
            seen["on_admit"] = on_admit
            return {"ok": True}

        for meta in ({"progressToken": True}, {"progressToken": {"nested": 1}},
                     ["not", "an", "object"]):
            instream, outstream = _LineInput(), _LineOutput()
            thread = threading.Thread(target=orc.mcp_serve,
                                      args=(instream, outstream), daemon=True)
            with patch.object(orc, "_mcp_tool_call", side_effect=tool), \
                    patch.object(orc, "stage_progress",
                                 side_effect=lambda _run: self._snapshot()):
                thread.start()
                try:
                    instream.push({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": "orchestrator_stage",
                                              "arguments": {"run_id": "run"},
                                              "_meta": meta}})
                    messages = outstream.messages(timeout=5, count=1)
                    self.assertEqual(messages[0].get("id"), 1)
                    self.assertTrue(outstream.quiet(0.3),
                                    "progress was emitted for %r" % (meta,))
                finally:
                    instream.close()
                    thread.join(timeout=10)


class McpProgressTransportTests(ProgressFixture):
    def _server(self, token=None, run_id=None, name="orchestrator_stage"):
        params = {"name": name, "arguments": {"run_id": run_id or self.run_id}}
        if token is not None:
            params["_meta"] = {"progressToken": token}
        return {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": params}

    def _run_server(self, requests, env_extra=None, timeout=90):
        env = os.environ.copy()
        env.update({"PATH": str(self.fakebin) + ":" + env["PATH"],
                    "FAKE_HISTORY": str(self.root / "mcp-progress-history"),
                    "OPENAI_API_KEY": "", "ABDULLAH_STATE_DIR": str(self.runs)})
        env.update(env_extra or {})
        proc = subprocess.Popen([sys.executable, str(SRC), "mcp"],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env=env)
        def cleanup():
            try:
                proc.stdin.close()
            except OSError:
                pass
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            for stream in (proc.stdout, proc.stderr):
                try:
                    stream.close()
                except OSError:
                    pass
        self.addCleanup(cleanup)
        sent = []
        for request in requests:
            proc.stdin.write(json.dumps(request) + "\n")
            proc.stdin.flush()
        return proc, sent

    def _recv(self, proc, timeout=60):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            ready, _, _ = select.select([proc.stdout], [], [], 0.1)
            if ready:
                line = proc.stdout.readline()
                if line:
                    return json.loads(line)
        raise AssertionError("MCP response timeout")

    def test_multiple_updates_arrive_before_the_final_stage_response(self):
        proc, _ = self._run_server([
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
                "name": "orchestrator_stage",
                "arguments": {"run_id": self.run_id}}},
        ], env_extra={"FAKE_SLEEP": "2"})
        self._recv(proc)  # initialize
        self._recv(proc, timeout=90)  # plan stage
        # Implementation is slow, so the progress window is deterministic.
        proc.stdin.write(json.dumps(self._server(token=11)) + "\n")
        proc.stdin.flush()
        progress = []
        final = None
        end = time.monotonic() + 90
        while time.monotonic() < end and final is None:
            message = self._recv(proc, timeout=90)
            if message.get("method") == "notifications/progress":
                progress.append(message["params"])
            else:
                final = message
        self.assertIsNotNone(final, "no final stage response")
        # Elapsed-only ticks coalesce to a 30 s heartbeat; a 2 s stage
        # still emits at least one immediate lifecycle update.
        self.assertGreaterEqual(len(progress), 1, progress)
        sequence = [row["progress"] for row in progress]
        self.assertEqual(sequence, sorted(sequence))
        self.assertEqual(len(set(sequence)), len(sequence))
        self.assertTrue(all(row["progressToken"] == 11 for row in progress))
        self.assertTrue(all("total" not in row for row in progress))
        self.assertTrue(all(row.get("message") for row in progress))
        # No progress may follow the response.
        ready, _, _ = select.select([proc.stdout], [], [], 1.0)
        if ready:
            trailing = proc.stdout.readline()
            self.assertFalse(trailing.strip(), trailing)

    def test_tokenless_and_invalid_tokens_get_no_progress(self):
        proc, _ = self._run_server([
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
                "name": "orchestrator_stage", "arguments": {"run_id": self.run_id}}},
        ], env_extra={"FAKE_SLEEP": "1"})
        self._recv(proc)  # initialize
        self._recv(proc, timeout=90)  # plan
        proc.stdin.write(json.dumps(self._server(token=True)) + "\n")
        proc.stdin.flush()
        message = self._recv(proc, timeout=90)
        self.assertEqual(message.get("id"), 5)
        ready, _, _ = select.select([proc.stdout], [], [], 0.8)
        self.assertFalse(ready, "progress arrived for an invalid token")

    def test_cancellation_stops_progress_before_the_response(self):
        proc, _ = self._run_server([
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
                "name": "orchestrator_stage",
                "arguments": {"run_id": self.run_id}}},
        ], env_extra={"FAKE_SLEEP": "4"})
        self._recv(proc)  # initialize
        self._recv(proc, timeout=90)  # plan
        proc.stdin.write(json.dumps(self._server(token="cancel-me")) + "\n")
        proc.stdin.flush()
        first = self._recv(proc, timeout=90)
        self.assertEqual(first.get("method"), "notifications/progress", first)
        proc.stdin.write(json.dumps({"jsonrpc": "2.0",
                                     "method": "notifications/cancelled",
                                     "params": {"requestId": 5,
                                                "reason": "user stop"}}) + "\n")
        proc.stdin.flush()
        final = None
        after_final = []
        end = time.monotonic() + 90
        while time.monotonic() < end:
            message = self._recv(proc, timeout=90)
            if final is None and message.get("id") == 5:
                final = message
                # Drain immediately-following lines, if any, for a short window.
                break
        self.assertIsNotNone(final, "no final cancellation response")
        ready, _, _ = select.select([proc.stdout], [], [], 1.0)
        while ready:
            after_final.append(proc.stdout.readline())
            ready, _, _ = select.select([proc.stdout], [], [], 0.2)
        self.assertFalse([line for line in after_final if line.strip()],
                         after_final)
        payload = json.loads(final["result"]["content"][0]["text"])
        self.assertIn(payload["status"], {"paused", "uncertain"})

    def test_refused_second_call_does_not_mirror_the_first_activity(self):
        proc, _ = self._run_server([
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        ])
        self._recv(proc)
        unknown = self._server(token=5, run_id="missing-run-id")
        proc.stdin.write(json.dumps(unknown) + "\n")
        proc.stdin.flush()
        message = self._recv(proc, timeout=30)
        self.assertEqual(message.get("id"), 5)
        payload = json.loads(message["result"]["content"][0]["text"])
        self.assertFalse(payload["ok"])
        ready, _, _ = select.select([proc.stdout], [], [], 0.8)
        self.assertFalse(ready, "refused call mirrored another attempt's progress")


class TerminalViewerTests(ProgressFixture):
    def test_viewer_shows_next_stage_metadata_before_dispatch(self):
        out = io.StringIO()
        with patch.object(orc, "DEFAULT_STATE", self.runs), \
                patch.dict(os.environ, self.env):
            orc.status_follow(self.run_id, out, inplace=True, interval=0.05,
                              max_seconds=0.3)
        text = out.getvalue()
        self.assertIn("waiting for the next stage", text)
        self.assertIn("plan", text)

    def test_viewer_advances_while_the_worker_runs_and_cannot_stop_it(self):
        self.stage()  # plan, next stage is implement
        out = io.StringIO()
        result = {}
        os.environ["FAKE_SLEEP"] = "2"
        try:
            def work():
                with patch.object(orc, "DEFAULT_STATE", self.runs), \
                        patch.dict(os.environ, self.env):
                    result["value"] = orc.stage_run(self.run_id)
            thread = threading.Thread(target=work)
            thread.start()
            _wait_for(lambda: self._active(), timeout=30)
            with patch.object(orc, "DEFAULT_STATE", self.runs), \
                    patch.dict(os.environ, self.env):
                orc.status_follow(self.run_id, out, inplace=True, interval=0.2,
                                  max_seconds=1.4)
            self.assertTrue(thread.is_alive(), "viewer stopped the worker")
            state = json.loads((self.folder / "state.json").read_text())
            self.assertEqual(state["status"], "running")
            thread.join(timeout=60)
        finally:
            os.environ.pop("FAKE_SLEEP", None)
        self.assertFalse(thread.is_alive())
        text = out.getvalue()
        self.assertIn("implement", text.lower())
        self.assertIn("elapsed", text)
        self.assertIn("worker running", text)
        self.assertTrue(result["value"]["ok"])
        # Completion view shows measured elapsed and the next action.
        final = io.StringIO()
        with patch.object(orc, "DEFAULT_STATE", self.runs), \
                patch.dict(os.environ, self.env):
            orc.status_follow(self.run_id, final, inplace=True, interval=0.05,
                              max_seconds=1.0)
        self.assertIn("measured", final.getvalue())

    def test_viewer_attaches_during_a_running_stage(self):
        self.stage()
        out = io.StringIO()
        os.environ["FAKE_SLEEP"] = "2"
        thread = None
        try:
            def work():
                with patch.object(orc, "DEFAULT_STATE", self.runs), \
                        patch.dict(os.environ, self.env):
                    orc.stage_run(self.run_id)
            thread = threading.Thread(target=work)
            thread.start()
            _wait_for(lambda: self._active(), timeout=30)
            with patch.object(orc, "DEFAULT_STATE", self.runs), \
                    patch.dict(os.environ, self.env):
                attempt = orc.stage_progress(self.run_id)["attempt_id"]
                orc.status_follow(self.run_id, out, inplace=True, interval=0.2,
                                  max_seconds=0.6)
            thread.join(timeout=60)
        finally:
            os.environ.pop("FAKE_SLEEP", None)
            if thread is not None:
                thread.join(timeout=60)
        text = out.getvalue()
        self.assertIn("Implementer".lower(), text.lower())
        self.assertIn(attempt, text)
        self.assertIn("elapsed", text)

    def test_waiting_view_shows_role_task_and_expected_output(self):
        out = io.StringIO()
        with patch.object(orc, "DEFAULT_STATE", self.runs), \
                patch.dict(os.environ, self.env):
            orc.status_follow(self.run_id, out, inplace=True, interval=0.05,
                              max_seconds=0.3)
        text = out.getvalue()
        self.assertIn("next:", text)
        self.assertIn("next task:", text)
        self.assertIn("next expected:", text)

    def test_between_stages_shows_outcome_and_next_preview(self):
        self.stage()  # plan completes; next stage is implement
        out = io.StringIO()
        with patch.object(orc, "DEFAULT_STATE", self.runs), \
                patch.dict(os.environ, self.env):
            orc.status_follow(self.run_id, out, inplace=True, interval=0.05,
                              max_seconds=0.3)
        text = out.getvalue()
        self.assertIn("outcome: complete", text)
        self.assertIn("next:", text)
        self.assertIn("next task:", text)
        self.assertIn("next expected:", text)

    def test_plain_heartbeat_refires_for_unchanged_activity(self):
        self.stage()  # plan completed; activity/outcome no longer change
        out = io.StringIO()
        with patch.object(orc, "DEFAULT_STATE", self.runs), \
                patch.dict(os.environ, self.env):
            orc.status_follow(self.run_id, out, inplace=False, interval=0.05,
                              heartbeat=0.2, max_seconds=0.55)
        self.assertGreaterEqual(out.getvalue().count("run "), 2)

    def test_final_state_waits_for_the_matching_end_record(self):
        self.synthetic_start(monotonic_started=round(time.monotonic() - 3, 3))
        state = json.loads((self.folder / "state.json").read_text())
        state["status"] = "complete"
        (self.folder / "state.json").write_text(json.dumps(state))
        out = io.StringIO()

        def append_end():
            time.sleep(0.25)
            _append(self.folder, {"event": "stage_end", "stage": "implement",
                                  "attempt": "synthetic0001",
                                  "elapsed_seconds": 3.4, "outcome": "complete",
                                  "next_action": "none"})

        writer = threading.Thread(target=append_end)
        writer.start()
        started = time.monotonic()
        with patch.object(orc, "DEFAULT_STATE", self.runs), \
                patch.dict(os.environ, self.env):
            orc.status_follow(self.run_id, out, inplace=True, interval=0.05,
                              max_seconds=3.0, final_grace=2.0)
        writer.join(5)
        self.assertLess(time.monotonic() - started, 2.0)
        text = out.getvalue()
        self.assertIn("measured 3.4s", text)
        self.assertIn("stage finished (complete)", text)

    def test_plain_refresh_prints_check_and_launch_changes(self):
        self.stage()
        base = {
            "available": True, "run_id": self.run_id,
            "batch": {"label": "Batch 1/1"}, "agent_label": "Supervisor",
            "stage": "verify", "attempt_id": "attempt-1", "model": None,
            "effort": None, "elapsed_seconds": 5.0, "elapsed_source": "live",
            "activity": "supervisor check running",
            "next_action": "orchestrator_status", "outcome": None,
            "ownership": "active", "milestone": None,
            "launch": {"state": "verification", "actor_label": "supervisor",
                       "statement": "supervisor check running · check 1/2",
                       "next_action": "orchestrator_status"},
            "check": {"ordinal": 1, "total": 2, "completed": 0},
            "next": {"phase": "review", "agent_label": "Reviewer",
                     "task": "review", "expected": "verdict"},
        }
        second = json.loads(json.dumps(base))
        second["check"] = {"ordinal": 2, "total": 2, "completed": 1}
        second["launch"]["statement"] = ("supervisor check running · check 2/2 · "
                                         "next: verification result")
        calls = {"count": 0}

        def snapshot(_folder, _state):
            calls["count"] += 1
            return base if calls["count"] == 1 else second

        out = io.StringIO()
        with patch.object(orc, "DEFAULT_STATE", self.runs), \
                patch.dict(os.environ, self.env), \
                patch.object(orc, "stage_snapshot", side_effect=snapshot):
            orc.status_follow(self.run_id, out, inplace=False, interval=0.05,
                              heartbeat=999, max_seconds=0.5)
        text = out.getvalue()
        self.assertGreaterEqual(text.count("run "), 2, text)
        self.assertIn("check 1/2", text)
        self.assertIn("check 2/2", text)
        self.assertIn("next: orchestrator_status", text)

    def test_final_state_without_end_exits_after_the_grace_bound(self):
        self.synthetic_start(monotonic_started=round(time.monotonic() - 3, 3))
        state = json.loads((self.folder / "state.json").read_text())
        state["status"] = "complete"
        (self.folder / "state.json").write_text(json.dumps(state))
        out = io.StringIO()
        started = time.monotonic()
        with patch.object(orc, "DEFAULT_STATE", self.runs), \
                patch.dict(os.environ, self.env):
            orc.status_follow(self.run_id, out, inplace=True, interval=0.05,
                              max_seconds=3.0, final_grace=0.4)
        self.assertLess(time.monotonic() - started, 2.0)
        self.assertIn("run is finished", out.getvalue())

    def test_narrow_output_falls_back_to_plain_append(self):
        self.stage()
        out = io.StringIO()
        with patch.object(orc, "DEFAULT_STATE", self.runs), \
                patch.dict(os.environ, self.env), \
                patch.object(orc.shutil, "get_terminal_size",
                             return_value=os.terminal_size((20, 24))):
            orc.status_follow(self.run_id, out, inplace=True, interval=0.05,
                              max_seconds=0.25)
        text = out.getvalue()
        self.assertNotIn("\x1b[", text)
        self.assertIn("expected:", text)

    def test_shrinking_block_clears_remaining_rows(self):
        self.stage()
        long_snapshot = {
            "available": True, "run_id": self.run_id,
            "batch": {"label": "Batch 1/1"}, "agent_label": "Implementer",
            "stage": "implement", "attempt_id": "attempt-1", "model": "m",
            "effort": "high", "elapsed_seconds": 1.0, "elapsed_source": "live",
            "activity": "worker running", "task": "task", "expected": "expected",
            "outcome": "complete", "ownership": "complete", "next_action": "next",
            "next": {"phase": "verify", "agent_label": "Supervisor",
                     "task": "checks", "expected": "evidence", "model": "m",
                     "effort": "high"}}
        short_snapshot = {"available": False, "run_id": self.run_id,
                          "batch": {"label": "Batch 1/1"},
                          "next": {"phase": "verify", "agent_label": "Supervisor",
                                   "task": "checks", "expected": "evidence",
                                   "model": "m", "effort": "high"}}
        calls = {"count": 0}

        def snapshot(_folder, _state):
            calls["count"] += 1
            return long_snapshot if calls["count"] == 1 else short_snapshot

        out = io.StringIO()
        with patch.object(orc, "DEFAULT_STATE", self.runs), \
                patch.dict(os.environ, self.env), \
                patch.object(orc, "stage_snapshot", side_effect=snapshot), \
                patch.object(orc.shutil, "get_terminal_size",
                             return_value=os.terminal_size((200, 24))):
            orc.status_follow(self.run_id, out, inplace=True, interval=0.05,
                              max_seconds=0.3)
        self.assertIn("\x1b[0J", out.getvalue())

    def _active(self):
        state = json.loads((self.folder / "state.json").read_text())
        return bool(state.get("active_job")
                    and "# implemented" in (self.project / "app.py").read_text())


class LaunchEvidenceTests(ProgressFixture):
    """Every transition states whether a model launched, who acts and why."""

    def _rewrite(self, **updates):
        path = self.folder / "state.json"
        state = json.loads(path.read_text())
        state.update(updates)
        path.write_text(json.dumps(state))
        return state

    def test_pending_stage_says_model_has_not_launched(self):
        snapshot = self.snapshot()
        launch = snapshot["launch"]
        self.assertEqual(launch["state"], "not_launched")
        self.assertFalse(launch["worker_started"])
        self.assertFalse(launch["model_active"])
        self.assertEqual(launch["statement"], "model has not launched")
        state = json.loads((self.folder / "state.json").read_text())
        lines = orc._viewer_lines(state, snapshot)
        self.assertTrue(any("has not launched" in line for line in lines), lines)

    def test_prelaunch_refusal_reports_zero_launches_reason_and_actor(self):
        state = self._rewrite(
            status="blocked",
            # Mirrors the persisted pause text written by
            # _record_prelaunch_refusal for a refused dispatch.
            pause_reason=("Dispatch not attempted: Essential handoff context "
                          "exceeds the configured budget"),
            preflight_rejection={
                "reason_code": "transport_too_large",
                "reasons": ["Essential handoff context exceeds the configured budget"],
                "active_job_created": False, "model_calls_counted": False,
                "kind": "reviewer", "role": "reviewer"},
            active_job=None, active_check=None)
        snapshot = self.snapshot()
        launch = snapshot["launch"]
        self.assertEqual(launch["state"], "blocked")
        self.assertFalse(launch["worker_started"])
        self.assertEqual(launch["model_calls"], 0)
        self.assertEqual(launch["blocked_by"]["code"], "transport_too_large")
        self.assertEqual(launch["actor"], "operator")
        self.assertEqual(launch["next_action"], "orchestrator_resume")
        self.assertIn("zero launches", launch["statement"])
        status = orc.status_run(self.run_id)
        self.assertEqual(status["launch"], launch)
        text = "\n".join(orc._viewer_lines(state, snapshot))
        self.assertIn("blocked:", text)
        self.assertIn("transport_too_large", text)
        self.assertIn("zero launches", text)
        self.assertIn("actor: operator", text)
        self.assertIn("next: orchestrator_resume", text)
        self.assertNotIn("waiting for the next stage", text)

    def test_verification_says_no_model_and_check_ordinal(self):
        commands = [["python3", "-m", "unittest"], ["git", "diff", "--check"]]
        state = self._rewrite(
            status="running", phase="verify", active_job=None,
            active_check={"id": "check-1", "argv": commands[0],
                          **_check_identity()},
            check_progress={"identity": {"argv": commands},
                            "evidence": {"commands": [{"argv": commands[0]}]}})
        snapshot = self.snapshot()
        launch = snapshot["launch"]
        self.assertEqual(launch["state"], "verification")
        self.assertFalse(launch["model_active"])
        self.assertEqual(launch["check"],
                         {"ordinal": 2, "total": 2, "completed": 1})
        self.assertIn("no model is active", launch["statement"])
        self.assertIn("check 2/2", launch["statement"])
        text = "\n".join(orc._viewer_lines(state, snapshot))
        self.assertIn("supervisor", text)
        self.assertIn("check 2/2", text)
        self.assertIn("check 2/2", orc.stage_progress_message(snapshot))

    def test_running_is_claimed_only_with_launch_evidence(self):
        self.synthetic_start(role="implementer", agent_label="Implementer")
        jobdir = self.folder / "jobs" / "impl-x"
        self._rewrite(
            status="running", phase="implement",
            active_job={"id": "impl-x", "kind": "implementer",
                        "status": "running", "path": str(jobdir)})
        unproven = self.snapshot()["launch"]
        self.assertEqual(unproven["state"], "launching")
        self.assertFalse(unproven["model_active"])
        self.assertIn("not proven", unproven["statement"])
        jobdir.mkdir(parents=True)
        orc.atomic_json(jobdir / "execution.json", {"status": "running"})
        launch = self.snapshot()["launch"]
        self.assertEqual(launch["state"], "running")
        self.assertTrue(launch["model_active"])
        self.assertEqual(launch["actor"], "worker")
        self.assertIn("Implementer active", launch["statement"])
        self.assertIn("waiting for report", launch["statement"])

    def test_consultation_block_names_the_user_as_next_actor(self):
        self.synthetic_start()
        _append(self.folder, {"event": "stage_end", "stage": "implement",
                              "attempt": "synthetic0001", "elapsed_seconds": 2.0,
                              "outcome": "complete",
                              "next_action": "orchestrator_consult"})
        state = self._rewrite(status="awaiting_plan_approval",
                              pause_reason="Review the proposed plan")
        snapshot = self.snapshot()
        launch = snapshot["launch"]
        self.assertEqual(launch["state"], "blocked")
        self.assertEqual(launch["actor"], "user")
        self.assertIn("awaiting your plan consultation", launch["statement"])
        self.assertEqual(launch["next_action"], "orchestrator_consult")
        text = "\n".join(orc._viewer_lines(state, snapshot))
        self.assertIn("actor: user", text)
        self.assertIn("orchestrator_consult", text)

    def test_postlaunch_block_distinguishes_a_launched_worker(self):
        self.synthetic_start()
        jobdir = self.folder / "jobs" / "impl-y"
        jobdir.mkdir(parents=True)
        orc.atomic_json(jobdir / "execution.json", {"status": "running"})
        state = self._rewrite(
            status="blocked", pause_reason="the worker failed",
            active_job={"id": "impl-y", "kind": "implementer",
                        "status": "failed", "path": str(jobdir)})
        snapshot = self.snapshot()
        launch = snapshot["launch"]
        self.assertEqual(launch["state"], "blocked")
        self.assertTrue(launch["worker_started"])
        self.assertIn("worker launched", launch["statement"])
        self.assertIn("the worker failed", launch["statement"])
        self.assertEqual(launch["actor"], "operator")
        self.assertEqual(launch["next_action"], "orchestrator_resume")
        text = "\n".join(orc._viewer_lines(state, snapshot))
        self.assertIn("worker launched", text)
        self.assertIn("the worker failed", text)
        self.assertIn("actor: operator", text)

    def test_stale_transport_rejection_does_not_mask_a_new_running_job(self):
        self.synthetic_start(role="implementer", agent_label="Implementer")
        jobdir = self.folder / "jobs" / "impl-new"
        jobdir.mkdir(parents=True)
        orc.atomic_json(jobdir / "execution.json", {"status": "running"})
        state = self._rewrite(
            status="running",
            preflight_rejection={
                "reason_code": "transport_too_large",
                "reasons": ["prior attempt was too large"],
                "active_job_created": False, "model_calls_counted": False},
            active_job={"id": "impl-new", "kind": "implementer",
                        "status": "running", "path": str(jobdir)})
        launch = self.snapshot()["launch"]
        self.assertEqual(launch["state"], "running", launch)
        self.assertTrue(launch["worker_started"])
        self.assertTrue(launch["model_active"])
        self.assertNotIn("zero launches", launch["statement"])
        text = "\n".join(orc._viewer_lines(state, self.snapshot()))
        self.assertIn("Implementer active", text)
        self.assertIn("waiting for report", text)
        self.assertNotIn("transport_too_large", text)

    def test_admitted_retry_without_a_job_shows_pending_dispatch(self):
        # The prior attempt was refused before a job existed; the next retry is
        # admitted but has not created its job yet.  The old refusal is history.
        _append(self.folder, {"event": "preflight_rejected",
                              "job_id": "reviewer-old",
                              "reason_code": "transport_too_large",
                              "reasons": ["the prior packet exceeded the budget"]})
        self.synthetic_start(attempt="synthetic-retry",
                             monotonic_started=round(time.monotonic() - 1, 3))
        state = self._rewrite(
            status="running",
            preflight_rejection={
                "reason_code": "transport_too_large",
                "reasons": ["the prior packet exceeded the budget"],
                "active_job_created": False, "model_calls_counted": False},
            active_job=None, active_check=None)
        snapshot = self.snapshot()
        launch = snapshot["launch"]
        self.assertEqual(launch["state"], "launching", launch)
        self.assertFalse(launch["worker_started"])
        self.assertFalse(launch["model_active"])
        self.assertIn("pending dispatch", launch["statement"])
        self.assertNotIn("zero launches", launch["statement"])
        self.assertNotIn("transport_too_large", launch["statement"])
        # A proven live admission is observation, never a second stage call.
        self.assertEqual(snapshot["next_action"], "orchestrator_status")
        self.assertEqual(launch["next_action"], "orchestrator_status")
        status = orc.status_run(self.run_id)
        self.assertEqual(status["next_action"], "orchestrator_status")
        self.assertEqual(status["next"]["action"], "orchestrator_status")
        self.assertEqual(status["progression"]["next_action"],
                         "orchestrator_status")
        self.assertEqual(status["recovery_classification"]["class"], "monitor")
        self.assertEqual(status["recovery_classification"]["next_action"],
                         "orchestrator_status")
        text = "\n".join(orc._viewer_lines(state, snapshot))
        self.assertIn("pending dispatch", text)
        self.assertNotIn("transport_too_large", text)
        # The prior refusal remains durable history for the refused attempt.
        self.assertEqual(state["preflight_rejection"]["reason_code"],
                         "transport_too_large")

    def test_finished_retry_reports_its_own_outcome_not_the_old_refusal(self):
        # Attempt 1 was refused before dispatch.  Attempt 2 was admitted and
        # then ended on its own error.  The old transport reason is history and
        # must not be shown as the current foreground blocker.
        self.synthetic_start(attempt="attempt-old",
                             monotonic_started=round(time.monotonic() - 5, 3))
        _append(self.folder, {"event": "preflight_rejected",
                              "job_id": "reviewer-old",
                              "reason_code": "transport_too_large",
                              "reasons": ["the prior packet exceeded the budget"]})
        _append(self.folder, {"event": "stage_end", "stage": "implement",
                              "role": "architect", "attempt": "attempt-old",
                              "elapsed_seconds": 1.0, "outcome": "blocked",
                              "error": "Dispatch not attempted: transport_too_large",
                              "next_action": "orchestrator_resume"})
        self.synthetic_start(attempt="attempt-retry",
                             monotonic_started=round(time.monotonic() - 1, 3))
        _append(self.folder, {"event": "stage_end", "stage": "implement",
                              "role": "architect", "attempt": "attempt-retry",
                              "elapsed_seconds": 2.0, "outcome": "blocked",
                              "error": "review projection unavailable",
                              "next_action": "orchestrator_resume"})
        state = self._rewrite(
            status="blocked",
            pause_reason="review projection unavailable",
            preflight_rejection={
                "reason_code": "transport_too_large",
                "reasons": ["the prior packet exceeded the budget"],
                "job_id": "reviewer-old",
                "active_job_created": False, "model_calls_counted": False},
            active_job=None, active_check=None)
        records = _records(self.folder)
        started, ended = orc._attempt_markers(records)
        self.assertEqual(started["attempt"], "attempt-retry")
        self.assertFalse(orc._rejection_is_current(
            state, started=started, ended=ended, records=records))
        old_started = next(row for row in records
                           if row.get("event") == "stage_start"
                           and row.get("attempt") == "attempt-old")
        old_ended = next(row for row in records
                         if row.get("event") == "stage_end"
                         and row.get("attempt") == "attempt-old")
        # The old attempt produced the refusal, but the run's current pause
        # names a different blocker, so it is no longer the live diagnosis.
        self.assertFalse(orc._rejection_is_current(
            state, started=old_started, ended=old_ended, records=records))
        launch = self.snapshot()["launch"]
        self.assertEqual(launch["state"], "blocked", launch)
        self.assertNotIn("zero launches", launch["statement"])
        self.assertNotIn("transport_too_large", launch["statement"])
        self.assertIn("review projection unavailable", launch["statement"])
        text = "\n".join(orc._viewer_lines(state, self.snapshot()))
        self.assertNotIn("transport_too_large", text)
        self.assertIn("review projection unavailable", text)
        # The durable refusal record itself is preserved as history.
        self.assertEqual(state["preflight_rejection"]["reason_code"],
                         "transport_too_large")

    def test_old_refusal_outside_bounded_tail_is_not_current_after_verification(self):
        # The refusal event leaves the bounded journal tail.  A later clean
        # verification leaves review queued and runnable; every surface must
        # agree instead of reviving the historical transport counts.
        self.synthetic_start(attempt="old-review", stage="review")
        _append(self.folder, {"event": "preflight_rejected", "job_id": "old-job",
                              "reason_code": "transport_too_large"})
        _append(self.folder, {"event": "stage_end", "attempt": "old-review",
                              "outcome": "blocked"})
        for index in range(210):
            _append(self.folder, {"event": "fixture_history", "index": index})
        self.synthetic_start(attempt="fresh-verification", stage="verify", role=None)
        _append(self.folder, {"event": "stage_end", "attempt": "fresh-verification",
                              "stage": "verify", "outcome": "complete",
                              "next_action": "orchestrator_status"})
        state = self._rewrite(
            status="running", phase="review", pause_reason=None,
            active_job=None, active_check=None,
            preflight_rejection={"job_id": "old-job",
                                 "reason_code": "transport_too_large",
                                 "reasons": ["130577 exceeds 129501"],
                                 "model_calls_counted": False})
        self.assertFalse(orc._rejection_is_current(
            state, started={"attempt": "fresh-verification"},
            ended={"attempt": "fresh-verification"},
            records=orc.journal_tail_bounded(self.folder, 200)))
        snapshot = self.snapshot()
        self.assertEqual(snapshot["next_action"], "orchestrator_stage")
        self.assertEqual(snapshot["launch"]["next_action"], "orchestrator_stage")
        self.assertIsNone(snapshot["launch"]["blocked_by"])
        self.assertIn("review", snapshot["next_preview"]["task"].lower())
        status = orc.status_run(self.run_id)
        self.assertEqual(status["next_action"], "orchestrator_stage")
        self.assertEqual(status["next"]["action"], "orchestrator_stage")
        self.assertEqual(status["stage_progress"]["launch"]["next_action"],
                         "orchestrator_stage")
        self.assertIsNone(status["stage_progress"]["launch"]["blocked_by"])
        self.assertIn("Next: fresh independent review",
                      status["status_line"]["detail"])
        for detail in ("quick", "developer"):
            recap = orc.recap_run(self.run_id, detail=detail)
            self.assertEqual(recap["next_action"], "orchestrator_stage")
            self.assertIn("orchestrator_stage", recap["text"])
            self.assertNotIn("130577", recap["text"])
        payload = orc.stage_payload(self.folder, state, "verify", None,
                                    "Verify the candidate", "Every check passes",
                                    1.0)
        self.assertEqual(payload["next_action"], "orchestrator_stage")
        self.assertEqual(payload["launch"]["next_action"], "orchestrator_stage")
        self.assertIsNone(payload["launch"]["blocked_by"])
        for surface in (snapshot["launch"], status, payload["launch"]):
            self.assertNotIn("130577", str(surface))
            self.assertNotIn("transport_too_large", str(surface))
        # The old refusal remains durable audit evidence.
        self.assertEqual(state["preflight_rejection"]["reason_code"],
                         "transport_too_large")

    def test_recap_observes_live_admission_before_job_creation(self):
        self.synthetic_start(attempt="live-admission")
        self._rewrite(status="running", active_job=None, active_check=None)
        for detail in ("quick", "developer"):
            recap = orc.recap_run(self.run_id, detail=detail)
            self.assertEqual(recap["next_action"], "orchestrator_status")
            self.assertIn("orchestrator_status", recap["text"])

    def test_legacy_refusal_requires_current_corroborating_reason(self):
        rejection = {"reason_code": "transport_too_large",
                     "reasons": ["packet exceeded budget"]}
        state = {"status": "blocked",
                 "pause_reason": "Dispatch not attempted: packet exceeded budget",
                 "preflight_rejection": rejection}
        self.assertTrue(orc._rejection_is_current(state, records=[]))
        self.assertTrue(orc._rejection_is_current(
            state, started={"attempt": "legacy"}, records=[]))
        state["pause_reason"] = "review projection unavailable"
        self.assertFalse(orc._rejection_is_current(state, records=[]))
        self.assertFalse(orc._rejection_is_current(
            state, started={"attempt": "new"}, records=[]))
        state["status"] = "running"
        state["pause_reason"] = None
        self.assertFalse(orc._rejection_is_current(state, records=[]))

    def test_new_refusal_is_bound_to_attempt_and_preserves_older_artifact(self):
        old = self.folder / "jobs" / "reviewer-old" / "preflight-rejected.json"
        old.parent.mkdir(parents=True)
        old.write_text('{"reason_code": "transport_too_large"}')
        self.synthetic_start(attempt="new-review", stage="review", role="reviewer")
        self._rewrite(status="running", phase="review", active_job=None,
                      preflight_rejection={"path": str(old),
                                           "job_id": "reviewer-old"})
        newdir = self.folder / "jobs" / "reviewer-new"
        newdir.mkdir(parents=True)
        with patch.object(orc._STAGE_CONTEXT, "attempt", "new-review",
                          create=True):
            orc._record_prelaunch_refusal(
                self.folder, orc.load(self.run_id)[1], newdir, {},
                "reviewer-new", "reviewer", "reviewer",
                reason_code="transport_too_large",
                reasons=["140000 exceeds 129501"])
        _append(self.folder, {"event": "stage_end", "stage": "review",
                              "attempt": "new-review", "outcome": "blocked"})
        snapshot = self.snapshot()
        blocked = snapshot["launch"]["blocked_by"]
        self.assertEqual(blocked["attempt"], "new-review")
        self.assertEqual(blocked["job_id"], "reviewer-new")
        self.assertEqual(blocked["path"],
                         str(newdir / "preflight-rejected.json"))
        self.assertIn("140000", blocked["reason"])
        self.assertEqual(snapshot["launch"]["model_calls"], 0)
        self.assertEqual(snapshot["next_action"], "orchestrator_resume")
        event = [row for row in _records(self.folder)
                 if row.get("event") == "preflight_rejected"
                 and row.get("job_id") == "reviewer-new"][-1]
        self.assertEqual(event["attempt"], "new-review")
        # The older refusal artifact is never overwritten or deleted.
        self.assertTrue(old.exists())
        self.assertEqual(
            json.loads(old.read_text()), {"reason_code": "transport_too_large"})
        self.assertEqual(json.loads(
            (newdir / "preflight-rejected.json").read_text())["attempt"],
            "new-review")

    def _historical_reviewer_refusal(self, *, attempt="review-attempt",
                                     legacy=False):
        """Durable refusal state, event and artifact for an earlier review."""
        artifact = self.folder / "jobs" / "reviewer-historical" / \
            "preflight-rejected.json"
        artifact.parent.mkdir(parents=True, exist_ok=True)
        record = {"kind": "reviewer", "job_id": "reviewer-historical",
                  "role": "reviewer", "decision": "preflight_rejected",
                  "reason_code": "transport_too_large",
                  "reasons": ["140000 exceeds 129501"],
                  "active_job_created": False, "model_calls_counted": False,
                  "path": str(artifact)}
        if not legacy:
            record["attempt"] = attempt
        artifact.write_text(json.dumps(record))
        self.synthetic_start(attempt=attempt, stage="review", role="reviewer")
        event = {"event": "preflight_rejected",
                 "job_id": "reviewer-historical",
                 "reason_code": "transport_too_large",
                 "reasons": ["140000 exceeds 129501"]}
        if not legacy:
            event["attempt"] = attempt
        _append(self.folder, event)
        _append(self.folder, {"event": "stage_end", "stage": "review",
                              "attempt": attempt, "outcome": "blocked",
                              "error": ("Dispatch not attempted: "
                                        "140000 exceeds 129501"),
                              "next_action": "orchestrator_resume"})
        self._rewrite(
            status="blocked", phase="review",
            pause_reason="Dispatch not attempted: 140000 exceeds 129501",
            active_job=None, active_check=None,
            preflight_rejection=record)
        return artifact

    def _reviewer_grant_route(self):
        return {"provider": "opencode",
                "model": "opencode-go/deepseek-v4.1-flash",
                "billing": "api", "effort": "high"}

    def _bound_reviewer_route(self, *, billing="api", effort="high"):
        route = {"provider": "opencode", "worker_provider": "opencode-go",
                 "model": "opencode-go/deepseek-v4.1-flash",
                 "effort": effort, "billing": billing}
        route["routing_fingerprint"] = orc.routing_fingerprint(
            route, self.cfg, project=self.project, role="reviewer")
        return route

    def _route_action_surfaces(self, action):
        status = orc.status_run(self.run_id)
        self.assertEqual(status["next_action"], action)
        for value in (status["next"]["action"],
                      status["stage_progress"]["next_action"],
                      status["progression"]["next_action"]):
            self.assertEqual(value, action)
        line = status["status_line"]
        self.assertEqual(line["lifecycle"], "blocked")
        self.assertNotIn("140000", line["text"])
        self.assertNotIn("transport_too_large", line["text"])
        for detail in ("quick", "developer"):
            recap = orc.recap_run(self.run_id, detail=detail)
            self.assertEqual(recap["next_action"], action)
            self.assertNotIn("140000", recap["text"])
        folder, state = orc.load(self.run_id)
        payload = orc.stage_payload(folder, state, "review", "reviewer",
                                    "Review the candidate", "A verdict", 1.0)
        self.assertEqual(payload["next_action"], action)
        self.assertNotIn("140000", json.dumps(payload["launch"]))
        return status

    def _assert_route_binding_block_is_current(self):
        status = self._route_action_surfaces(orc.status_run(self.run_id)["next_action"])
        action = status["next_action"]
        self.assertTrue(action.startswith("operator:"), status)
        self.assertIn("switch-role", action)
        self.assertIn("--role reviewer", action)
        self.assertNotIn("authorize-route", action)
        self.assertEqual(status["recovery_classification"]["next_action"],
                         "operator:route-binding")
        launch = status["stage_progress"]["launch"]
        self.assertEqual(launch["state"], "blocked")
        self.assertEqual(launch["blocked_by"]["code"], "route_binding")
        self.assertIn("switch-role", launch["blocked_by"]["action"])
        self.assertIn("Resume not started", status["pause_reason"])
        self.assertIn("switch-role", status["status_line"]["detail"])
        self.assertEqual(status["stage_progress"]["next_action"], action)
        for detail in ("quick", "developer"):
            recap = orc.recap_run(self.run_id, detail=detail)
            self.assertIn("switch-role", recap["text"])
            self.assertNotIn("authorize-route", recap["text"])
        self.assertFalse(any(
            row.get("activity") == "worker_launched"
            for row in _records(self.folder)))

    def _assert_permission_grant_is_current(self):
        status = self._route_action_surfaces(orc.status_run(self.run_id)["next_action"])
        action = status["next_action"]
        expected = f"authorize-route:{self.run_id}"
        self.assertTrue(action.startswith("operator:"), status)
        self.assertIn("authorize-route", action)
        self.assertIn(f"--confirm {expected}", action)
        self.assertIn("--role reviewer", action)
        self.assertEqual(status["recovery_classification"]["next_action"],
                         "operator:authorize-route")
        launch = status["stage_progress"]["launch"]
        self.assertEqual(launch["state"], "blocked")
        self.assertEqual(launch["blocked_by"]["code"], "route_grant")
        self.assertIn(f"--confirm {expected}", launch["blocked_by"]["action"])
        self.assertIn("Resume not started", status["pause_reason"])
        self.assertIn("authorize-route", status["status_line"]["detail"])
        for detail in ("quick", "developer"):
            recap = orc.recap_run(self.run_id, detail=detail)
            self.assertIn(f"--confirm {expected}", recap["text"])
        self.assertFalse(any(
            row.get("activity") == "worker_launched"
            for row in _records(self.folder)))

    def _assert_runnable_review_after_resume(self, artifact):
        status = orc.status_run(self.run_id)
        self.assertEqual(status["status"], "running")
        self.assertEqual(status["next_action"], "orchestrator_stage")
        launch = status["stage_progress"]["launch"]
        self.assertEqual(launch["state"], "finished")
        self.assertIsNone(launch["blocked_by"])
        self.assertEqual(launch["next_action"], "orchestrator_stage")
        self.assertNotIn("140000", json.dumps(launch))
        line = status["status_line"]
        self.assertEqual(line["lifecycle"], "finished")
        self.assertIn("Next: fresh independent review", line["detail"])
        self.assertNotIn("transport_too_large", line["text"])
        for detail in ("quick", "developer"):
            recap = orc.recap_run(self.run_id, detail=detail)
            self.assertEqual(recap["next_action"], "orchestrator_stage")
            self.assertNotIn("140000", recap["text"])
        # The historical artifact, event and saved refusal stay readable.
        self.assertTrue(artifact.is_file())
        self.assertEqual(json.loads(artifact.read_text())["reason_code"],
                         "transport_too_large")
        self.assertTrue(any(
            row.get("event") == "preflight_rejected"
            and row.get("job_id") == "reviewer-historical"
            for row in _records(self.folder)))
        self.assertEqual(orc.load(self.run_id)[1]["preflight_rejection"]
                         ["reason_code"], "transport_too_large")

    def test_attempt_bound_refusal_yields_to_an_unbound_route_recovery(self):
        self._historical_reviewer_refusal(legacy=False)
        self._rewrite(model_routes={"reviewer": self._reviewer_grant_route()})
        resumed = orc.resume_run(self.run_id)
        self.assertEqual(resumed["status"], "blocked")
        self.assertIn("Resume not started",
                      orc.load(self.run_id)[1]["pause_reason"])
        self._assert_route_binding_block_is_current()
        # The bounded journal can lose the refused stage markers entirely; the
        # persisted Resume preflight must still project its exact recovery.
        for index in range(210):
            _append(self.folder, {"event": "fixture_history", "index": index})
        snapshot = orc.stage_snapshot(self.folder, orc.load(self.run_id)[1])
        self.assertIsNone(snapshot["attempt_id"])
        bounded = orc.status_run(self.run_id)
        self.assertEqual(bounded["next_action"],
                         orc.status_run(self.run_id)["next_action"])
        self.assertIn("switch-role", bounded["next_action"])
        self.assertIn("switch-role",
                      bounded["stage_progress"]["launch"]["blocked_by"]["action"])
        self.assertIn("switch-role", bounded["status_line"]["detail"])
        self.assertFalse(any(
            row.get("activity") == "worker_launched"
            for row in _records(self.folder)))

    def test_attempt_bound_refusal_does_not_block_a_successful_resume(self):
        artifact = self._historical_reviewer_refusal(legacy=False)
        resumed = orc.resume_run(self.run_id)
        self.assertEqual(resumed["status"], "running")
        self._assert_runnable_review_after_resume(artifact)

    def test_legacy_refusal_yields_to_an_unbound_route_recovery(self):
        self._historical_reviewer_refusal(legacy=True)
        self._rewrite(model_routes={"reviewer": self._reviewer_grant_route()})
        resumed = orc.resume_run(self.run_id)
        self.assertEqual(resumed["status"], "blocked")
        self._assert_route_binding_block_is_current()

    def test_legacy_refusal_does_not_block_a_successful_resume(self):
        artifact = self._historical_reviewer_refusal(legacy=True)
        resumed = orc.resume_run(self.run_id)
        self.assertEqual(resumed["status"], "running")
        self._assert_runnable_review_after_resume(artifact)

    def _resume_with_bound_route(self, route):
        self._historical_reviewer_refusal(legacy=False)
        self._rewrite(model_routes={"reviewer": route})
        resumed = orc.resume_run(self.run_id)
        self.assertEqual(resumed["status"], "blocked")
        return resumed

    def _record_route_grant(self, *, fallback=False):
        confirmation = f"authorize-route:{self.run_id}"
        with patch.object(orc.sys.stdin, "isatty", return_value=True):
            return orc.authorize_route_run(
                self.run_id, "reviewer", confirmation=confirmation,
                fallback=fallback)

    def test_bound_route_grant_requires_exact_confirmation_and_advances(self):
        self._resume_with_bound_route(self._bound_reviewer_route())
        self._assert_permission_grant_is_current()
        # A stale, unrelated grant does not satisfy this exact route.
        self._rewrite(route_authorizations=[{
            "id": "stale-grant", "role": "reviewer",
            "route_sha256": "0" * 64, "max_dispatches": 1, "used": 0,
            "role_generation": 0}])
        self._assert_permission_grant_is_current()
        grant = self._record_route_grant()
        self.assertEqual(grant["grant"]["used"], 0)
        folder, state = orc.load(self.run_id)
        self.assertEqual(len(state["route_authorizations"]), 2)
        self.assertEqual(
            [entry["id"] for entry in state["route_authorizations"]][-1],
            grant["grant"]["id"])
        ledger = orc.load_grant_ledger(folder)
        self.assertEqual(
            orc._grant_usage(ledger["grants"][grant["grant"]["id"]]), 0)
        # The satisfied grant must not be advertised again.
        status = orc.status_run(self.run_id)
        self.assertEqual(status["next_action"], "orchestrator_resume")
        self.assertNotIn("--confirm", status["next_action"])
        self.assertNotIn("authorize-route", status["status_line"]["detail"])
        self.assertEqual(
            orc.recap_run(self.run_id, detail="quick")["next_action"],
            "orchestrator_resume")
        self.assertEqual(
            orc.stage_run(self.run_id)["next_action"], "orchestrator_resume")
        self.assertEqual(
            orc.recap_run(self.run_id, detail="developer")["next_action"],
            "orchestrator_resume")
        # One guarded Resume then revalidates the pending Review stage.
        resumed = orc.resume_run(self.run_id)
        self.assertEqual(resumed["status"], "running")
        self.assertEqual(orc.status_run(self.run_id)["next_action"],
                         "orchestrator_stage")

    def test_non_route_preflight_prerequisite_is_not_paid_authorization(self):
        self._rewrite(
            status="blocked", phase="review",
            pause_reason=("Resume not started: known authority/configuration is "
                          "still missing: route_executable (reviewer): the pinned "
                          "provider CLI cannot start"),
            permission_preflight={
                "version": 1, "ok": False,
                "missing": [{
                    "kind": "route_executable", "role": "reviewer",
                    "action": "install/offer the claude CLI",
                    "reason": "the pinned route cannot start without the CLI"}]})
        status = orc.status_run(self.run_id)
        self.assertTrue(status["next_action"].startswith("prerequisite:"), status)
        self.assertNotIn("operator:", status["next_action"])
        self.assertIn("install/offer", status["next_action"])
        launch = status["stage_progress"]["launch"]
        self.assertEqual(launch["blocked_by"]["code"], "route_executable")
        self.assertTrue(launch["blocked_by"]["action"].startswith(
            "prerequisite:"))
        self.assertEqual(status["recovery_classification"]["class"],
                         "prerequisite")
        for detail in ("quick", "developer"):
            recap = orc.recap_run(self.run_id, detail=detail)
            self.assertTrue(recap["next_action"].startswith("prerequisite:"))
            self.assertNotIn("operator:", recap["next_action"])

    def test_route_pin_mismatch_has_a_distinct_bound_recovery(self):
        observed_route = self._bound_reviewer_route()
        observed = observed_route["routing_fingerprint"]
        rejected = "a" * 64
        mismatched = dict(observed_route, routing_fingerprint=rejected)
        state = self._rewrite(
            status="blocked", phase="review",
            pause_reason=("Dispatch blocked by billing/route preflight: pinned "
                          "OpenCode provider routing material changed"),
            model_routes={"reviewer": mismatched},
            preflight_rejection=None, permission_preflight=None,
            active_job=None, active_check=None)
        with patch.object(orc._STAGE_CONTEXT, "attempt", "route-attempt",
                          create=True), \
                self.assertRaisesRegex(RuntimeError, "preflight"):
            orc.call_model(self.folder, state, self.cfg, "reviewer", "reviewer",
                           "Review the route refusal", self.project,
                           host="codex", route=mismatched)
        folder, state = orc.load(self.run_id)
        rejection = state["preflight_rejection"]
        self.assertEqual(rejection["reason_code"], "route_pin_mismatch")
        self.assertEqual(rejection["role"], "reviewer")
        self.assertEqual(rejection["attempt"], "route-attempt")
        self.assertEqual(rejection["rejected_routing_fingerprint"], rejected)
        self.assertEqual(rejection["observed_routing_fingerprint"], observed)
        artifact = Path(rejection["path"])
        self.assertEqual(artifact.name, f"preflight-{rejection['job_id']}.json")
        self.assertTrue(artifact.is_file())
        self.assertEqual(json.loads(artifact.read_text())["role"], "reviewer")
        self.assertFalse(any(
            row.get("activity") == "worker_launched"
            for row in _records(self.folder)))
        status = orc.status_run(self.run_id)
        action = status["next_action"]
        self.assertTrue(action.startswith("operator:"), status)
        self.assertIn("switch-role", action)
        self.assertNotIn("authorize-route", action)
        launch = status["stage_progress"]["launch"]
        self.assertEqual(launch["blocked_by"]["code"], "route_pin_mismatch")
        self.assertEqual(launch["blocked_by"]["action"], action)
        self.assertEqual(launch["blocked_by"]["rejected_routing_fingerprint"],
                         rejected)
        self.assertEqual(launch["blocked_by"]["observed_routing_fingerprint"],
                         observed)
        self.assertEqual(status["recovery_classification"]["next_action"],
                         "operator:route-binding")
        for detail in ("quick", "developer"):
            recap = orc.recap_run(self.run_id, detail=detail)
            self.assertEqual(recap["next_action"], action)
        # Replacing the refused pin with the observed material makes the old
        # refusal historical; the current action is one guarded Resume.
        self._rewrite(model_routes={"reviewer": observed_route})
        repaired = orc.status_run(self.run_id)
        self.assertEqual(repaired["next_action"], "orchestrator_resume")
        self.assertIn("historical", repaired["status_line"]["detail"])
        self.assertIn("historical", orc.recap_run(
            self.run_id, detail="quick")["text"])
        self.assertEqual(repaired["route_refusal"]["state"], "repaired")
        self.assertEqual(repaired["stage_progress"]["launch"]["blocked_by"]
                         ["code"], "route_binding_repaired")
        self.assertEqual(
            json.loads(artifact.read_text())["reason_code"],
            "route_pin_mismatch")

    def test_migrated_legacy_route_refusal_is_historical(self):
        observed_route = self._bound_reviewer_route(billing="go")
        observed = observed_route["routing_fingerprint"]
        rejected = "b" * 64
        routes = {role: orc.model_route(self.cfg, "codex", role,
                                        project=self.project)
                  for role in ("architect", "explorer", "implementer",
                               "reviewer")}
        routes["reviewer"] = dict(observed_route, routing_fingerprint=rejected)
        state = self._rewrite(
            status="blocked", phase="review",
            pause_reason=("Dispatch blocked by billing/route preflight: pinned "
                          "OpenCode provider routing material changed"),
            model_routes=routes,
            preflight_rejection=None, permission_preflight=None,
            active_job=None, active_check=None)
        with patch.object(orc._STAGE_CONTEXT, "attempt", "legacy-route-attempt",
                          create=True), \
                self.assertRaisesRegex(RuntimeError, "preflight"):
            orc.call_model(self.folder, state, self.cfg, "reviewer", "reviewer",
                           "Review the legacy refusal", self.project,
                           host="codex", route=state["model_routes"]["reviewer"])
        folder, state = orc.load(self.run_id)
        self.assertEqual(state["preflight_rejection"]["reason_code"],
                         "route_pin_mismatch")
        state["schema_version"] = orc.STATE_SCHEMA_VERSION - 1
        orc.save(folder, state)
        migrated = orc.migrate_run(
            self.run_id, backup_dir=str(self.root / "migration-backup"))
        self.assertTrue(migrated["migrated"])
        folder, state = orc.load(self.run_id)
        self.assertEqual(state["preflight_rejection"]["reason_code"],
                         "route_pin_mismatch")
        self.assertEqual(state["model_routes"]["reviewer"]["routing_fingerprint"],
                         observed)
        status = orc.status_run(self.run_id)
        self.assertEqual(status["next_action"], "orchestrator_resume")
        self.assertEqual(status["route_refusal"]["state"], "repaired")
        self.assertEqual(status["stage_progress"]["launch"]["blocked_by"]
                         ["code"], "route_binding_repaired")
        self.assertIn("historical", status["status_line"]["detail"])
        self.assertIn("historical", orc.recap_run(
            self.run_id, detail="quick")["text"])
        resumed = orc.resume_run(self.run_id)
        self.assertEqual(resumed["status"], "running")
        self.assertEqual(orc.status_run(self.run_id)["next_action"],
                         "orchestrator_stage")

    def _legacy_route_rejection(self, *, role="implementer", rejected,
                                observed, reason=None, selected=None):
        """The durable v1.2.4 saved shape: no reason code and no attempt."""
        job_id = "a01697d341c7"
        artifact = self.folder / "jobs" / f"{role}-{job_id}" / \
            f"preflight-{job_id}.json"
        artifact.parent.mkdir(parents=True, exist_ok=True)
        detail = (reason or (
            f"pinned OpenCode provider routing material changed for role "
            f"{role!r} (rejected {rejected[:12]}…, observed {observed[:12]}…); "
            "preview and refresh this exact saved selection instead of silently "
            "rerouting or migrating an otherwise compatible run"))
        record = {
            "version": 1, "role": role, "provider": "opencode",
            "worker_provider": "opencode-go",
            "model": "opencode-go/deepseek-v4.1-flash",
            "billing": "go", "classification": "unknown", "ok": False,
            "reasons": [detail], "warnings": [],
            "current_routing_fingerprint": observed,
            "route_sha256": "e" * 64, "checked_at": "2026-11-30T15:24:35Z",
            "kind": role, "job_id": job_id, "decision": "preflight_rejected",
            "active_job_created": False, "model_calls_counted": False,
            "path": str(artifact)}
        if selected:
            record["selected_route"] = selected
        artifact.write_text(json.dumps(record))
        return record, artifact, detail

    def test_pre_patch_unknown_route_refusal_is_historical_after_matching_migration(self):
        route = orc.model_route(self.cfg, "codex", "implementer",
                                project=self.project)
        observed = route["routing_fingerprint"]
        rejected = "7" * 64
        record, artifact, detail = self._legacy_route_rejection(
            rejected=rejected, observed=observed)
        state = self._rewrite(
            status="blocked", phase="implement",
            pause_reason=("Dispatch blocked by billing/route preflight: "
                          + detail),
            model_routes={"implementer": route},
            preflight_rejection=record,
            migration_routing_pins={
                "implementer": {"previous": rejected, "current": observed}},
            migrated_at="2026-11-30T20:14:56Z",
            permission_preflight=None, active_job=None, active_check=None)
        # Read-only status uses only the saved record and migration evidence;
        # it does not run a live provider probe.
        with patch.object(orc, "route_material_binding_error",
                          side_effect=AssertionError("status probed provider")):
            status = orc.status_run(self.run_id)
        self.assertEqual(status["next_action"], "orchestrator_resume")
        refusal = status["route_refusal"]
        self.assertEqual(refusal["state"], "repaired")
        self.assertEqual(refusal["code"], "route_pin_mismatch")
        self.assertEqual(refusal["rejected_routing_fingerprint"], rejected)
        self.assertEqual(refusal["observed_routing_fingerprint"], observed)
        self.assertEqual(status["stage_progress"]["launch"]["blocked_by"]
                         ["code"], "route_binding_repaired")
        self.assertIn("historical", status["status_line"]["detail"])
        self.assertIn("historical", orc.recap_run(
            self.run_id, detail="quick")["text"])
        self.assertEqual(artifact, Path(state["preflight_rejection"]["path"]))
        self.assertTrue(artifact.is_file())
        self.assertEqual(json.loads(artifact.read_text()),
                         state["preflight_rejection"] | {"path": str(artifact)})
        resumed = orc.resume_run(self.run_id)
        self.assertEqual(resumed["status"], "running")
        self.assertEqual(orc.status_run(self.run_id)["next_action"],
                         "orchestrator_stage")

    def test_pre_patch_route_refusal_needs_matching_migration_evidence(self):
        route = orc.model_route(self.cfg, "codex", "implementer",
                                project=self.project)
        observed = route["routing_fingerprint"]
        rejected = "7" * 64
        record, artifact, detail = self._legacy_route_rejection(
            rejected=rejected, observed=observed)
        self._rewrite(
            status="blocked", phase="implement",
            pause_reason=("Dispatch blocked by billing/route preflight: "
                          + detail),
            model_routes={"implementer": route},
            preflight_rejection=record,
            migration_routing_pins={
                "implementer": {"previous": "8" * 64,
                                "current": "9" * 64}},
            permission_preflight=None, active_job=None, active_check=None)
        status = orc.status_run(self.run_id)
        self.assertIsNone(status["route_refusal"])
        self.assertEqual(status["next_action"], "orchestrator_resume")
        self.assertNotIn("historical", status["status_line"]["detail"])
        self.assertTrue(artifact.is_file())
        # Conflicting repair records are ambiguous, not proof of repair.
        state = orc.load(self.run_id)[1]
        state["migration_routing_pins"] = {
            "implementer": {"previous": rejected, "current": observed}}
        state["role_switches"] = [{
            "role": "implementer", "selected_route": "primary",
            "refresh_binding": True,
            "previous_routing_fingerprint": "8" * 64,
            "proposed_routing_fingerprint": observed}]
        orc.save(self.folder, state)
        ambiguous = orc.status_run(self.run_id)
        self.assertIsNone(ambiguous["route_refusal"])
        self.assertNotIn("historical", ambiguous["status_line"]["detail"])

    def test_pre_patch_route_refusal_yields_to_a_later_blocker(self):
        route = orc.model_route(self.cfg, "codex", "implementer",
                                project=self.project)
        observed = route["routing_fingerprint"]
        rejected = "7" * 64
        record, artifact, _detail = self._legacy_route_rejection(
            rejected=rejected, observed=observed)
        self._rewrite(
            status="blocked", phase="implement",
            pause_reason="Verification ownership is unresolved",
            model_routes={"implementer": route},
            preflight_rejection=record,
            migration_routing_pins={
                "implementer": {"previous": rejected, "current": observed}},
            permission_preflight=None, active_job=None, active_check=None)
        status = orc.status_run(self.run_id)
        self.assertIsNone(status["route_refusal"])
        self.assertNotIn("historical", status["status_line"]["detail"])
        self.assertEqual(status["next_action"], "orchestrator_resume")
        self.assertTrue(artifact.is_file())

    def test_fallback_route_binding_action_targets_the_fallback_slot(self):
        fallback = self._bound_reviewer_route()
        stale_fallback = dict(fallback, routing_fingerprint="a" * 64)
        primary = self._bound_reviewer_route(effort="low")
        primary["fallback_route"] = stale_fallback
        self._historical_reviewer_refusal(legacy=False)
        self._rewrite(
            model_routes={"reviewer": primary},
            worker_fallback_authorization={
                "role": "reviewer",
                "route_sha256": orc.route_authorization_sha(stale_fallback),
                "role_generation": 0, "limit": "one dispatch"})
        resumed = orc.resume_run(self.run_id)
        self.assertEqual(resumed["status"], "blocked")
        status = orc.status_run(self.run_id)
        action = status["next_action"]
        self.assertTrue(action.startswith("operator: "), status)
        self.assertIn("switch-role", action)
        self.assertIn("--fallback", action)
        self.assertIn("--role reviewer", action)
        self.assertNotIn("authorize-route", action)
        spec = orc._route_preview_spec("reviewer", stale_fallback)
        with patch.object(orc, "model_catalogue",
                          return_value=self._refresh_catalogue()):
            preview = orc.preview_role_switch(
                self.run_id, "reviewer", spec, fallback=True)
        self.assertTrue(preview["same_selection"])
        self.assertEqual(preview["selected_route"], "fallback")
        with patch.object(orc, "model_catalogue",
                          return_value=self._refresh_catalogue()), \
                patch.object(orc.sys.stdin, "isatty", return_value=True):
            applied = orc.switch_role_run(
                self.run_id, "reviewer", spec,
                preview["expected_confirmation"],
                refresh_binding=True, fallback=True)
        self.assertTrue(applied["applied"])
        folder, state = orc.load(self.run_id)
        route = state["model_routes"]["reviewer"]
        # The other slot is preserved byte-for-byte.
        self.assertEqual(route["routing_fingerprint"],
                         primary["routing_fingerprint"])
        self.assertEqual(route["effort"], "low")
        self.assertEqual(route["fallback_route"]["routing_fingerprint"],
                         fallback["routing_fingerprint"])
        self.assertEqual(orc._role_generation(state, "reviewer"), 0)
        self.assertEqual(orc._fallback_generation(state, "reviewer"), 1)
        self.assertEqual(applied["record"]["selected_route"], "fallback")
        # The old fallback approval fingerprint cannot silently continue.
        next_status = orc.status_run(self.run_id)
        self.assertIn("approve-worker-fallback", next_status["next_action"])
        self.assertIn(f"--role reviewer", next_status["next_action"])
        self.assertIn(f"--confirm approve-worker-fallback:{self.run_id}",
                      next_status["next_action"])
        self.assertIn("fallback", next_status["next_action"].lower())

    def test_dispatch_refusal_identifies_the_fallback_slot(self):
        observed = self._bound_reviewer_route()
        stale = dict(observed, routing_fingerprint="a" * 64)
        primary = self._bound_reviewer_route(effort="low")
        primary["fallback_route"] = stale
        self._historical_reviewer_refusal(legacy=False)
        self._rewrite(
            status="blocked", phase="review",
            model_routes={"reviewer": primary},
            worker_fallback_authorization={
                "role": "reviewer",
                "route_sha256": orc.route_authorization_sha(stale),
                "role_generation": 0, "limit": "one dispatch"},
            preflight_rejection=None, permission_preflight=None,
            active_job=None, active_check=None)
        self.synthetic_start(attempt="fallback-attempt", stage="review",
                             role="reviewer")
        state = orc.load(self.run_id)[1]
        with patch.object(orc._STAGE_CONTEXT, "attempt", "fallback-attempt",
                          create=True), \
                self.assertRaisesRegex(RuntimeError, "preflight"):
            orc.call_model(self.folder, state, self.cfg, "reviewer", "reviewer",
                           "Review the fallback refusal", self.project,
                           host="codex", route=primary)
        folder, state = orc.load(self.run_id)
        rejection = state["preflight_rejection"]
        self.assertEqual(rejection["reason_code"], "route_pin_mismatch")
        self.assertEqual(rejection["selected_route"], "fallback")
        self.assertEqual(rejection["rejected_routing_fingerprint"], "a" * 64)
        self.assertEqual(rejection["observed_routing_fingerprint"],
                         observed["routing_fingerprint"])
        self.assertFalse(any(
            row.get("activity") == "worker_launched"
            for row in _records(self.folder)))
        status = orc.status_run(self.run_id)
        self.assertEqual(status["route_refusal"]["selected_route"], "fallback")
        self.assertIn("--fallback", status["next_action"])
        self.assertIn("--fallback",
                      status["stage_progress"]["launch"]["blocked_by"]["action"])

    def test_fallback_refresh_fails_closed_when_the_slot_changed(self):
        fallback = self._bound_reviewer_route()
        stale_fallback = dict(fallback, routing_fingerprint="a" * 64)
        primary = self._bound_reviewer_route(effort="low")
        primary["fallback_route"] = stale_fallback
        self._historical_reviewer_refusal(legacy=False)
        self._rewrite(
            model_routes={"reviewer": primary},
            worker_fallback_authorization={
                "role": "reviewer",
                "route_sha256": orc.route_authorization_sha(stale_fallback),
                "role_generation": 0, "limit": "one dispatch"})
        self.assertEqual(orc.resume_run(self.run_id)["status"], "blocked")
        spec = orc._route_preview_spec("reviewer", stale_fallback)
        with patch.object(orc, "model_catalogue",
                          return_value=self._refresh_catalogue()):
            preview = orc.preview_role_switch(
                self.run_id, "reviewer", spec, fallback=True)
        changed = dict(stale_fallback, effort="low")
        self._rewrite(model_routes={"reviewer": {
            **primary, "fallback_route": changed}})
        before = (self.folder / "state.json").read_bytes()
        with patch.object(orc, "model_catalogue",
                          return_value=self._refresh_catalogue()), \
                patch.object(orc.sys.stdin, "isatty", return_value=True):
            with self.assertRaisesRegex(
                    RuntimeError, "same provider|route selection changed|Stale switch"):
                orc.switch_role_run(
                    self.run_id, "reviewer", spec,
                    preview["expected_confirmation"],
                    refresh_binding=True, fallback=True)
        self.assertEqual((self.folder / "state.json").read_bytes(), before)
        self.assertEqual(
            orc.load(self.run_id)[1]["model_routes"]["reviewer"]
            ["fallback_route"]["effort"], "low")

    def test_bound_fallback_route_grant_action_names_the_fallback_slot(self):
        fallback = self._bound_reviewer_route()
        primary = self._bound_reviewer_route(effort="low")
        primary["fallback_route"] = fallback
        self._historical_reviewer_refusal(legacy=False)
        self._rewrite(
            model_routes={"reviewer": primary},
            worker_fallback_authorization={
                "role": "reviewer",
                "route_sha256": orc.route_authorization_sha(fallback),
                "role_generation": orc._role_generation(
                    orc.load(self.run_id)[1], "reviewer"),
                "limit": "one dispatch"})
        resumed = orc.resume_run(self.run_id)
        self.assertEqual(resumed["status"], "blocked")
        status = orc.status_run(self.run_id)
        action = status["next_action"]
        self.assertIn("authorize-route", action)
        self.assertIn("--fallback", action)
        self.assertIn(f"--confirm authorize-route:{self.run_id}", action)
        grant = self._record_route_grant(fallback=True)
        self.assertEqual(grant["selected_route"], "fallback")
        self.assertEqual(
            orc.status_run(self.run_id)["next_action"], "orchestrator_resume")

    def _refresh_catalogue(self):
        return {"state": "confirmed", "source": "test", "models": {
            "opencode-go/deepseek-v4.1-flash": {
                "id": "opencode-go/deepseek-v4.1-flash",
                "provider": "opencode-go",
                "variants": ["low", "high", "max"]}}}

    def test_same_selection_refresh_previews_and_applies_with_operator_gate(self):
        self._historical_reviewer_refusal(legacy=False)
        unbound = self._reviewer_grant_route()
        self._rewrite(model_routes={"reviewer": unbound})
        spec = orc._route_preview_spec("reviewer", unbound)
        before = (self.folder / "state.json").read_bytes()
        with patch.object(orc, "model_catalogue",
                          return_value=self._refresh_catalogue()):
            preview = orc.preview_role_switch(self.run_id, "reviewer", spec)
        self.assertEqual((self.folder / "state.json").read_bytes(), before)
        self.assertFalse(preview["applied"])
        self.assertTrue(preview["same_selection"])
        self.assertIsNone(preview["previous_routing_fingerprint"])
        self.assertRegex(preview["proposed_routing_fingerprint"],
                         r"^[0-9a-f]{64}$")
        with patch.object(orc, "model_catalogue",
                          return_value=self._refresh_catalogue()), \
                patch.object(orc.sys.stdin, "isatty", return_value=True):
            result = orc.switch_role_run(
                self.run_id, "reviewer", spec,
                preview["expected_confirmation"], refresh_binding=True)
        self.assertTrue(result["applied"])
        folder, state = orc.load(self.run_id)
        route = state["model_routes"]["reviewer"]
        self.assertRegex(route["routing_fingerprint"], r"^[0-9a-f]{64}$")
        self.assertEqual(state["role_generations"]["reviewer"], 1)
        self.assertTrue(Path(result["backup"], "state.json").is_file())
        self.assertTrue(any(event.get("event") == "role_switched"
                            for event in _records(self.folder)))
        # The refreshed route now needs its exact grant; Resume is not offered
        # until that grant is recorded.
        status = orc.status_run(self.run_id)
        self.assertIn("authorize-route", status["next_action"])
        self.assertIn(f"--confirm authorize-route:{self.run_id}",
                      status["next_action"])
        # A material change is never covered by the command-scoped opt-in.
        with patch.object(orc, "model_catalogue",
                          return_value=self._refresh_catalogue()), \
                patch.object(orc.sys.stdin, "isatty", return_value=True):
            with self.assertRaisesRegex(RuntimeError, "same provider"):
                orc.switch_role_run(
                    self.run_id, "reviewer", dict(spec, effort="low"),
                    confirmation="switch-role:unused", refresh_binding=True)

    def test_refresh_binding_fails_closed_when_the_saved_route_changed(self):
        self._historical_reviewer_refusal(legacy=False)
        unbound = self._reviewer_grant_route()
        self._rewrite(model_routes={"reviewer": unbound})
        spec = orc._route_preview_spec("reviewer", unbound)
        with patch.object(orc, "model_catalogue",
                          return_value=self._refresh_catalogue()):
            preview = orc.preview_role_switch(self.run_id, "reviewer", spec)
        # The saved selection changes between preview and apply.
        changed = self._bound_reviewer_route(effort="low")
        self._rewrite(model_routes={"reviewer": changed})
        before = (self.folder / "state.json").read_bytes()
        with patch.object(orc, "model_catalogue",
                          return_value=self._refresh_catalogue()), \
                patch.object(orc.sys.stdin, "isatty", return_value=True):
            with self.assertRaisesRegex(
                    RuntimeError, "same provider|route selection changed|Stale switch"):
                orc.switch_role_run(
                    self.run_id, "reviewer", spec,
                    preview["expected_confirmation"], refresh_binding=True)
        self.assertEqual((self.folder / "state.json").read_bytes(), before)
        self.assertEqual(
            orc.load(self.run_id)[1]["model_routes"]["reviewer"]["effort"],
            "low")

    def test_cli_preview_and_refresh_do_not_require_shared_sensitive_flag(self):
        self._historical_reviewer_refusal(legacy=False)
        unbound = self._reviewer_grant_route()
        self._rewrite(model_routes={"reviewer": unbound})
        spec = json.dumps(orc._route_preview_spec("reviewer", unbound))
        cfg = orc.read_json(orc.CONFIG_PATH)
        cfg["authorization"]["sensitive_cli_enabled"] = False
        orc.atomic_json(orc.CONFIG_PATH, cfg)
        # A pre-patch run saved this exact policy identity: the old version-1
        # hash always included the explicitly configured flag.  The upgrade must
        # keep that run current without editing the shared setting just to
        # preview or apply the scoped refresh.
        observed = orc.observe_configuration()
        state = orc.load(self.run_id)[1]
        state["config_sha256"] = observed["raw_sha256"]
        state["config_policy"] = {**observed["policy"],
                                  "source": "run_creation"}
        orc.save(self.folder, state)
        self.assertEqual(orc.state_compatibility(state)["status"], "current")
        out = io.StringIO()
        with patch.object(orc, "model_catalogue",
                          return_value=self._refresh_catalogue()), \
                contextlib.redirect_stdout(out):
            code = orc.main(["switch-role", self.run_id, "--role", "reviewer",
                             "--route", spec])
        self.assertEqual(code, 0)
        preview = json.loads(out.getvalue())
        self.assertTrue(preview["same_selection"])
        # A same-selection apply without the command-scoped opt-in still needs
        # the shared sensitive setting.
        err = io.StringIO()
        with patch.object(orc, "model_catalogue",
                          return_value=self._refresh_catalogue()), \
                patch.object(orc.sys.stdin, "isatty", return_value=True), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(err):
            code = orc.main(["switch-role", self.run_id, "--role", "reviewer",
                             "--route", spec, "--apply",
                             "--confirm", preview["expected_confirmation"]])
        self.assertEqual(code, 2)
        self.assertIn("sensitive_cli_enabled", err.getvalue())
        # The explicit command-scoped opt-in applies the same-selection refresh.
        out = io.StringIO()
        with patch.object(orc, "model_catalogue",
                          return_value=self._refresh_catalogue()), \
                patch.object(orc.sys.stdin, "isatty", return_value=True), \
                contextlib.redirect_stdout(out):
            code = orc.main(["switch-role", self.run_id, "--role", "reviewer",
                             "--route", spec, "--apply", "--refresh-binding",
                             "--confirm", preview["expected_confirmation"]])
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out.getvalue())["applied"])
        # Missing confirmation and a worker context still fail closed.
        with patch.object(orc, "model_catalogue",
                          return_value=self._refresh_catalogue()), \
                patch.object(orc.sys.stdin, "isatty", return_value=True):
            with self.assertRaisesRegex(RuntimeError, "Confirmation mismatch"):
                orc.switch_role_run(self.run_id, "reviewer", json.loads(spec),
                                    confirmation="wrong",
                                    refresh_binding=True)
        with patch.object(orc, "model_catalogue",
                          return_value=self._refresh_catalogue()), \
                patch.object(orc.sys.stdin, "isatty", return_value=True), \
                patch.dict(os.environ, {"ABDULLAH_RUN_ID": self.run_id}):
            with self.assertRaisesRegex(RuntimeError, "model-owned worker"):
                orc.switch_role_run(self.run_id, "reviewer", json.loads(spec),
                                    confirmation="switch-role:unused",
                                    refresh_binding=True)
        # An active or uncertain attempt keeps its existing guard.
        self._rewrite(active_job={"id": "busy", "status": "running"})
        with patch.object(orc.sys.stdin, "isatty", return_value=True):
            with self.assertRaisesRegex(RuntimeError, "active job"):
                orc.switch_role_run(self.run_id, "reviewer",
                                    orc._route_preview_spec("reviewer", unbound),
                                    refresh_binding=True)

    def test_expired_check_owner_is_reconciled_not_observed(self):
        commands = [["python3", "-m", "unittest"]]
        dead = dead_process_identity()
        self.synthetic_start(attempt="stale-owner", boot_id="another-boot",
                             monotonic_started=1.0)
        state = self._rewrite(
            status="running", phase="verify", active_job=None,
            active_check={"id": "check-1", "argv": commands[0],
                          "pid": dead["pid"],
                          "pid_start": None,
                          "pgid": dead["pgid"], "sid": dead["sid"]},
            check_progress={"identity": {"argv": commands},
                            "evidence": {"commands": [{"argv": commands[0]}]}})
        snapshot = self.snapshot()
        launch = snapshot["launch"]
        self.assertEqual(launch["state"], "blocked", launch)
        self.assertEqual(launch["actor"], "operator")
        self.assertEqual(launch["next_action"], "orchestrator_reconcile")
        self.assertIn("expired or unproven", launch["statement"])
        self.assertNotIn("supervisor check running", launch["statement"])
        self.assertEqual(snapshot["ownership"], "stale")
        self.assertEqual(snapshot["next_action"], "orchestrator_reconcile")
        self.assertEqual(orc.next_action_for(state), "orchestrator_reconcile")
        text = "\n".join(orc._viewer_lines(state, snapshot))
        self.assertIn("next: orchestrator_reconcile", text)
        self.assertNotIn("check running · no model", text)
        # A legacy PID without a trustworthy start time is unproven, not live.
        state = self._rewrite(
            status="running", phase="verify", active_job=None,
            active_check={"id": "check-2", "argv": commands[0],
                          "pid": os.getpid()},
            check_progress={"identity": {"argv": commands},
                            "evidence": {"commands": []}})
        unproven = self.snapshot()
        self.assertEqual(unproven["launch"]["state"], "blocked")
        self.assertIn("expired or unproven", unproven["launch"]["statement"])
        self.assertEqual(orc.next_action_for(state), "orchestrator_reconcile")

    def test_persisted_launched_failure_survives_cleared_active_job(self):
        self.synthetic_start()
        jobdir = self.folder / "jobs" / "impl-failed"
        jobdir.mkdir(parents=True)
        orc.atomic_json(jobdir / "execution.json", {"returncode": 1})
        job = {"id": "impl-failed", "kind": "implementer", "status": "failed",
               "path": str(jobdir), "error": "failed: implementer exited 1"}
        _append(self.folder, {"event": "stage_activity",
                              "activity": "worker_launched",
                              "attempt": "synthetic0001", "job_id": "impl-failed"})
        _append(self.folder, {"event": "stage_end", "stage": "implement",
                              "attempt": "synthetic0001", "elapsed_seconds": 4.2,
                              "outcome": "paused",
                              "error": job["error"],
                              "next_action": "orchestrator_resume"})
        state = self._rewrite(status="blocked", pause_reason=job["error"],
                              active_job=None, failed_jobs=[job])
        snapshot = self.snapshot()
        launch = snapshot["launch"]
        self.assertEqual(launch["state"], "blocked")
        self.assertTrue(launch["worker_started"])
        self.assertIn("worker launched", launch["statement"])
        self.assertIn("implementer exited 1", launch["statement"])
        self.assertEqual(launch["next_action"], "orchestrator_resume")
        text = "\n".join(orc._viewer_lines(state, snapshot))
        self.assertIn("worker launched", text)
        self.assertIn("implementer exited 1", text)
        self.assertIn("next: orchestrator_resume", text)

    def test_bare_failure_json_is_not_launch_evidence(self):
        jobdir = self.folder / "jobs" / "impl-spawn-failed"
        jobdir.mkdir(parents=True)
        orc.atomic_json(jobdir / "failure.json", {"error": "spawn failed"})
        job = {"id": "impl-spawn-failed", "status": "failed",
               "path": str(jobdir), "error": "spawn failed"}
        self.assertFalse(orc._attempt_was_launched(job))
        self.synthetic_start()
        state = self._rewrite(status="blocked", pause_reason="spawn failed",
                              active_job=job)
        launch = self.snapshot()["launch"]
        self.assertEqual(launch["state"], "blocked")
        self.assertFalse(launch["worker_started"])
        self.assertIn("worker not launched", launch["statement"])
        orc.atomic_json(jobdir / "execution.json", {"returncode": 1})
        self.assertTrue(orc._attempt_was_launched(job))

    def test_persisted_process_identity_is_launch_evidence_after_cleanup(self):
        jobdir = self.folder / "jobs" / "impl-identity-only"
        jobdir.mkdir(parents=True)
        orc.atomic_json(jobdir / "failure.json", {"error": "worker exited 1"})
        dead = dead_process_identity()
        job = {"id": "impl-identity-only", "status": "failed",
               "path": str(jobdir), "error": "worker exited 1",
               "pid": dead["pid"], "pid_start": None,
               "pgid": dead["pgid"], "sid": dead["sid"]}
        self.assertFalse((jobdir / "execution.json").exists())
        self.assertFalse((jobdir / "launch.json").exists())
        # A persisted process identity proves the child existed even when no
        # launch or execution file survives; a bare spawn failure is still not
        # launch evidence.
        self.assertTrue(orc._attempt_was_launched(job))
        nested = {"id": "impl-process-only", "status": "failed",
                  "path": str(jobdir),
                  "process": {"pid": dead["pid"], "pid_start": None,
                              "pgid": dead["pgid"], "sid": dead["sid"]}}
        self.assertTrue(orc._attempt_was_launched(nested))
        self.assertFalse(orc._attempt_was_launched({"id": "no-evidence",
                                                    "path": str(jobdir)}))

    def test_uncertain_check_is_blocked_not_reported_running(self):
        commands = [["python3", "-m", "unittest"]]
        state = self._rewrite(
            status="uncertain", phase="verify", active_job=None,
            pause_reason="check containment is unproven",
            active_check={"id": "check-1", "argv": commands[0],
                          "status": "uncertain",
                          "interrupt_gate": ["escaped process remains"]},
            check_progress={"identity": {"argv": commands},
                            "evidence": {"commands": []}})
        snapshot = self.snapshot()
        launch = snapshot["launch"]
        self.assertEqual(launch["state"], "blocked", launch)
        self.assertEqual(launch["actor"], "operator")
        self.assertEqual(launch["next_action"], "orchestrator_reconcile")
        self.assertIn("ownership is unresolved", launch["statement"])
        self.assertNotIn("check running", launch["statement"])
        text = "\n".join(orc._viewer_lines(state, snapshot))
        self.assertIn("no model is active", text)
        self.assertIn("next: orchestrator_reconcile", text)

    def test_live_check_next_action_is_observation_not_reconcile(self):
        commands = [["python3", "-m", "unittest"], ["git", "diff", "--check"]]
        state = self._rewrite(
            status="running", phase="verify", active_job=None,
            active_check={"id": "check-1", "argv": commands[0],
                          **_check_identity()},
            check_progress={"identity": {"argv": commands},
                            "evidence": {"commands": [{"argv": commands[0]}]}})
        snapshot = self.snapshot()
        launch = snapshot["launch"]
        self.assertEqual(launch["next_action"], "orchestrator_status")
        self.assertEqual(orc.next_action_for(state), "orchestrator_status")
        self.assertEqual(launch["check"],
                         {"ordinal": 2, "total": 2, "completed": 1})
        self.assertIn("check 2/2", launch["statement"])
        self.assertIn("next: verification result", launch["statement"])
        message = orc.stage_progress_message(snapshot)
        self.assertIn("check 2/2", message)
        self.assertIn("actor: supervisor", message)
        self.assertIn("next: orchestrator_status", message)
        self.assertLessEqual(len(message), 240)


class CombinedLegacyRouteRecoveryTests(ProgressFixture):
    """Actual legacy refusal shape through one disposable lifecycle."""

    def _legacy_record(self, folder, role, rejected, observed):
        job_id = "a01697d341c7"
        artifact = folder / "jobs" / f"{role}-{job_id}" / \
            f"preflight-{job_id}.json"
        artifact.parent.mkdir(parents=True, exist_ok=True)
        detail = (
            f"pinned OpenCode provider routing material changed for role "
            f"{role!r} (rejected {rejected[:12]}…, observed {observed[:12]}…); "
            "preview and refresh this exact saved selection instead of silently "
            "rerouting or migrating an otherwise compatible run")
        record = {
            "version": 1, "role": role, "provider": "opencode",
            "worker_provider": "opencode-go",
            "model": "opencode-go/deepseek-v4.1-flash",
            "billing": "go", "classification": "unknown", "ok": False,
            "reasons": [detail], "warnings": [],
            "current_routing_fingerprint": observed,
            "route_sha256": "e" * 64, "checked_at": "2026-11-30T15:24:35Z",
            "kind": role, "job_id": job_id, "decision": "preflight_rejected",
            "active_job_created": False, "model_calls_counted": False,
            "path": str(artifact)}
        artifact.write_text(json.dumps(record))
        return record, artifact, detail

    def _count_history(self, role):
        path = self.root / "progress-history"
        if not path.exists():
            return 0
        return path.read_text().splitlines().count(role)

    def test_combined_legacy_route_recovery_and_new_material_refusal(self):
        # Plan with the real fake Architect; then stop at the exact durable
        # v1.2.4 boundary: one historical Implementer refusal, a later matching
        # migration, and material B pinned.
        self.stage()
        folder, state = orc.load(self.run_id)
        self.assertEqual(state["phase"], "implement")
        route = state["model_routes"]["implementer"]
        observed = route["routing_fingerprint"]
        rejected = "7" * 64
        record, artifact, detail = self._legacy_record(
            folder, "implementer", rejected, observed)
        state.update({
            "status": "blocked",
            "pause_reason": ("Route binding repaired by migration; resume the "
                             "run to revalidate the pending stage."),
            "preflight_rejection": record,
            "migration_routing_pins": {
                "implementer": {"previous": rejected, "current": observed}},
            "migrated_at": "2026-11-30T20:14:56Z",
            "permission_preflight": None, "permission_blocked": None,
            "active_job": None, "active_check": None})
        orc.save(folder, state)
        _append(folder, {"event": "preflight_rejected",
                         "job_id": record["job_id"], "role": "implementer",
                         "reason_code": "unknown",
                         "reasons": record["reasons"]})
        _append(folder, {"event": "state_migrated",
                         "route_source": "recorded_routes",
                         "pins": {"implementer": {
                             "previous": rejected, "current": observed}}})

        status = orc.status_run(self.run_id)
        self.assertEqual(status["next_action"], "orchestrator_resume")
        self.assertEqual(status["route_refusal"]["state"], "repaired")
        self.assertEqual(status["route_refusal"]["rejected_routing_fingerprint"],
                         rejected)
        self.assertEqual(status["route_refusal"]["observed_routing_fingerprint"],
                         observed)
        self.assertIn("historical", orc.recap_run(
            self.run_id, detail="developer")["text"])
        self.assertTrue(artifact.is_file())

        # Fork the same boundary with newer material C on a disposable copy.
        branch_id = self.run_id + "c"
        branch_folder = self.runs / branch_id
        project_c = self.root / "project-c"
        shutil.copytree(self.project, project_c)
        shutil.copytree(folder, branch_folder)
        branch = orc.read_json(branch_folder / "state.json")
        branch.update({"id": branch_id, "project": str(project_c)})
        branch.pop("project_lease", None)
        orc.save(branch_folder, branch)
        real_fingerprint = orc.routing_fingerprint
        newer = "c" * 64
        history_before = self._count_history("implementer")

        def changed_material(route_value, cfg=None, project=None, **kwargs):
            if kwargs.get("role") == "implementer":
                return newer
            return real_fingerprint(route_value, cfg, project, **kwargs)

        with patch.object(orc, "routing_fingerprint",
                          side_effect=changed_material):
            resumed_c = orc.resume_run(branch_id)
            self.assertEqual(resumed_c["status"], "running")
            refused = orc.stage_run(branch_id)
        self.assertEqual(refused["status"], "blocked", refused)
        self.assertEqual(self._count_history("implementer"), history_before)
        branch = orc.read_json(branch_folder / "state.json")
        rejection = branch["preflight_rejection"]
        self.assertEqual(rejection["reason_code"], "route_pin_mismatch")
        self.assertEqual(rejection["rejected_routing_fingerprint"], observed)
        self.assertEqual(rejection["observed_routing_fingerprint"], newer)
        self.assertFalse(rejection["active_job_created"])
        new_artifact = Path(rejection["path"])
        self.assertTrue(new_artifact.is_file())
        self.assertEqual(json.loads(new_artifact.read_text())
                         ["observed_routing_fingerprint"], newer)
        branch_events = [event for event in _records(branch_folder)
                         if event.get("event") == "preflight_rejected"]
        self.assertEqual(len(branch_events), 2)
        self.assertNotEqual(branch_events[-1]["job_id"], record["job_id"])
        branch_status = orc.status_run(branch_id)
        self.assertEqual(branch_status["route_refusal"]["state"], "current")
        self.assertIn("switch-role", branch_status["next_action"])
        self.assertEqual(branch_status["route_refusal"]
                         ["observed_routing_fingerprint"], newer)

        # Follow the advertised Resume on the repaired boundary and carry the
        # single permitted Implementer through checks, review and acceptance.
        self.assertEqual(orc.resume_run(self.run_id)["status"], "running")
        results = [self.stage()]  # Implement, permitted material B
        self.assertEqual(results[-1]["stage"], "implement")
        self.assertNotEqual(results[-1]["status"], "blocked", results[-1])
        for _expected in ("verify", "review", "accept"):
            results.append(self.stage())
        self.assertEqual([item["stage"] for item in results],
                         ["implement", "verify", "review", "accept"])
        self.assertEqual(results[-1]["status"], "complete", results[-1])
        self.assertEqual(self._count_history("implementer"), 1)
        self.assertEqual(self._count_history("reviewer"), 1)
        self.assertEqual(self._count_history("decision"), 1)
        folder, state = orc.load(self.run_id)
        self.assertEqual(state["status"], "complete")
        self.assertEqual(state["preflight_rejection"]["path"], str(artifact))
        self.assertEqual(json.loads(artifact.read_text())["classification"],
                         "unknown")
        self.assertEqual(len([event for event in _records(folder)
                              if event.get("event") == "preflight_rejected"]), 1)
        self.assertTrue(any(event.get("event") == "state_migrated"
                            for event in _records(folder)))
        self.assertEqual(state["migration_routing_pins"]["implementer"],
                         {"previous": rejected, "current": observed})


if __name__ == "__main__":
    unittest.main()
