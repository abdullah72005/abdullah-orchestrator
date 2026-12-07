"""v1.4 B04 crash survival: kill the owner and workers, recover by watchdog.

Every scenario uses the real per-run continuation owner, the real stage engine
and fake CLIs.  The owner and its marked workers receive ``SIGKILL`` with no
cleanup; recovery is only one ``watchdog_tick()`` plus the ordinary gated
resume/reconcile paths.  No live model is launched.
"""
from __future__ import annotations

import json
import os
import signal
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import test_orchestrator as baseline
import test_v132_continuation as c

orc = c.orc

FAKE_CLI = r'''#!/usr/bin/env python3
import json, os, pathlib, sys, time
args = sys.argv[1:]
name = pathlib.Path(sys.argv[0]).name
if '--version' in args:
    if os.environ.get('FAKE_SLOW_VERSION'):
        time.sleep(2.5)
    print('1.18.35')
    sys.exit(0)
history = pathlib.Path(os.environ['FAKE_HISTORY'])
release = pathlib.Path(os.environ['FAKE_IMPLEMENTER_RELEASE'])

def maybe_hold(role):
    if os.environ.get('FAKE_HOLD_ROLE') != role:
        return
    until = time.monotonic() + float(os.environ.get('FAKE_HOLD_SECONDS', '60'))
    while not release.exists():
        if time.monotonic() >= until:
            sys.exit(7)
        time.sleep(0.02)

if name == 'codex':
    output = pathlib.Path(args[args.index('--output-last-message') + 1])
    kind = output.parent.name.split('-')[0]
    with history.open('a') as stream:
        stream.write('architect-' + kind + '\n')
    maybe_hold('architect-' + kind)
    if kind == 'plan':
        checks = [json.loads(os.environ.get('FAKE_CHECK', '["true"]'))]
        report = {'contract_version': 2, 'status': 'complete', 'summary': 'plan',
                  'invariants': ['Keep behavior'], 'blocker': '',
                  'batches': [{'title': 'batch', 'goal': 'change app',
                               'acceptance': ['done'], 'checks': checks,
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
maybe_hold(role)
if role == 'reviewer':
    counter = pathlib.Path(os.environ['FAKE_REVIEW_COUNTER'])
    count = int(counter.read_text()) if counter.exists() else 0
    counter.write_text(str(count + 1))
report = {'contract_version': 2, 'status': 'complete', 'summary': role,
          'findings': [], 'evidence': ['app.py:1'], 'files': ['app.py'],
          'tests': ['focused'], 'unknowns': [], 'blocker': ''}
print(json.dumps({'type': 'text', 'sessionID': 'ses-crash',
                  'part': {'text': json.dumps(report)}}), flush=True)
print(json.dumps({'type': 'step_finish', 'sessionID': 'ses-crash',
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


def pids_matching(text):
    found = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            cmd = Path(f"/proc/{entry}/cmdline").read_bytes() \
                .replace(b"\0", b" ").decode(errors="replace")
        except OSError:
            continue
        if text in cmd and int(entry) != os.getpid():
            found.append(int(entry))
    return found


class CrashHarness:
    """Reuse only the continuation fixture, never its test methods."""

    setUp = c.ContinuationV132Tests.setUp
    tearDown = c.ContinuationV132Tests.tearDown
    start = c.ContinuationV132Tests.start
    _stop_owner = c.ContinuationV132Tests._stop_owner
    wait_for = c.ContinuationV132Tests.wait_for
    wait_phase = c.ContinuationV132Tests.wait_phase
    wait_status = c.ContinuationV132Tests.wait_status


class CrashSurvivalTests(CrashHarness, unittest.TestCase):
    def setUp(self):
        super().setUp()
        fake = self.root / "continuation-bin" / "fake_cli.py"
        fake.write_text(FAKE_CLI)
        fake.chmod(0o755)
        self.slow_marker = self.root / "slow-check-ran"

    def _kill_owner_and_workers(self, extra_workers=()):
        owner = self.started["continuation"]["pid"]
        self.assertTrue(owner)
        workers = pids_matching(str(self.root / "continuation-bin"))
        workers.extend(pids_matching("B04SLOWCHECK"))
        workers.extend(extra_workers)
        for pid in sorted(set([owner] + workers)):
            try:
                os.kill(int(pid), signal.SIGKILL)
            except OSError:
                pass
        time.sleep(1.0)
        orc._reap_continuation_children()
        before = orc.continuation_owner_status(self.run_id)
        self.assertFalse(before["live"], before)

    def _recover(self, *, complete=True):
        self.release.touch()
        summary = orc.watchdog_tick()
        self.assertEqual(summary["restarted"], 1, summary)
        again = orc.watchdog_tick()
        self.assertEqual(again["restarted"], 0,
                         "a live restarted owner must not double-spawn")
        if complete:
            self.assertTrue(self.wait_status({"complete"}, timeout=150))
            self.assertEqual(orc.status_run(self.run_id).get("status"),
                             "complete")
        return summary

    def _slow_check(self):
        marker = str(self.slow_marker)
        code = (
            "import pathlib, time\n"
            f"p = pathlib.Path({marker!r})\n"
            "if not p.exists():\n"
            "    p.write_text('1')\n"
            "    time.sleep(60)\n"
            f"# B04SLOWCHECK\n")
        return [sys.executable, "-c", code]

    def _start(self, *, hold=None, checks=None, slow_version=False):
        if hold:
            os.environ["FAKE_HOLD_ROLE"] = hold
        else:
            os.environ.pop("FAKE_HOLD_ROLE", None)
        os.environ["FAKE_CHECK"] = json.dumps(checks or ["true"])
        if slow_version:
            os.environ["FAKE_SLOW_VERSION"] = "1"
        else:
            os.environ.pop("FAKE_SLOW_VERSION", None)
        self.started = self.start()

    def test_implementer_killed_mid_edit_continues_on_partial_edits(self):
        self._start(hold="implementer")
        self.wait_phase("implement")
        self.wait_for(lambda: self.history.exists()
                      and "implementer" in self.history.read_text(), 120)
        time.sleep(0.5)
        self.assertIn("# implemented", (self.project / "app.py").read_text())
        self._kill_owner_and_workers()
        self._recover()
        state = orc.read_json(self.runs / self.run_id / "state.json")
        self.assertIsNone(state.get("source_boundary_conflict"))
        self.assertTrue(any(
            item.get("failure_class") == "worker_lost"
            for boundary in (state.get("retry_ledger") or {}).get(
                "boundaries", {}).values()
            for item in boundary.get("attempts") or []))
        journal = (self.runs / self.run_id / "journal.jsonl").read_text()
        self.assertIn("interrupted_writer_adopted", journal)

    def test_verification_killed_mid_check_reruns_and_completes(self):
        self._start(hold="none", checks=self._slow_check())
        self.wait_phase("implement")
        self.release.touch()
        self.wait_phase("verify", 180)
        self.wait_for(lambda: self.slow_marker.exists(), 120)
        time.sleep(0.3)
        self._kill_owner_and_workers()
        self._recover()
        journal = (self.runs / self.run_id / "journal.jsonl").read_text()
        self.assertIn("interrupted_verification_resumable", journal)

    def test_inspection_window_recovers_without_a_dead_running_owner(self):
        self._start(hold="implementer", slow_version=True)
        self.wait_phase("implement")
        self.wait_for(
            lambda: (orc.read_json(self.runs / self.run_id / "state.json")
                     .get("active_check") or {}).get("kind")
            == "opencode_inspection", 60)
        self._kill_owner_and_workers()
        owner = orc.continuation_owner_status(self.run_id)
        self.assertFalse(owner["live"])
        self._recover()
        status = orc.status_run(self.run_id)
        self.assertNotEqual(status.get("status"), "running")
        journal = (self.runs / self.run_id / "journal.jsonl").read_text()
        self.assertIn("interrupted_inspection_resumable", journal)

    def test_reviewer_killed_mid_review_recovers(self):
        self._start(hold="reviewer")
        self.wait_phase("implement")
        self.release.touch()
        self.wait_for(lambda: self.history.exists()
                      and "reviewer" in self.history.read_text(), 150)
        time.sleep(0.5)
        self._kill_owner_and_workers()
        self._recover()

    def test_architect_decision_killed_mid_decision_recovers(self):
        self._start(hold="architect-decision")
        self.wait_phase("implement")
        self.release.touch()
        self.wait_for(lambda: self.history.exists()
                      and "architect-decision" in self.history.read_text(), 180)
        time.sleep(0.5)
        self._kill_owner_and_workers()
        self._recover()

    def _owner_exception_run(self, goal):
        with patch.object(
                orc, "_spawn_continuation_owner",
                return_value={"state": "live", "live": True,
                              "mode": "per_run_local_supervisor"}):
            started = orc.start_run(
                project=str(self.project), goal=goal,
                host="codex", skip_doctor=True, interactive=True,
                automatic=True)
        self.run_id = started["run_id"]
        return self.runs / self.run_id

    def _assert_owner_failed_stop(self, run_dir, status):
        state = orc.read_json(run_dir / "state.json")
        self.assertEqual(state["status"], status)
        self.assertIn("Continuation owner stopped on an unexpected error",
                      state["pause_reason"])
        self.assertIn("b04 boom", state["pause_reason"])
        journal = (run_dir / "journal.jsonl").read_text()
        self.assertIn("owner_failed", journal)
        self.assertEqual(
            orc.continuation_owner_status(self.run_id)["state"], "failed")
        return state

    def test_owner_exception_leaves_a_visible_blocked_run(self):
        run_dir = self._owner_exception_run("owner exception")
        with patch.object(orc, "stage_run",
                          side_effect=KeyError("b04 boom")), \
                self.assertRaises(KeyError):
            orc._serve_owned(self.run_id)
        self._assert_owner_failed_stop(run_dir, "blocked")

    def test_owner_exception_with_active_check_reconciles_then_resumes(self):
        run_dir = self._owner_exception_run("owner exception with active check")
        state = orc.read_json(run_dir / "state.json")
        state.update({
            "status": "running", "phase": "implement",
            "active_check": {"id": "inspection-b04",
                             "kind": "opencode_inspection",
                             "check_token": "tok",
                             "started_at": orc.now()}})
        orc.save(run_dir, state)
        with patch.object(orc, "modify_locked",
                          side_effect=KeyError("b04 boom")), \
                self.assertRaises(KeyError):
            orc._serve_owned(self.run_id)
        state = self._assert_owner_failed_stop(run_dir, "uncertain")
        self.assertEqual(state["active_check"]["id"], "inspection-b04")
        orc.modify_locked(run_dir, state, self.run_id, "reconcile",
                          launch_missing=True,
                          evidence="inspected: no launch identity or process")
        state = orc.read_json(run_dir / "state.json")
        self.assertEqual(state["status"], "paused")
        self.assertIsNone(state.get("active_check"))
        self.assertTrue(orc.modify_locked(run_dir, state, self.run_id, "resume"))
        self.assertEqual(
            orc.read_json(run_dir / "state.json")["status"], "running")

    def test_owner_exception_handler_write_survives_pause_failure(self):
        run_dir = self._owner_exception_run("owner exception with bad pause")
        with patch.object(orc, "pause_with",
                          side_effect=KeyError("pause boom")), \
                patch.object(orc, "stage_run",
                             side_effect=KeyError("b04 boom")), \
                self.assertRaisesRegex(KeyError, "b04 boom"):
            orc._serve_owned(self.run_id)
        self.assertEqual(
            orc.continuation_owner_status(self.run_id)["state"], "failed")
        self.assertEqual(orc.read_json(run_dir / "state.json")["status"],
                         "running")


class ReconcileBoundTests(unittest.TestCase):
    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

    def _plan(self):
        plan = {"contract_version": 2, "status": "complete", "summary": "p",
                "invariants": ["keep"], "blocker": "",
                "batches": [{"title": "b", "goal": "g", "acceptance": ["a"],
                             "checks": [["true"]], "risk": "ordinary"}]}
        self.state.update({"plan": plan,
                           "plan_version": orc.content_hash(plan),
                           "plan_revision": 1,
                           "automatic_continuation": {"enabled": True}})
        return plan

    def _dead_check(self, index):
        return {"id": f"check-{index}", "argv": ["true"],
                "candidate_hash": "a" * 64, "check_token": f"tok-{index}",
                "log": str(self.root / f"check-{index}.log"),
                "started_at": orc.now(), "pid": 99999999,
                "pid_start": 1, "pgid": 99999999, "sid": 99999999,
                "boot_id": orc._boot_identity()}

    def test_verification_reconcile_is_bounded_at_three_reruns(self):
        self._plan()
        statuses = []
        for index in range(1, 5):
            self.state.update({"status": "uncertain", "phase": "verify",
                               "active_check": self._dead_check(index)})
            orc.save(self.rundir, self.state)
            orc.modify_locked(self.rundir, self.state, "test-run00",
                              "reconcile", automatic=True)
            self.state = orc.read_json(self.rundir / "state.json")
            statuses.append((self.state["status"],
                             (self.state.get(
                                 "interrupted_verification_reruns")
                              or {}).get("count")))
        self.assertEqual(statuses[:3],
                         [("paused", 1), ("paused", 2), ("paused", 3)])
        self.assertEqual(statuses[3], ("blocked", 4))
        self.assertIn("three times", self.state["pause_reason"])
        self.assertNotIn("automatic_resume", self.state)
        self.assertEqual(
            orc._automatic_owner_step(self.rundir, self.state)["action"],
            "stop")

    def test_automatic_reconcile_refuses_writer_adoption_with_failure_evidence(self):
        self._plan()
        jobdir = self.root / "jobs" / "implementer-adopt"
        jobdir.mkdir(parents=True)
        (jobdir / "failure.json").write_text("{}")
        job = {"id": "adopt1", "role": "implementer", "kind": "implementer",
               "path": str(jobdir), "pid": 99999999, "pid_start": 1,
               "pgid": 99999999, "sid": 99999999,
               "boot_id": orc._boot_identity()}
        self.state.update({"status": "running", "phase": "implement",
                           "batch_index": 0, "active_job": job})
        orc.save(self.rundir, self.state)
        orc.modify_locked(self.rundir, self.state, "test-run00",
                          "reconcile", automatic=True)
        state = orc.read_json(self.rundir / "state.json")
        self.assertIsNone(state.get("interrupted_writer_adoption"))
        self.assertIsNotNone(state.get("source_boundary_conflict"))
        self.assertEqual(state["source_boundary_conflict"]["job_id"],
                         "adopt1")

    def _reconcile_no_identity(self, *, boot_id, owner_pid, owner_start):
        self._plan()
        self.state.pop("automatic_resume", None)
        self.state.update({"status": "running", "phase": "implement",
                           "active_check": {
                               "id": "inspection-b04",
                               "kind": "opencode_inspection",
                               "check_token": "tok",
                               "started_at": orc.now()}})
        orc.atomic_json(self.rundir / "active-attempt.json", {
            "attempt": "a1", "boot_id": boot_id, "owner_pid": owner_pid,
            "owner_pid_start": owner_start})
        orc.save(self.rundir, self.state)
        orc.modify_locked(self.rundir, self.state, "test-run00",
                          "reconcile", automatic=True)
        return orc.read_json(self.rundir / "state.json")

    def test_automatic_reconcile_proves_missing_identity_or_refuses_a_live_owner(self):
        current_boot = orc._boot_identity()
        cases = {
            "changed boot": ("previous-boot", 99999999, 1),
            "dead recorded owner": (current_boot, 99999999, 1),
        }
        for label, (boot_id, owner_pid, owner_start) in cases.items():
            with self.subTest(label):
                state = self._reconcile_no_identity(
                    boot_id=boot_id, owner_pid=owner_pid,
                    owner_start=owner_start)
                self.assertEqual(state["status"], "paused")
                self.assertEqual(
                    (state.get("automatic_resume") or {}).get("reason"),
                    "interrupted_inspection")
                self.assertTrue(any(
                    row.get("action") ==
                    "automatic_missing_identity_reconciliation"
                    for row in state.get("reconciliations") or []))
        owner = orc.process_identity(os.getpid()) or {}
        with self.subTest("live recorded owner"):
            with self.assertRaises(RuntimeError):
                self._reconcile_no_identity(
                    boot_id=current_boot, owner_pid=os.getpid(),
                    owner_start=owner.get("pid_start"))
            state = orc.read_json(self.rundir / "state.json")
            self.assertIsNotNone(state.get("active_check"))


if __name__ == "__main__":
    unittest.main()
