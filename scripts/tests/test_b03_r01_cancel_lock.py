"""B03-R01: MCP cancellation lands while the stage owns the run lock.

A stage holds ``supervisor.lock`` for its whole attempt.  An attempt-scoped
stop request is therefore published lock-free (atomic replace guarded only by
the short control lock) and consumed by that exact attempt; the run lock is
only needed to finalize durable custody once the stage yields.

These tests drive the real stdio reader with an admitted cooperative fake
stage that holds the real run lock, then cancel through JSON-RPC.
"""
from __future__ import annotations

import io
import json
import os
import queue
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import test_orchestrator as baseline

orc = baseline.orc


class FeedStream:
    """Blocking line stream the test can feed while mcp_serve is running."""

    def __init__(self):
        self.queue = queue.Queue()

    def send(self, message):
        self.queue.put(json.dumps(message, ensure_ascii=False) + "\n")

    def close(self):
        self.queue.put(None)

    def __iter__(self):
        return self

    def __next__(self):
        item = self.queue.get(timeout=10)
        if item is None:
            raise StopIteration
        return item

    def reconfigure(self, **kwargs):
        pass


def responses(outstream):
    parsed = []
    for line in outstream.getvalue().decode("utf-8").splitlines():
        if not line.strip():
            continue
        try:
            parsed.append(json.loads(line))
        except ValueError:
            continue
    return parsed


def wait_for(predicate, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class HeldLockCancelDeliveryTests(unittest.TestCase):
    def setUp(self):
        baseline.ControlTests.setUp(self)
        # A lock-free publish may hand custody to a background finalizer.
        # Join it before the temporary run directory is removed.
        self.addCleanup(orc._join_attempt_finalizers, 10)

    tearDown = baseline.ControlTests.tearDown

    def _serve(self):
        self.out = io.BytesIO()
        self.instream = FeedStream()
        self.server = threading.Thread(
            target=orc.mcp_serve, args=(self.instream, self.out), daemon=True)
        self.server.start()
        self.addCleanup(self._stop_server)

    def _stop_server(self):
        try:
            self.instream.close()
        except Exception:
            pass
        self.server.join(timeout=5)

    def _stage_call(self, request_id, run_id=None):
        self.instream.send({
            "jsonrpc": "2.0", "id": request_id, "method": "tools/call",
            "params": {"name": "orchestrator_stage",
                       "arguments": {"run_id": run_id or self.state["id"]}}})

    def _cancel(self, request_id):
        self.instream.send({"jsonrpc": "2.0",
                            "method": "notifications/cancelled",
                            "params": {"requestId": request_id}})

    def _fake_stage(self, folder, attempt, *, admitted=None, entered=None,
                    admit_gate=None, poll_seconds=4.0, lock_blocking=False):
        """Cooperative stage that owns the real run lock for its attempt."""
        observations = {"observed": False, "observed_at": None,
                        "finished_at": None}

        def stage(run_id, expected_phase=None, on_admit=None):
            with orc.exclusive(folder, blocking=lock_blocking):
                current_folder, state = orc.load(run_id)
                identity = orc.process_identity(os.getpid()) or {}
                orc.journal_event(
                    current_folder, state, "stage_start", stage="plan",
                    role="architect", attempt=attempt,
                    boot_id=orc._boot_identity(), owner_pid=os.getpid(),
                    owner_pid_start=identity.get("pid_start"),
                    monotonic_started=time.monotonic())
                orc._STAGE_CONTEXT.attempt = attempt
                if entered is not None:
                    entered.set()
                if admit_gate is not None:
                    admit_gate.wait(10)
                if on_admit is not None:
                    on_admit({"attempt": attempt, "stage": "plan",
                              "role": "architect", "run_id": run_id})
                if admitted is not None:
                    admitted.set()
                deadline = time.monotonic() + poll_seconds
                while time.monotonic() < deadline:
                    if orc._run_cancel_requested(current_folder, attempt):
                        observations["observed"] = True
                        observations["observed_at"] = time.monotonic()
                        break
                    time.sleep(0.02)
                if observations["observed"]:
                    current_folder, state = orc.load(run_id)
                    orc.pause_with(current_folder, state,
                                   "cancelled by test", "paused")
                # The real stage consumes only its own record on the way out.
                consume = getattr(orc, "consume_attempt_control", None)
                if consume is not None:
                    consume(current_folder, attempt)
                current_folder, state = orc.load(run_id)
                orc.journal_event(
                    current_folder, state, "stage_end", attempt=attempt,
                    outcome=("cancelled" if observations["observed"]
                             else "complete"),
                    elapsed_seconds=0.0)
                orc._STAGE_CONTEXT.attempt = None
                observations["finished_at"] = time.monotonic()
            return {"ok": True, "attempt": attempt,
                    "observed": observations["observed"]}

        return stage, observations

    def _batch_reply(self, ids):
        for item in responses(self.out):
            if not isinstance(item, list):
                continue
            seen = [entry.get("id") for entry in item if isinstance(entry, dict)]
            if all(value in seen for value in ids):
                return item
        return None

    def test_cancel_is_delivered_while_the_stage_holds_the_run_lock(self):
        admitted = threading.Event()
        stage, obs = self._fake_stage(self.rundir, "attempt-held",
                                      admitted=admitted)
        with patch.object(orc, "stage_run", side_effect=stage):
            self._serve()
            self._stage_call(11)
            self.assertTrue(admitted.wait(5), "stage was never admitted")
            # The stage owns the real run lock; the reader still answers.
            self.instream.send({"jsonrpc": "2.0", "id": 90, "method": "ping"})
            self.assertTrue(wait_for(
                lambda: any(item.get("id") == 90
                            for item in responses(self.out))))

            cancelled_at = time.monotonic()
            self._cancel(11)
            self.assertTrue(
                wait_for(lambda: obs["observed"], timeout=2.0),
                "the admitted attempt never observed the stop request")
            self.assertLess(obs["observed_at"] - cancelled_at, 2.0)
            # It finishes before releasing the lock naturally.
            self.assertTrue(wait_for(lambda: obs["finished_at"] is not None,
                                     timeout=3.0))
            self.assertTrue(wait_for(
                lambda: any(item.get("id") == 11
                            for item in responses(self.out)), timeout=3.0))

        self.assertEqual(orc.control(self.rundir), "run")
        folder, state = orc.load(self.state["id"])
        self.assertEqual(state["status"], "paused")
        # The scoped request died with its attempt.
        self.assertFalse(orc._run_cancel_requested(self.rundir, "attempt-later"))
        self.assertFalse(
            orc._attempt_stop_path(self.rundir, "attempt-held").exists())
        # Attempt custody never touched the operator's run-wide control.
        record = json.loads(
            (self.rundir / "control.json").read_text(encoding="utf-8"))
        self.assertEqual(record, {"action": "run"})

    def test_eof_cleans_up_without_waiting_on_the_held_lock(self):
        admitted = threading.Event()
        stage, obs = self._fake_stage(self.rundir, "attempt-eof",
                                      admitted=admitted)
        with patch.object(orc, "stage_run", side_effect=stage):
            self._serve()
            self._stage_call(12)
            self.assertTrue(admitted.wait(5), "stage was never admitted")
            closed_at = time.monotonic()
            self.instream.close()
            self.server.join(timeout=3)
            self.assertFalse(self.server.is_alive(),
                             "the reader blocked on the held run lock at EOF")
            self.assertLess(time.monotonic() - closed_at, 2.0)
            self.assertTrue(wait_for(lambda: obs["observed"], timeout=3.0))
            self.assertTrue(wait_for(lambda: obs["finished_at"] is not None,
                                     timeout=3.0))

        self.assertEqual(orc.control(self.rundir), "run")
        self.assertEqual(orc.load(self.state["id"])[1]["status"], "paused")

    def test_cancel_during_admission_binds_the_admitted_attempt(self):
        entered = threading.Event()
        gate = threading.Event()
        admitted = threading.Event()
        stage, obs = self._fake_stage(self.rundir, "attempt-admitting",
                                      entered=entered, admit_gate=gate,
                                      admitted=admitted)
        with patch.object(orc, "stage_run", side_effect=stage):
            self._serve()
            self._stage_call(13)
            self.assertTrue(entered.wait(5))
            self.assertFalse(admitted.is_set())
            # Cancellation arrives before on_admit registers the attempt: it is
            # remembered and bound once admission actually owns the stage.
            self._cancel(13)
            time.sleep(0.15)
            self.assertFalse(obs["observed"])
            self.assertFalse(orc._run_cancel_requested(self.state["id"]))
            gate.set()
            self.assertTrue(
                wait_for(lambda: obs["observed"], timeout=2.0),
                "cancellation remembered before admission was never delivered")
            self.assertTrue(wait_for(lambda: obs["finished_at"] is not None,
                                     timeout=3.0))

    def test_a_later_attempt_never_inherits_the_stop_request(self):
        admitted = threading.Event()
        stage_a, obs_a = self._fake_stage(self.rundir, "attempt-a",
                                         admitted=admitted)
        stage_b, obs_b = self._fake_stage(self.rundir, "attempt-b",
                                          poll_seconds=0.5,
                                          lock_blocking=True)
        calls = {"count": 0}

        def dispatch(run_id, expected_phase=None, on_admit=None):
            calls["count"] += 1
            if calls["count"] == 1:
                return stage_a(run_id, expected_phase, on_admit)
            return stage_b(run_id, expected_phase, on_admit)

        with patch.object(orc, "stage_run", side_effect=dispatch):
            self._serve()
            self._stage_call(15)
            self.assertTrue(admitted.wait(5))
            self._cancel(15)
            self.assertTrue(wait_for(lambda: obs_a["observed"], timeout=2.0))
            self.assertTrue(wait_for(lambda: obs_a["finished_at"] is not None,
                                     timeout=3.0))
            folder, state = orc.load(self.state["id"])
            state["status"] = "running"
            state["pause_reason"] = None
            orc.save(folder, state)
            self.assertEqual(orc.control(self.rundir), "run")

            self._stage_call(16)
            self.assertTrue(wait_for(lambda: obs_b["finished_at"] is not None,
                                     timeout=3.0))

        self.assertFalse(obs_b["observed"],
                         "a later attempt inherited the previous cancellation")

    def test_a_contender_stage_call_never_receives_the_owned_cancel(self):
        admitted = threading.Event()
        stage_a, obs_a = self._fake_stage(self.rundir, "attempt-owner",
                                         admitted=admitted)

        def contender(run_id, expected_phase=None, on_admit=None):
            with orc.exclusive(self.rundir):
                return {"ok": True, "unexpected": True}

        calls = {"count": 0}

        def dispatch(run_id, expected_phase=None, on_admit=None):
            calls["count"] += 1
            if calls["count"] == 1:
                return stage_a(run_id, expected_phase, on_admit)
            return contender(run_id, expected_phase, on_admit)

        with patch.object(orc, "stage_run", side_effect=dispatch):
            self._serve()
            self._stage_call(17)
            self.assertTrue(admitted.wait(5))
            # A second stage call contends for the held run lock and never
            # admits; cancelling it must publish nothing.
            self._stage_call(18)
            self.assertTrue(wait_for(
                lambda: any(item.get("id") == 18
                            for item in responses(self.out)), timeout=3.0))
            self._cancel(18)
            time.sleep(0.2)
            self.assertEqual(orc.control(self.rundir), "run")
            self._cancel(17)
            self.assertTrue(wait_for(lambda: obs_a["observed"], timeout=2.0))
            self.assertTrue(wait_for(lambda: obs_a["finished_at"] is not None,
                                     timeout=3.0))

    def test_contending_stage_returns_typed_pending_observation(self):
        admitted = threading.Event()
        stage, obs = self._fake_stage(self.rundir, "attempt-pending",
                                      admitted=admitted)
        with patch.object(orc, "stage_run", side_effect=stage):
            self._serve()
            self._stage_call(20)
            self.assertTrue(admitted.wait(5), "stage was never admitted")
            # A second stage call cannot join the owned invocation.  It must
            # surface a typed pending observation, not a bare error and not a
            # duplicate dispatch.
            self._stage_call(21)
            self.assertTrue(wait_for(
                lambda: any(item.get("id") == 21
                            for item in responses(self.out)), timeout=5.0))
            reply = next(item for item in responses(self.out)
                         if item.get("id") == 21)
            result = reply["result"]
            self.assertFalse(result.get("isError"))
            payload = json.loads(result["content"][0]["text"])
            self.assertTrue(payload["ok"])
            self.assertTrue(payload["pending"])
            self.assertTrue(payload["retryable"])
            self.assertEqual(payload["run_id"], self.state["id"])
            self.assertEqual(payload["next_action"], "orchestrator_status")
            self.assertFalse(payload["final_allowed"])
            self.assertEqual(payload["stage_progress"]["attempt_id"],
                             "attempt-pending")
            self._cancel(20)
            self.assertTrue(wait_for(lambda: obs["observed"], timeout=2.0))
            self.assertTrue(wait_for(lambda: obs["finished_at"] is not None,
                                     timeout=3.0))


        admitted = threading.Event()
        stage, obs = self._fake_stage(self.rundir, "attempt-owned",
                                      admitted=admitted)
        with patch.object(orc, "stage_run", side_effect=stage):
            self._serve()
            self._stage_call(19)
            self.assertTrue(admitted.wait(5))
            # The operator CLI writes a run-wide stop (no attempt identity).
            orc.atomic_json(self.rundir / "control.json", {
                "action": "pause",
                "interrupt": {"reason": "user pressed interrupt",
                              "at": orc.now()}})

            result = orc.interrupt_run(self.state["id"],
                                       "host cancelled the foreground call",
                                       expected_attempt="attempt-owned")
            self.assertTrue(result.get("accepted"), result)
            self.assertEqual(result.get("ignored"), "run_wide_control")
            record = json.loads(
                (self.rundir / "control.json").read_text(encoding="utf-8"))
            self.assertNotIn("attempt", record)
            self.assertEqual(record["interrupt"]["reason"],
                             "user pressed interrupt")

            self.assertTrue(wait_for(lambda: obs["observed"], timeout=2.0))
            self.assertTrue(wait_for(lambda: obs["finished_at"] is not None,
                                     timeout=3.0))

        record = json.loads(
            (self.rundir / "control.json").read_text(encoding="utf-8"))
        self.assertNotIn("attempt", record)
        self.assertEqual(record["action"], "pause")

    def test_attempt_stop_publishes_without_waiting_for_the_run_lock(self):
        holder_ready = threading.Event()
        release = threading.Event()

        def hold():
            with orc.exclusive(self.rundir):
                holder_ready.set()
                release.wait(10)

        holder = threading.Thread(target=hold, daemon=True)
        holder.start()
        self.assertTrue(holder_ready.wait(3))
        identity = orc.process_identity(os.getpid()) or {}
        folder, state = orc.load(self.state["id"])
        orc.journal_event(
            folder, state, "stage_start", stage="plan", role="architect",
            attempt="attempt-blocked", boot_id=orc._boot_identity(),
            owner_pid=os.getpid(),
            owner_pid_start=identity.get("pid_start"),
            monotonic_started=time.monotonic())
        started = time.monotonic()
        try:
            result = orc.interrupt_run(
                self.state["id"], "host cancelled the foreground call",
                expected_attempt="attempt-blocked")
        finally:
            release.set()
            holder.join(5)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 2.0,
                        "attempt stop waited for the long-held run lock")
        self.assertTrue(result.get("accepted"), result)
        record = json.loads(
            orc._attempt_stop_path(self.rundir, "attempt-blocked")
            .read_text(encoding="utf-8"))
        self.assertEqual(record["attempt"], "attempt-blocked")
        self.assertEqual(record["source"], "mcp_cancel")
        self.assertEqual(record["action"], "pause")
        # Attempt custody never writes the run-wide control record.
        self.assertEqual(orc.control(self.rundir), "run")

    def test_batch_framed_stage_call_is_admitted_and_cancellable(self):
        for index, revision in enumerate(orc.MCP_SUPPORTED_PROTOCOLS):
            with self.subTest(revision=revision):
                run_id = f"test-batch-{index}"
                folder = Path(orc.DEFAULT_STATE) / run_id
                folder.mkdir(parents=True, exist_ok=True)
                state = dict(self.state)
                state["id"] = run_id
                orc.save(folder, state)
                orc.atomic_json(folder / "control.json", {"action": "run"})

                admitted = threading.Event()
                stage, obs = self._fake_stage(folder, "attempt-batch",
                                              admitted=admitted)
                with patch.object(orc, "stage_run", side_effect=stage):
                    self._serve()
                    self.instream.send({
                        "jsonrpc": "2.0", "id": 0, "method": "initialize",
                        "params": {"protocolVersion": revision}})
                    self.instream.send([
                        {"jsonrpc": "2.0", "id": 20, "method": "ping"},
                        {"jsonrpc": "2.0", "id": 21, "method": "tools/call",
                         "params": {"name": "orchestrator_stage",
                                    "arguments": {"run_id": run_id}}},
                    ])
                    self.assertTrue(admitted.wait(5),
                                    "batch stage call was never admitted")
                    self._cancel(21)
                    self.assertTrue(wait_for(lambda: obs["observed"],
                                             timeout=2.0))
                    found = {}

                    def capture_reply():
                        found["reply"] = self._batch_reply([20, 21])
                        return found["reply"] is not None

                    self.assertTrue(wait_for(capture_reply, timeout=3.0))
                    framed = found.get("reply")
                    self.assertIsNotNone(framed)
                    self.assertEqual([entry.get("id") for entry in framed],
                                     [20, 21])
                    self.assertFalse(framed[1]["result"].get("isError"))
                    self.instream.close()
                    self.server.join(timeout=3)
                self.assertEqual(orc.control(folder), "run")


if __name__ == "__main__":
    unittest.main()
