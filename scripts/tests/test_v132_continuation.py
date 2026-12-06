"""v1.3.2 durable continuation: chat-independent automatic progression.

The tests start the same per-run owner that ``orchestrator_start`` starts for
normal automatic runs, use disposable fake CLIs and a real verification pass,
and never ask an operator to resume a proven transient Reviewer reset.
"""
from __future__ import annotations

import os
import time
import unittest
from unittest.mock import patch

import test_orchestrator as baseline

orc = baseline.orc

FAKE_CLI = r'''#!/usr/bin/env python3
import json, os, pathlib, sys, time
args = sys.argv[1:]
name = pathlib.Path(sys.argv[0]).name
if '--version' in args:
    print('1.18.35'); sys.exit(0)
history = pathlib.Path(os.environ['FAKE_HISTORY'])
if name == 'codex':
    output = pathlib.Path(args[args.index('--output-last-message') + 1])
    kind = output.parent.name.split('-')[0]
    with history.open('a') as stream:
        stream.write('architect-' + kind + '\n')
    if kind == 'plan':
        report = {'contract_version': 2, 'status': 'complete', 'summary': 'plan',
                  'invariants': ['Keep behavior'], 'blocker': '',
                  'batches': [{'title': 'batch', 'goal': 'change app',
                               'acceptance': ['done'],
                               'checks': [['true']],
                               'risk': 'ordinary'}]}
    else:
        report = {'contract_version': 2, 'verdict': 'approved',
                  'reason': 'inspected app.py', 'inspected': ['app.py'],
                  'correction': '', 'dismissed_findings': []}
    output.write_text(json.dumps(report))
    sys.exit(0)
role = args[args.index('--agent') + 1].replace('abdullah-', '')
with history.open('a') as stream:
    stream.write(role + '\n')
if role == 'implementer':
    path = pathlib.Path('app.py')
    path.write_text(path.read_text() + '# implemented\n')
    release = pathlib.Path(os.environ['FAKE_IMPLEMENTER_RELEASE'])
    until = time.monotonic() + float(os.environ.get('FAKE_HOLD_SECONDS', '60'))
    while not release.exists():
        if time.monotonic() >= until:
            sys.exit(7)
        time.sleep(0.02)
if role == 'reviewer':
    counter = pathlib.Path(os.environ['FAKE_REVIEW_COUNTER'])
    count = int(counter.read_text()) if counter.exists() else 0
    count += 1
    counter.write_text(str(count))
    if count <= int(os.environ.get('FAKE_REVIEW_RESET_COUNT', '0')):
        print('provider exited unexpectedly', flush=True)
        sys.exit(1)
report = {'contract_version': 2, 'status': 'complete', 'summary': role,
          'findings': [], 'evidence': ['app.py:1'], 'files': ['app.py'],
          'tests': ['focused'], 'unknowns': [], 'blocker': ''}
print(json.dumps({'type': 'text', 'sessionID': 'ses-continuation',
                  'part': {'text': json.dumps(report)}}), flush=True)
print(json.dumps({'type': 'step_finish', 'sessionID': 'ses-continuation',
                  'part': {'reason': 'stop'}}), flush=True)
'''


def wait_for(predicate, timeout=120.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError("condition was not met in time")


class ContinuationV132Tests(unittest.TestCase):
    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

    def setUp(self):
        baseline.ControlTests.setUp(self)
        self.runs = self.root / "continuation-runs"
        self.history = self.root / "history"
        self.release = self.root / "release"
        self.counter = self.root / "reviewer-count"
        fakebin = self.root / "continuation-bin"
        fakebin.mkdir()
        fake = fakebin / "fake_cli.py"
        fake.write_text(FAKE_CLI)
        fake.chmod(0o755)
        for name in ("codex", "opencode"):
            link = fakebin / name
            if link.exists() or link.is_symlink():
                link.unlink()
            link.symlink_to(fake)
        self.env = {
            "ABDULLAH_STATE_DIR": str(self.runs),
            "PATH": str(fakebin) + ":" + os.environ["PATH"],
            "FAKE_HISTORY": str(self.history),
            "FAKE_IMPLEMENTER_RELEASE": str(self.release),
            "FAKE_REVIEW_COUNTER": str(self.counter),
            "FAKE_REVIEW_RESET_COUNT": "0",
            "FAKE_HOLD_SECONDS": "60",
            "ABDULLAH_RECOVERY_COOLDOWN_SECONDS": "0.2",
        }
        env_patch = patch.dict(os.environ, self.env)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        state_patch = patch.object(orc, "DEFAULT_STATE", self.runs)
        state_patch.start()
        self.addCleanup(state_patch.stop)
        (self.root / "home").mkdir(exist_ok=True)

    def start(self, **extra):
        started = orc.start_run(
            project=str(self.project), goal="automatic continuation",
            host="codex", skip_doctor=True, interactive=True,
            automatic=True, **extra)
        self.run_id = started["run_id"]
        self.addCleanup(self._stop_owner)
        return started

    def _stop_owner(self):
        try:
            status = orc.continuation_owner_status(self.run_id)
        except (OSError, ValueError, TypeError):
            return
        pid = status.get("pid")
        if pid and status.get("live"):
            try:
                os.kill(int(pid), 15)
            except OSError:
                pass

    def wait_for(self, predicate, timeout=120):
        return wait_for(predicate, timeout)

    def wait_phase(self, phase, timeout=120):
        return wait_for(
            lambda: (orc.status_run(self.run_id).get("stage_progress") or {})
            .get("phase") == phase, timeout)

    def wait_status(self, statuses, timeout=180):
        return wait_for(
            lambda: orc.status_run(self.run_id).get("status") in statuses,
            timeout)

    def test_two_reviewer_resets_recover_without_any_operator_command(self):
        os.environ["FAKE_REVIEW_RESET_COUNT"] = "2"
        started = self.start()
        self.assertEqual(started["continuation"]["state"], "live")
        original_pid = started["continuation"]["pid"]
        duplicate = orc._ensure_continuation_owner(self.run_id, reason="duplicate")
        self.assertEqual(duplicate["pid"], original_pid)
        # A live worker is held; no chat call is needed for the owner to exist.
        self.wait_phase("implement")
        self.release.touch()
        self.wait_status({"complete"})
        state = orc.read_json(self.runs / self.run_id / "state.json")
        self.assertEqual(state["status"], "complete")
        self.assertEqual(
            int(self.counter.read_text()), 3,
            "the original Reviewer, one transient retry and one successful retry")
        verification_files = list(
            (self.runs / self.run_id / "jobs").glob("verification-0-*.json"))
        self.assertEqual(len(verification_files), 1)
        transient = [
            item for boundary in
            (state.get("retry_ledger") or {}).get("boundaries", {}).values()
            for item in boundary.get("attempts") or []
            if item.get("failure_class") in {"transient", "rate_limit"}]
        self.assertEqual(len(transient), 2)
        self.assertTrue(all(item.get("stopped") is True for item in transient))
        self.assertTrue(all(item.get("source_intact") is True for item in transient))
        self.assertEqual(state["automatic_recovery"]["state"], "complete")
        self.assertFalse(state["automatic_recovery"].get("exhausted"))
        # Acceptance can finish before any fresh attach; attaching is read-only.
        before = int(self.counter.read_text())
        attached = orc.attach_run(self.run_id)
        self.assertEqual(attached["run_id"], self.run_id)
        self.assertEqual(attached["status"], "complete")
        self.assertEqual(int(self.counter.read_text()), before)
        self.assertEqual(attached["continuation"]["state"], "complete")
        # A second owner request converges on the one durable owner record.
        again = orc._ensure_continuation_owner(self.run_id, reason="duplicate")
        self.assertEqual(again["state"], "complete")

    def test_stop_during_cooldown_prevents_the_next_automatic_attempt(self):
        os.environ["FAKE_REVIEW_RESET_COUNT"] = "99"
        os.environ["ABDULLAH_RECOVERY_COOLDOWN_SECONDS"] = "5"
        self.start()
        self.wait_phase("implement")
        self.release.touch()
        self.wait_for(
            lambda: (orc.status_run(self.run_id).get("recovery") or {})
            .get("state") == "cooling", timeout=120)
        count = int(self.counter.read_text())
        stopped = orc.interrupt_run(self.run_id, "operator stop during cooldown")
        self.assertIn(stopped.get("status"),
                      {"paused", "uncertain", "blocked", "cancelled"})
        cutoff = time.monotonic() + 7
        while time.monotonic() < cutoff:
            time.sleep(0.2)
        self.assertEqual(int(self.counter.read_text()), count,
                         "no retry may start after an operator stop")
        self.assertNotEqual(orc.status_run(self.run_id).get("status"), "complete")

    def test_true_operator_gate_is_not_auto_approved(self):
        self.start(plan_approval=True)
        self.wait_status({"awaiting_plan_approval"})
        status = orc.status_run(self.run_id)
        self.assertIn(status.get("next_action"),
                      {"orchestrator_consult",
                       "operator: approve-plan " + self.run_id})
        jobs = list((self.runs / self.run_id / "jobs").glob("implementer-*"))
        self.assertEqual(jobs, [])
        time.sleep(1.0)
        self.assertEqual(orc.status_run(self.run_id).get("status"),
                         "awaiting_plan_approval")

    def test_stop_during_live_worker_prevents_completion(self):
        os.environ["FAKE_REVIEW_RESET_COUNT"] = "0"
        self.start()
        self.wait_phase("implement")
        stopped = orc.interrupt_run(self.run_id, "operator stop during worker")
        self.assertIn(stopped.get("status"),
                      {"paused", "uncertain", "blocked", "cancelled"})
        self.release.touch()
        time.sleep(2.0)
        self.assertNotEqual(orc.status_run(self.run_id).get("status"), "complete")
        self.assertFalse(self.counter.exists(),
                         "no Reviewer dispatch may follow a live worker stop")

    def test_permanent_provider_outage_is_bounded_and_becomes_blocked(self):
        os.environ["FAKE_REVIEW_RESET_COUNT"] = "999"
        os.environ["ABDULLAH_RECOVERY_COOLDOWN_SECONDS"] = "0.1"
        self.start()
        self.wait_phase("implement")
        self.release.touch()
        self.wait_for(
            lambda: (orc.status_run(self.run_id).get("recovery") or {})
            .get("state") == "exhausted", timeout=180)
        state = orc.read_json(self.runs / self.run_id / "state.json")
        self.assertEqual(state["status"], "blocked")
        self.assertIn("Automatic recovery", state["pause_reason"])
        calls = int(self.counter.read_text())
        self.assertEqual(calls, orc.AUTOMATIC_RECOVERY_MAX_ATTEMPTS)
        self.assertEqual(len(list(
            (self.runs / self.run_id / "jobs").glob("verification-0-*.json"))), 1)
        # No spin: a later status read makes no model call.
        before = int(self.counter.read_text())
        orc.status_run(self.run_id)
        orc.status_run(self.run_id)
        self.assertEqual(int(self.counter.read_text()), before)
        self.wait_for(
            lambda: orc.continuation_owner_status(self.run_id)["state"]
            == "stopped", timeout=15)
        terminal = orc.status_run(self.run_id)
        self.assertEqual(terminal["next_action"], "none")
        self.assertTrue(terminal["final_allowed"])
        self.assertEqual(terminal["decision"]["action"], "none")
        self.assertEqual(terminal["decision"]["reason_code"],
                         "retry_exhausted")
        waited = orc.wait_run(self.run_id, timeout_seconds=0.2)
        self.assertEqual(waited.get("next_action"), "none")
        self.assertTrue(waited.get("final_allowed"))

    def test_automatic_stage_call_attaches_without_a_duplicate_dispatch(self):
        with patch.object(
                orc, "_spawn_continuation_owner",
                return_value={"state": "live", "live": True,
                              "mode": "per_run_local_supervisor"}) as spawn, \
                patch.object(orc, "advance") as advance:
            started = orc._mcp_tool_call("orchestrator_start", {
                "project": str(self.project), "goal": "automatic attach",
                "host": "codex", "skip_doctor": True})
            self.run_id = started["run_id"]
            self.addCleanup(self._stop_owner)
            self.assertEqual(started["continuation"]["state"], "live")
            spawn.assert_called()
            attached = orc._mcp_tool_call("orchestrator_stage",
                                          {"run_id": self.run_id})
        advance.assert_not_called()
        self.assertTrue(attached["automatic"])
        self.assertTrue(attached["attached"])
        self.assertEqual(attached["run_id"], self.run_id)
        self.assertEqual(
            orc.read_json(self.runs / self.run_id / "state.json")["phase"],
            "plan")

    def test_legacy_exhausted_transient_boundary_is_adopted_once(self):
        plan = {"contract_version": 2, "status": "complete", "summary": "plan",
                "invariants": [], "blocker": "",
                "batches": [{"title": "batch", "goal": "change",
                             "acceptance": ["done"], "checks": [["true"]],
                             "risk": "ordinary"}]}
        self.state.update({
            "status": "paused", "phase": "review", "plan": plan,
            "plan_version": orc.content_hash(plan), "plan_revision": 1,
            "plan_authority": {
                "approved": True,
                "plan_version": orc.content_hash(plan),
                "plan_revision": 1, "amendment_epoch": 0}})
        key = orc.retry_boundary_key(self.state)
        self.state.update({
            "retry_ledger": {
                "version": orc.RETRY_LEDGER_VERSION,
                "boundaries": {
                    key: {
                        "version": orc.RETRY_LEDGER_VERSION,
                        "exhausted": True,
                        "exhausted_reason": "retry_budget",
                        "auto_redispatches": 1,
                        "attempts": [
                            {"attempt_id": "a1", "boundary_key": key,
                             "job_id": "r1", "dispatched": True,
                             "outcome": "failed", "budgeted": True,
                             "failure_class": "transient",
                             "stopped": True, "source_intact": True},
                            {"attempt_id": "a2", "boundary_key": key,
                             "job_id": "r2", "dispatched": True,
                             "outcome": "failed", "budgeted": True,
                             "failure_class": "transient",
                             "stopped": True, "source_intact": True}],
                    },
                },
            },
        })
        legacy_dir = self.runs / "test-run00"
        legacy_dir.mkdir(parents=True, exist_ok=True)
        orc.save(legacy_dir, self.state)
        with patch.object(orc, "_spawn_continuation_owner",
                          return_value={"state": "live", "live": True,
                                        "mode": "per_run_local_supervisor"}):
            first = orc.attach_run("test-run00")
            second = orc.attach_run("test-run00")
        state = orc.read_json(legacy_dir / "state.json")
        self.assertTrue(state["automatic_continuation"]["enabled"])
        self.assertTrue(state["automatic_continuation"]["adopted_from_legacy"])
        boundary = state["retry_ledger"]["boundaries"][key]
        self.assertFalse(boundary["exhausted"])
        self.assertEqual(len(boundary["attempts"]), 2,
                         "the old ledger is preserved")
        self.assertEqual(len(boundary["policy_reopens"]), 1)
        adoption = state["automatic_recovery_adoption"]
        self.assertEqual(len(adoption["preserved_ledger_sha256"]), 64)
        self.assertIsNotNone(first["adoption"])
        self.assertIsNone(second["adoption"],
                          "the one-time adoption is not repeated on reattach")
        self.assertEqual(
            len(state["retry_ledger"]["boundaries"][key]["policy_reopens"]), 1)


if __name__ == "__main__":
    unittest.main()
