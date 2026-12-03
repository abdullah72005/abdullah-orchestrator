"""v1.2.4 controlling chat: one continuation action, bounded status line.

Deterministic; no paid model calls.  The lifecycle class installs fake CLIs and
drives the real MCP handler, supervisor checks and durable journal.  It proves
orchestration and transport behaviour only; a rendered host chat is not
exercised here.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import select
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

from test_interactive_recovery import _wait_for
from test_live_stage_progress import ProgressFixture, _append, _check_identity, _records
from test_orchestrator import (ControlTests, SRC, dead_process_identity, orc)
CORRECTION = "Correct the toy result to use the approved value"
_UNSET = object()


def _write_fake_cli(root: Path) -> Path:
    """Fake codex/opencode pair with one correction and a held retry.

    Default shape mirrors ``test_interactive_recovery._install_fake_clis`` so
    the real supervisor and check paths stay in control.  Only the first
    Architect decision requests changes; a second Implementer invocation writes
    the corrected value and can hold for live status observation.
    """
    fakebin = root / "v124-bin"
    fakebin.mkdir(exist_ok=True)
    fake = fakebin / "fake_cli.py"
    fake.write_text('''#!/usr/bin/env python3
import json, os, pathlib, sys, time
args = sys.argv[1:]
name = pathlib.Path(sys.argv[0]).name
if '--version' in args:
    print('1.18.35'); sys.exit(0)
root = pathlib.Path(os.environ['FAKE_HISTORY'])
root.mkdir(parents=True, exist_ok=True)
calls = root / 'calls.log'
if name == 'codex':
    output = pathlib.Path(args[args.index('--output-last-message') + 1])
    kind = output.parent.name.split('-')[0]
    with calls.open('a') as f: f.write(kind + '\\n')
    if kind == 'plan':
        check = [sys.executable, '-c',
                 "import pathlib,sys,time; time.sleep(2); "
                 "sys.exit(0 if pathlib.Path('value.txt').exists() else 1)"]
        report = {'contract_version': 2, 'status': 'complete', 'summary': 'plan',
                  'invariants': ['Keep behavior'], 'blocker': '',
                  'batches': [{'title': 'toy value', 'goal': 'change app',
                               'acceptance': ['approved value is used'],
                               'checks': [check], 'risk': 'ordinary',
                               'repeat_checks': True}]}
    elif kind == 'decision':
        counter = root / 'decisions.count'
        seen = int(counter.read_text()) if counter.exists() else 0
        counter.write_text(str(seen + 1))
        # Keep the Architect attempt observable long enough for a status actor
        # sample after the acceptance check.
        time.sleep(0.6)
        if seen == 0:
            report = {'contract_version': 2, 'verdict': 'changes_required',
                      'reason': 'The corrected value is not the approved one',
                      'inspected': ['app.py'], 'correction': %r,
                      'dismissed_findings': []}
        else:
            report = {'contract_version': 2, 'verdict': 'approved',
                      'reason': 'corrected candidate inspected',
                      'inspected': ['app.py'], 'correction': '',
                      'dismissed_findings': []}
    else:
        report = {'contract_version': 2, 'verdict': 'approved',
                  'reason': 'inspected app.py', 'inspected': ['app.py'],
                  'correction': '', 'dismissed_findings': []}
    output.write_text(json.dumps(report))
else:
    role = args[args.index('--agent') + 1].replace('abdullah-', '')
    with calls.open('a') as f: f.write(role + '\\n')
    if role == 'implementer':
        counter = root / 'implementers.count'
        seen = int(counter.read_text()) if counter.exists() else 0
        counter.write_text(str(seen + 1))
        p = pathlib.Path('app.py')
        if seen == 0:
            p.write_text('value = "unapproved"\\n')
            pathlib.Path('value.txt').write_text('first\\n')
        else:
            p.write_text('value = "approved"\\n')
            pathlib.Path('value.txt').write_text('approved\\n')
            release = os.environ.get('FAKE_CORRECTION_RELEASE')
            if release:
                print(json.dumps({'type': 'reasoning',
                                  'sessionID': 'fake-session'}), flush=True)
                until = time.monotonic() + 30
                while not pathlib.Path(release).exists():
                    if time.monotonic() >= until:
                        sys.exit(7)
                    time.sleep(0.02)
        report = {'contract_version': 2, 'status': 'complete',
                  'summary': 'corrected toy value', 'files': ['app.py'],
                  'tests': ['focused'], 'evidence': ['app.py:1'],
                  'unknowns': [], 'blocker': ''}
    else:
        report = {'contract_version': 2, 'status': 'complete',
                  'summary': 'reviewed corrected candidate',
                  'findings': [], 'files': ['app.py'], 'tests': ['focused'],
                  'evidence': ['app.py:1'], 'unknowns': [], 'blocker': ''}
    print(json.dumps({'type': 'text', 'sessionID': 'fake-session',
                      'part': {'text': json.dumps(report)}}))
    print(json.dumps({'type': 'step_finish', 'sessionID': 'fake-session',
                      'part': {'reason': 'stop'}}))
''' % CORRECTION)
    fake.chmod(0o755)
    for name in ("codex", "opencode"):
        link = fakebin / name
        if link.exists() or link.is_symlink():
            link.unlink()
        link.symlink_to(fake)
    return fakebin


class StatusContractTests(ProgressFixture):
    """Bounded status line and one continuation action per live window."""

    PLAN = {"batches": [{"title": "toy value", "goal": "change app"}]}

    def _rewrite(self, **updates):
        path = self.folder / "state.json"
        state = json.loads(path.read_text())
        state.update(updates)
        path.write_text(json.dumps(state))
        return state

    def _mcp_json(self, name, arguments):
        response = orc.mcp_handle({
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": name, "arguments": arguments}})
        payload = json.loads(response["result"]["content"][0]["text"])
        return payload, bool(response["result"].get("isError"))

    def _state(self):
        return orc.load(self.run_id)[1]

    def _stdio(self):
        """A real stdio MCP server over the fixture state root."""
        env = os.environ.copy()
        env["ABDULLAH_STATE_DIR"] = str(self.runs)
        proc = subprocess.Popen(
            [sys.executable, str(SRC), "mcp"], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)

        def stop():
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

        self.addCleanup(stop)

        def send(value):
            proc.stdin.write(json.dumps(value) + "\n")
            proc.stdin.flush()

        def recv(timeout=30):
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                ready, _, _ = select.select([proc.stdout], [], [], 0.1)
                if ready:
                    line = proc.stdout.readline()
                    if line:
                        try:
                            return json.loads(line)
                        except ValueError as exc:
                            raise AssertionError(
                                f"non-JSON MCP stdout line: {line!r}") from exc
            raise AssertionError("MCP stdio response timeout")

        send({"jsonrpc": "2.0", "id": 0, "method": "initialize",
              "params": {}})
        recv()
        return send, recv

    def _mcp_payload(self, response):
        return (json.loads(response["result"]["content"][0]["text"]),
                bool(response["result"].get("isError")))

    def _attempt(self, *, stage="implement", role="implementer",
                 attempt="attempt-1", started_ago=120.0, route=None,
                 monotonic_started=_UNSET, **extra):
        if monotonic_started is _UNSET:
            monotonic_started = round(time.monotonic() - started_ago, 3)
        record = {
            "event": "stage_start", "stage": stage, "role": role,
            "agent_label": (extra.pop("agent_label", None)
                            or role.title()),
            "task": extra.pop("task", "Implement batch 1: toy value — change app"),
            "expected": "Structured workflow result", "started_at": "now",
            "started_at_offset": 0,
            "batch": {"label": "Batch 1/1", "index": 0, "total": 1},
            "attempt": attempt,
            "monotonic_started": monotonic_started,
            "route": route if route is not None else {
                "provider": "opencode", "worker_provider": "opencode-go",
                "model": "opencode-go/deepseek-v4.1-flash", "effort": "high",
                "billing": "go", "route_source": "pinned",
                "effective": {"provider": "opencode",
                              "worker_provider": "opencode-go",
                              "model": "opencode-go/deepseek-v4.1-flash",
                              "effort": "high", "billing": "go"}},
        }
        identity = orc.process_identity(os.getpid()) or {}
        record.update({"boot_id": orc._boot_identity(), "owner_pid": os.getpid(),
                       "owner_pid_start": identity.get("pid_start")})
        record.update(extra)
        _append(self.folder, record)
        return record

    def _end(self, attempt="attempt-1", stage="implement", outcome="complete",
             elapsed=4.6, next_action="orchestrator_stage"):
        _append(self.folder, {"event": "stage_end", "stage": stage,
                              "attempt": attempt, "elapsed_seconds": elapsed,
                              "outcome": outcome, "next_action": next_action})

    def _launched_job(self, role="implementer", job_id="job-1"):
        jobdir = self.folder / "jobs" / job_id
        jobdir.mkdir(parents=True, exist_ok=True)
        orc.atomic_json(jobdir / "execution.json",
                        {"status": "running", "pid": os.getpid()})
        return {"id": job_id, "kind": role, "role": role,
                "status": "running", "path": str(jobdir)}

    def test_queued_next_stage_is_not_an_active_actor(self):
        self._rewrite(status="running", phase="implement", plan=self.PLAN)
        status = orc.status_run(self.run_id)
        line = status["status_line"]
        self.assertEqual(status["next_action"], "orchestrator_stage")
        self.assertEqual(line["lifecycle"], "queued")
        self.assertEqual(line["actor"], "Implementer")
        self.assertEqual(line["role"], "implementer")
        self.assertEqual(line["model"], "opencode-go/deepseek-v4.1-flash")
        self.assertEqual(line["effort"], "high")
        self.assertEqual(line["batch"], "Batch 1/1")
        self.assertIn("Implement batch 1", line["task"])
        self.assertNotIn("Correct batch", line["task"])
        self.assertIn("Queued", line["header"])
        self.assertFalse(status["stage_progress"]["active"])

    def test_finished_stage_does_not_use_a_historical_stage_end_action(self):
        self._attempt(stage="plan", role="architect", started_ago=30,
                      route={"provider": "codex", "model": "gpt-6.2-sol",
                             "effort": "high", "billing": "subscription",
                             "route_source": "pinned", "effective": {}})
        # The historical end advertised observation; the run actually continues.
        self._end(attempt="attempt-1", stage="plan", next_action="orchestrator_status")
        self._rewrite(status="running", phase="implement", plan=self.PLAN)
        status = orc.status_run(self.run_id)
        line = status["status_line"]
        self.assertEqual(status["next_action"], "orchestrator_stage")
        self.assertEqual(status["stage_progress"]["next_action"],
                         "orchestrator_stage")
        self.assertEqual(status["stage_progress"]["launch"]["next_action"],
                         "orchestrator_stage")
        self.assertEqual(line["lifecycle"], "finished")
        self.assertEqual(line["actor"], "Architect")
        self.assertIn("Finished in 4s", line["header"])
        self.assertIn("Next: implementation.", line["detail"])
        self.assertEqual(line["run_status"], "running")

    def test_running_correction_reports_captured_route_and_specific_task(self):
        self._attempt(task="Implement batch 1: toy value — change app")
        job = self._launched_job()
        self._rewrite(status="running", phase="implement", plan=self.PLAN,
                      correction=CORRECTION, active_job=job,
                      active_check=None)
        status = orc.status_run(self.run_id)
        line = status["status_line"]
        self.assertEqual(status["next_action"], "orchestrator_status")
        self.assertEqual(status["next"]["action"], "orchestrator_status")
        self.assertEqual(status["progression"]["next_action"],
                         "orchestrator_status")
        self.assertEqual(status["recovery_classification"]["class"], "monitor")
        self.assertEqual(line["lifecycle"], "running")
        self.assertEqual(line["actor"], "Implementer")
        self.assertEqual(line["provider_label"], "OpenCode Go")
        self.assertEqual(line["model"], "opencode-go/deepseek-v4.1-flash")
        self.assertEqual(line["model_display"], "DeepSeek V4.1 Flash")
        self.assertEqual(line["effort"], "high")
        self.assertEqual(line["batch"], "Batch 1/1")
        self.assertGreaterEqual(line["elapsed_seconds"], 119)
        self.assertIn(CORRECTION, line["task"])
        self.assertIn("Correct batch 1", line["task"])
        self.assertEqual(
            line["header"],
            "Implementer · OpenCode Go / DeepSeek V4.1 Flash · High · "
            "Batch 1/1 · Running for 2m")
        self.assertIn("Next: supervisor verification after this report.",
                      line["detail"])
        self.assertIn("Last observed activity:", line["detail"])
        self.assertTrue(status["stage_progress"]["launch"]["model_active"])

    def test_finished_correction_points_to_verification(self):
        self._attempt()
        self._end(elapsed=9.2)
        self._rewrite(status="running", phase="verify", plan=self.PLAN,
                      correction=CORRECTION, active_job=None, active_check=None)
        line = orc.status_run(self.run_id)["status_line"]
        self.assertEqual(line["lifecycle"], "finished")
        self.assertIn("Finished in 9s", line["header"])
        self.assertIn("Next: supervisor verification.", line["detail"])
        self.assertIn("Last: Correct batch 1", line["detail"])

    def test_consumed_authorized_fallback_keeps_the_attempt_route(self):
        self._attempt(stage="accept", role="architect", started_ago=5,
                      agent_label="Architect — Sol gpt-6.2-fallback · High "
                                  "(approved fallback)",
                      route={"provider": "codex", "model": "gpt-6.2-fallback",
                             "effort": "high", "billing": "subscription",
                             "route_source": "approved_fallback",
                             "differs_from_configured": True,
                             "effective": {"model": "gpt-6.2-fallback"}})
        self._end(stage="accept", elapsed=3.0)
        # The current default differs; the captured attempt route still wins.
        state = self._rewrite(status="running", phase="implement", plan=self.PLAN,
                              model_routes={"architect": {
                                  "provider": "codex", "model": "gpt-6.2-sol",
                                  "effort": "high", "billing": "subscription"}},
                              correction=CORRECTION, active_job=None,
                              active_check=None)
        line = orc.status_run(self.run_id)["status_line"]
        self.assertEqual(line["model"], "gpt-6.2-fallback")
        self.assertEqual(line["route_source"], "approved_fallback")
        self.assertIn("approved fallback", line["header"])
        self.assertNotIn("gpt-6.2-sol", line["header"])
        self.assertEqual(state["model_routes"]["architect"]["model"],
                         "gpt-6.2-sol")

    def test_missing_route_and_timing_values_are_explicit(self):
        self._attempt(route={}, monotonic_started=None)
        self._rewrite(status="running", phase="implement", plan=self.PLAN,
                      active_job=None, active_check=None)
        line = orc.status_run(self.run_id)["status_line"]
        self.assertIn("model unavailable", line["header"])
        self.assertIn("effort unavailable", line["header"])
        self.assertIn("elapsed unavailable", line["header"])
        self.assertEqual(line["lifecycle"], "preparing")
        self.assertNotIn("None", line["text"])

    def test_live_supervisor_check_shows_check_identity_and_elapsed(self):
        start = (time.time() - 90)
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(start)) + "+00:00"
        commands = [["python3", "-m", "unittest"],
                    ["git", "diff", "--check"]]
        self._rewrite(
            status="running", phase="verify", plan=self.PLAN,
            active_job=None,
            active_check={"id": "check-1", "argv": commands[0],
                          "started_at": stamp, **_check_identity()},
            check_progress={"identity": {"argv": commands},
                            "evidence": {"commands": [{"argv": commands[0]}]}})
        status = orc.status_run(self.run_id)
        line = status["status_line"]
        self.assertEqual(status["next_action"], "orchestrator_status")
        self.assertEqual(status["recovery_classification"]["class"], "monitor")
        self.assertEqual(line["actor"], "Supervisor")
        self.assertEqual(line["lifecycle"], "verifying")
        self.assertEqual(line["check"], {"ordinal": 2, "total": 2})
        self.assertIsNone(line["model"])
        self.assertIsNone(line["effort"])
        self.assertIn("Supervisor · check 2/2", line["header"])
        self.assertIn("Verifying for 1m", line["header"])
        self.assertNotIn("model unavailable", line["header"])
        self.assertIn("Next: the verification result.", line["detail"])
        self.assertNotIn("python3", line["text"])
        self.assertNotIn("diff", line["text"])

    def test_uncertain_check_still_requires_reconciliation(self):
        self._rewrite(
            status="uncertain", phase="verify", plan=self.PLAN,
            pause_reason="verification owner is unresolved",
            active_job=None,
            active_check={"id": "check-1", "status": "uncertain",
                          "started_at": "2026-01-01T00:00:00+00:00"})
        status = orc.status_run(self.run_id)
        line = status["status_line"]
        self.assertEqual(status["next_action"], "orchestrator_reconcile")
        self.assertEqual(status["next"]["action"], "orchestrator_reconcile")
        self.assertEqual(status["recovery_classification"]["class"], "reconcile")
        self.assertEqual(line["lifecycle"], "uncertain")
        self.assertIn("Next: reconciliation of the uncertain attempt.",
                      line["detail"])

    def test_dispatched_job_owned_by_a_live_attempt_is_observed(self):
        self._attempt(attempt="attempt-dispatch")
        state = self._rewrite(
            status="running", phase="implement", plan=self.PLAN,
            active_job={"id": "job-dispatch", "kind": "implementer",
                        "role": "implementer", "status": "dispatched",
                        "path": str(self.folder / "jobs" / "job-dispatch")},
            active_check=None, correction=CORRECTION)
        status = orc.status_run(self.run_id)
        self.assertEqual(status["stage_progress"]["active"], True)
        self.assertFalse(status["launch"]["model_active"])
        self.assertEqual(status["launch"]["state"], "launching")
        self.assertEqual(status["next_action"], "orchestrator_status")
        self.assertEqual(status["next"]["action"], "orchestrator_status")
        self.assertEqual(status["recovery_classification"]["class"], "monitor")
        self.assertEqual(status["status_line"]["lifecycle"], "launching")
        self.assertEqual(status["status_line"]["actor"], "Implementer")
        self.assertIn("Launching for", status["status_line"]["header"])

    def test_dispatched_job_without_a_live_owner_is_reconciled(self):
        self._rewrite(
            status="running", phase="implement", plan=self.PLAN,
            active_job={"id": "job-stale", "kind": "implementer",
                        "role": "implementer", "status": "dispatched",
                        "path": str(self.folder / "jobs" / "job-stale")},
            active_check=None)
        status = orc.status_run(self.run_id)
        self.assertEqual(status["next_action"], "orchestrator_reconcile")
        self.assertEqual(status["next"]["action"], "orchestrator_reconcile")
        self.assertEqual(status["recovery_classification"]["class"], "reconcile")
        self.assertEqual(status["progression"]["next_action"],
                         "orchestrator_reconcile")

    def test_actor_changes_from_supervisor_to_architect_in_one_attempt(self):
        self._attempt(stage="accept", role="architect", attempt="attempt-accept",
                      route={"provider": "codex", "model": "gpt-6.2-sol",
                             "effort": "high", "billing": "subscription",
                             "route_source": "pinned", "effective": {}})
        commands = [["python3", "-m", "unittest"]]
        self._rewrite(
            status="running", phase="accept", plan=self.PLAN,
            active_job=None,
            active_check={"id": "check-1", "argv": commands[0],
                          "started_at": "2026-01-01T00:00:00+00:00",
                          **_check_identity()},
            check_progress={"identity": {"argv": commands},
                            "evidence": {"commands": []}})
        during_check = orc.status_run(self.run_id)["status_line"]
        self.assertEqual(during_check["actor"], "Supervisor")
        self.assertEqual(during_check["lifecycle"], "verifying")
        job = self._launched_job(role="architect", job_id="job-accept")
        self._rewrite(status="running", phase="accept", plan=self.PLAN,
                      active_check=None, active_job=job)
        during_architect = orc.status_run(self.run_id)["status_line"]
        self.assertEqual(during_architect["attempt_id"],
                         during_check["attempt_id"])
        self.assertEqual(during_architect["actor"], "Architect")
        self.assertEqual(during_architect["lifecycle"], "running")
        self.assertEqual(during_architect["model"], "gpt-6.2-sol")
        self.assertNotEqual(during_architect["revision"],
                            during_check["revision"])

    def test_quiet_poll_is_read_only_and_semantically_stable(self):
        self._attempt()
        self._rewrite(status="running", phase="implement", plan=self.PLAN,
                      correction=CORRECTION,
                      active_job=self._launched_job(), active_check=None)
        state_path = self.folder / "state.json"
        journal_path = self.folder / orc.JOURNAL_FILE
        state_bytes = state_path.read_bytes()
        journal_len = len(journal_path.read_bytes())
        first = orc.status_run(self.run_id)
        second = orc.status_run(self.run_id)
        self.assertEqual(state_path.read_bytes(), state_bytes)
        self.assertEqual(len(journal_path.read_bytes()), journal_len)
        self.assertEqual(first["status_line"]["revision"],
                         second["status_line"]["revision"])
        with patch.object(orc.time, "monotonic",
                          return_value=time.monotonic() + 61):
            ticked = orc.status_run(self.run_id)["status_line"]
        # Elapsed time is presentation only; it must not force a new post.
        self.assertEqual(ticked["revision"], first["status_line"]["revision"])
        self.assertNotEqual(ticked["header"], first["status_line"]["header"])

    # -- correction round 1: recovery, ownership and display boundaries --

    def test_expired_check_status_and_recovery_share_one_accepted_decision(self):
        commands = [["python3", "-m", "unittest", "--dead-check-sentinel"]]
        dead = dead_process_identity()
        self._attempt(stage="verify", role=None, agent_label="Supervisor",
                      attempt="attempt-check", boot_id="another-boot",
                      monotonic_started=1.0,
                      task="Run supervisor verification: ...")
        self._rewrite(
            status="running", phase="verify", plan=self.PLAN,
            active_job=None,
            active_check={"id": "check-1", "argv": commands[0],
                          "pid": dead["pid"], "pid_start": None,
                          "pgid": dead["pgid"], "sid": dead["sid"]},
            check_progress={"identity": {"argv": commands},
                            "evidence": {"commands": [{"argv": commands[0]}]}})
        status, failed = self._mcp_json("orchestrator_status",
                                   {"run_id": self.run_id})
        self.assertFalse(failed, status)
        line = status["status_line"]
        # One current decision, accepted by the MCP reconcile tool.
        self.assertEqual(status["next_action"], "orchestrator_reconcile")
        self.assertEqual(status["next"]["action"], "orchestrator_reconcile")
        self.assertEqual(status["progression"]["next_action"],
                         "orchestrator_reconcile")
        self.assertEqual(status["recovery_classification"]["class"], "reconcile")
        self.assertEqual(status["recovery_classification"]["next_action"],
                         "orchestrator_reconcile")
        self.assertEqual(status["launch"]["state"], "blocked")
        self.assertEqual(status["launch"]["blocked_by"]["code"],
                         "verification_ownership_unproven")
        self.assertEqual(line["lifecycle"], "blocked")
        self.assertEqual(line["actor"], "Operator")
        self.assertIn("Blocked", line["header"])
        self.assertIn("Blocked: verification_ownership_unproven", line["detail"])
        self.assertNotIn("Unknown", line["text"])
        self.assertNotIn("--dead-check-sentinel", line["text"])
        reconciled, reconcile_failed = self._mcp_json(
            "orchestrator_reconcile", {"run_id": self.run_id})
        self.assertFalse(reconcile_failed, reconciled)
        self.assertEqual(reconciled["status"], "paused")
        state = self._state()
        self.assertEqual(state["status"], "paused")
        self.assertIsNone(state.get("active_check"))

    def test_stopped_worker_is_reconciled_not_observed(self):
        dead = dead_process_identity()
        jobdir = self.folder / "jobs" / "job-dead"
        jobdir.mkdir(parents=True)
        orc.atomic_json(jobdir / "execution.json", {"status": "running"})
        self._attempt(attempt="attempt-dead", boot_id="another-boot",
                      monotonic_started=1.0)
        self._rewrite(
            status="running", phase="implement", plan=self.PLAN,
            correction=CORRECTION, active_check=None,
            active_job={"id": "job-dead", "kind": "implementer",
                        "role": "implementer", "status": "running",
                        "path": str(jobdir), "pid": dead["pid"],
                        "pgid": dead["pgid"], "sid": dead["sid"]})
        status, failed = self._mcp_json("orchestrator_status",
                                   {"run_id": self.run_id})
        self.assertFalse(failed, status)
        line = status["status_line"]
        self.assertEqual(status["next_action"], "orchestrator_reconcile")
        self.assertEqual(status["next"]["action"], "orchestrator_reconcile")
        self.assertEqual(status["recovery_classification"]["class"], "reconcile")
        self.assertEqual(status["launch"]["state"], "blocked")
        self.assertFalse(status["launch"]["model_active"])
        self.assertEqual(status["launch"]["blocked_by"]["code"], "worker_stopped")
        self.assertIn("worker process is not running",
                      status["launch"]["statement"])
        self.assertEqual(line["lifecycle"], "blocked")
        self.assertEqual(line["actor"], "Operator")
        self.assertIn("Blocked", line["header"])
        self.assertIn("Blocked: worker_stopped", line["detail"])
        self.assertNotIn("Unknown", line["text"])
        self.assertIn("reconciliation of the stopped attempt", line["detail"])
        reconciled, reconcile_failed = self._mcp_json(
            "orchestrator_reconcile", {"run_id": self.run_id})
        self.assertFalse(reconcile_failed, reconciled)
        state = self._state()
        self.assertEqual(state["status"], "paused")
        self.assertIsNone(state.get("active_job"))

    def test_live_quiet_worker_is_observed_without_a_redispatch(self):
        identity = _check_identity()
        jobdir = self.folder / "jobs" / "job-live"
        jobdir.mkdir(parents=True)
        orc.atomic_json(jobdir / "execution.json", {"status": "running"})
        self._attempt(attempt="attempt-live")
        self._rewrite(
            status="running", phase="implement", plan=self.PLAN,
            correction=CORRECTION, active_check=None,
            active_job={"id": "job-live", "kind": "implementer",
                        "role": "implementer", "status": "running",
                        "path": str(jobdir), **identity})
        status, failed = self._mcp_json("orchestrator_status",
                                   {"run_id": self.run_id})
        self.assertFalse(failed, status)
        line = status["status_line"]
        self.assertEqual(status["next_action"], "orchestrator_status")
        self.assertEqual(status["recovery_classification"]["class"], "monitor")
        self.assertEqual(status["launch"]["state"], "running")
        self.assertTrue(status["launch"]["model_active"])
        self.assertEqual(line["lifecycle"], "running")
        self.assertEqual(line["actor"], "Implementer")
        self.assertNotIn("Blocked", line["header"])
        self.assertIn("Next: supervisor verification after this report.",
                      line["detail"])

    def test_stopped_worker_with_durable_completion_is_recoverable(self):
        dead = dead_process_identity()
        jobdir = self.folder / "jobs" / "job-complete"
        jobdir.mkdir(parents=True)
        for name, payload in {
                "execution.json": {"status": "complete", "returncode": 0},
                "report.json": {"contract_version": 2, "status": "complete"},
                "completion.json": {"final_snapshot": {}}}.items():
            orc.atomic_json(jobdir / name, payload)
        self._attempt(attempt="attempt-complete", boot_id="another-boot",
                      monotonic_started=1.0)
        self._rewrite(
            status="running", phase="implement", plan=self.PLAN,
            correction=CORRECTION, active_check=None,
            active_job={"id": "job-complete", "kind": "implementer",
                        "role": "implementer", "status": "running",
                        "path": str(jobdir), "pid": dead["pid"],
                        "pgid": dead["pgid"], "sid": dead["sid"]})
        status, failed = self._mcp_json("orchestrator_status",
                                   {"run_id": self.run_id})
        self.assertFalse(failed, status)
        line = status["status_line"]
        self.assertTrue(status["stage_progress"]["recovery_ready"])
        self.assertEqual(status["next_action"], "orchestrator_stage")
        self.assertEqual(status["recovery_classification"]["class"], "advance")
        self.assertEqual(status["launch"]["state"], "finished")
        self.assertEqual(line["lifecycle"], "finished")
        self.assertEqual(line["actor"], "Implementer")
        self.assertNotIn("Unknown", line["text"])
        self.assertIn("recovery of the finished attempt", line["detail"])

    def test_fallback_authorization_action_is_complete_in_status_and_stage(self):
        state = self._rewrite(status="needs_fallback_approval",
                              phase="implement", plan=self.PLAN,
                              pause_reason="the primary route failed")
        run_id = state["id"]
        expected = (f"operator: approve-fallback {run_id} --role <role> "
                    f"--confirm approve-fallback:{run_id}")
        self.assertGreater(len(expected), 80)
        status, failed = self._mcp_json("orchestrator_status",
                                   {"run_id": self.run_id})
        self.assertFalse(failed, status)
        self.assertEqual(status["next_action"], expected)
        self.assertEqual(status["next"]["action"], expected)
        self.assertEqual(status["progression"]["next_action"], expected)
        self.assertEqual(status["stage_progress"]["next_action"], expected)
        self.assertEqual(status["recovery_classification"]["next_action"],
                         "operator:approve-fallback")
        stage = orc.stage_run(self.run_id)
        self.assertFalse(stage["ok"])
        self.assertEqual(stage["next_action"], expected)
        self.assertEqual(stage["next"]["action"], expected)
        # Only the display text is bounded.
        self.assertLessEqual(len(status["status_line"]["text"]),
                             220 + 1 + 320)

    def test_live_fallback_job_route_overrides_the_pre_dispatch_selection(self):
        identity = _check_identity()
        jobdir = self.folder / "jobs" / "job-fallback"
        jobdir.mkdir(parents=True)
        orc.atomic_json(jobdir / "execution.json", {"status": "running"})
        self._attempt(attempt="attempt-fallback")
        state = self._rewrite(
            status="running", phase="implement", plan=self.PLAN,
            correction=CORRECTION, active_check=None,
            active_job={"id": "job-fallback", "kind": "implementer",
                        "role": "implementer", "status": "running",
                        "path": str(jobdir), **identity,
                        "route": {"provider": "codex",
                                  "model": "gpt-fixture-exact",
                                  "effort": "medium",
                                  "billing": "subscription",
                                  "fallback": True}})
        status, failed = self._mcp_json("orchestrator_status",
                                   {"run_id": self.run_id})
        self.assertFalse(failed, status)
        line = status["status_line"]
        self.assertEqual(status["next_action"], "orchestrator_status")
        self.assertEqual(status["stage_progress"]["model"], "gpt-fixture-exact")
        self.assertEqual(status["stage_progress"]["effort"], "medium")
        self.assertEqual(line["model"], "gpt-fixture-exact")
        self.assertEqual(line["model_display"], "GPT Fixture Exact")
        self.assertEqual(line["provider_label"], "Codex")
        self.assertEqual(line["effort"], "medium")
        self.assertIn("Codex / GPT Fixture Exact · Medium", line["header"])
        self.assertIn("approved fallback", line["header"])
        self.assertEqual(status["next"]["model"], "gpt-fixture-exact")
        self.assertEqual(status["next"]["effort"], "medium")
        # The mutable configured pin is never substituted or rewritten.
        self.assertEqual(state["model_routes"]["implementer"]["model"],
                         "opencode-go/deepseek-v4.1-flash")

    def test_attempt_fallback_attribution_survives_a_job_route_without_marker(self):
        identity = _check_identity()
        jobdir = self.folder / "jobs" / "job-worker-fallback"
        jobdir.mkdir(parents=True)
        orc.atomic_json(jobdir / "execution.json", {"status": "running"})
        self._attempt(
            attempt="attempt-worker-fallback",
            route={"provider": "opencode",
                   "worker_provider": "opencode-go",
                   "model": "opencode-go/deepseek-v4.1-flash",
                   "effort": "high", "billing": "go",
                   "route_source": "approved_worker_fallback",
                   "differs_from_configured": True,
                   "effective": {}})
        self._rewrite(
            status="running", phase="implement", plan=self.PLAN,
            correction=CORRECTION, active_check=None,
            active_job={"id": "job-worker-fallback", "kind": "implementer",
                        "role": "implementer", "status": "running",
                        "path": str(jobdir), **identity,
                        "route": {"provider": "codex",
                                  "model": "gpt-fixture-exact",
                                  "effort": "medium",
                                  "billing": "subscription"}})
        line = self._mcp_json("orchestrator_status",
                         {"run_id": self.run_id})[0]["status_line"]
        self.assertEqual(line["model"], "gpt-fixture-exact")
        self.assertEqual(line["effort"], "medium")
        self.assertIn("approved fallback", line["header"])

    def test_queued_verification_hides_argv_and_names_the_supervisor(self):
        sentinel = "--ARGV-SENTINEL-2f9c"
        self._rewrite(
            status="running", phase="verify",
            plan={"batches": [{"title": "toy value", "goal": "change app",
                               "checks": [["python3", "-m", "unittest",
                                           sentinel]]}]},
            active_job=None, active_check=None)
        status, failed = self._mcp_json("orchestrator_status",
                                   {"run_id": self.run_id})
        self.assertFalse(failed, status)
        line = status["status_line"]
        self.assertEqual(line["lifecycle"], "queued")
        self.assertEqual(line["actor"], "Supervisor")
        self.assertIsNone(line["model"])
        self.assertIsNone(line["effort"])
        self.assertIn("Supervisor", line["header"])
        self.assertIn("Queued", line["header"])
        self.assertNotIn("model unavailable", line["header"])
        self.assertNotIn("effort unavailable", line["header"])
        self.assertIn("verification", line["detail"].lower())
        self.assertNotIn(sentinel, json.dumps(status["status_line"]))
        self.assertNotIn(sentinel, json.dumps(status["next"]))
        self.assertNotIn(sentinel, json.dumps(
            status["stage_progress"]["next_preview"]))
        # The raw structured check data stays available to its existing
        # consumers; only the chat projection is sanitized.
        self.assertIn(sentinel, json.dumps(self._state()["plan"]))

    def test_cancelled_run_is_not_reported_as_complete(self):
        self._attempt()
        self._end(outcome="cancelled", next_action="none")
        self._rewrite(status="cancelled", phase="implement", plan=self.PLAN,
                      active_job=None, active_check=None)
        status, failed = self._mcp_json("orchestrator_status",
                                   {"run_id": self.run_id})
        self.assertFalse(failed, status)
        line = status["status_line"]
        self.assertEqual(status["next_action"], "none")
        self.assertEqual(line["lifecycle"], "cancelled")
        self.assertEqual(line["actor"], "Run")
        self.assertIn("Cancelled", line["header"])
        self.assertNotIn("Complete", line["header"])
        self.assertIn("run cancelled", line["detail"])
        self.assertEqual(line["run_status"], "cancelled")

    # -- correction round 2: recoverable completion and attachment evidence --

    def _recoverable_correction(self):
        jobdir = self.folder / "jobs" / "job-recoverable"
        jobdir.mkdir(parents=True, exist_ok=True)
        report = {"contract_version": 2, "status": "complete",
                  "summary": "corrected toy value", "files": ["app.py"],
                  "tests": ["focused"], "evidence": ["app.py:1"],
                  "unknowns": [], "blocker": ""}
        orc.atomic_json(jobdir / "execution.json",
                        {"status": "complete", "returncode": 0})
        orc.atomic_json(jobdir / "report.json", report)
        orc.atomic_json(jobdir / "completion.json",
                        {"final_snapshot": orc.source_snapshot(self.project)})
        return self._rewrite(
            status="running", phase="implement", plan=self.PLAN,
            correction=CORRECTION, active_check=None,
            active_job={"id": "job-recoverable", "kind": "implementer",
                        "role": "implementer", "status": "running",
                        "path": str(jobdir), "created_at": orc.now(),
                        **dead_process_identity()})

    def test_reconcile_preserves_a_recoverable_stopped_correction(self):
        self._recoverable_correction()
        status, failed = self._mcp_json("orchestrator_status",
                                   {"run_id": self.run_id})
        self.assertFalse(failed, status)
        self.assertTrue(status["stage_progress"]["recovery_ready"])
        self.assertEqual(status["next_action"], "orchestrator_stage")
        self.assertEqual(status["recovery_classification"]["class"], "advance")
        # A stale reconcile decision must not discard the available completion.
        refused, reconcile_failed = self._mcp_json(
            "orchestrator_reconcile", {"run_id": self.run_id})
        self.assertTrue(reconcile_failed, refused)
        self.assertIn("orchestrator_stage", refused["error"])
        retained = self._state()
        self.assertEqual(retained["status"], "running")
        self.assertEqual(retained["active_job"]["id"], "job-recoverable")
        self.assertFalse(any(job.get("id") == "job-recoverable"
                             for job in retained.get("failed_jobs", [])))
        self.assertTrue((self.folder / "jobs" / "job-recoverable"
                         / "report.json").is_file())
        # Normal stage recovery consumes the report without a second worker.
        history = self.root / "progress-history"
        before = history.read_text() if history.exists() else ""
        recovered = self._mcp_json("orchestrator_stage",
                                   {"run_id": self.run_id})
        self.assertFalse(recovered[1], recovered[0])
        recovered = recovered[0]
        self.assertTrue(recovered["ok"], recovered)
        self.assertEqual(recovered["stage"], "implement")
        self.assertEqual(recovered["next_phase"], "verify")
        self.assertEqual(recovered["report"]["status"], "complete")
        recovered_state = self._state()
        self.assertIsNone(recovered_state.get("active_job"))
        self.assertEqual(recovered_state["completed_jobs"][-1]["id"],
                         "job-recoverable")
        self.assertEqual(recovered_state["implementation"]["summary"],
                         "corrected toy value")
        self.assertEqual(recovered_state["phase"], "verify")
        after = history.read_text() if history.exists() else ""
        self.assertEqual(after, before)

    def _malformed_correction(self, identity=None):
        jobdir = self.folder / "jobs" / "job-malformed"
        jobdir.mkdir(parents=True, exist_ok=True)
        report = {"contract_version": 2, "status": "complete",
                  "summary": "corrected toy value", "files": ["app.py"],
                  "tests": ["focused"], "evidence": ["app.py:1"],
                  "unknowns": [], "blocker": ""}
        # Wrong shape: a non-object execution record.  The artifacts around it
        # are otherwise complete, so only the typed execution boundary rejects it.
        (jobdir / "execution.json").write_text("[]\n", encoding="utf-8")
        orc.atomic_json(jobdir / "report.json", report)
        orc.atomic_json(jobdir / "completion.json",
                        {"final_snapshot": orc.source_snapshot(self.project)})
        return self._rewrite(
            status="running", phase="implement", plan=self.PLAN,
            correction=CORRECTION, active_check=None,
            active_job={"id": "job-malformed", "kind": "implementer",
                        "role": "implementer", "status": "running",
                        "path": str(jobdir), "created_at": orc.now(),
                        **(identity or dead_process_identity())})

    def test_malformed_execution_record_reconciles_via_stdio(self):
        self._malformed_correction()
        status, failed = self._mcp_json("orchestrator_status",
                                   {"run_id": self.run_id})
        self.assertFalse(failed, status)
        # A wrong-shaped record is not recoverable, so status and recovery
        # agree on the reconciliation action instead of the stage call.
        self.assertFalse(status["stage_progress"]["recovery_ready"])
        self.assertEqual(status["next_action"], "orchestrator_reconcile")
        self.assertEqual(status["recovery_classification"]["class"], "reconcile")

        # The real stdio handler must answer, not raise AttributeError and hang.
        send, recv = self._stdio()
        send({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
              "params": {"name": "orchestrator_reconcile",
                         "arguments": {"run_id": self.run_id}}})
        payload, reconcile_failed = self._mcp_payload(recv())
        self.assertFalse(reconcile_failed, payload)
        self.assertTrue(payload["ok"], payload)
        self.assertEqual(payload["status"], "paused")
        self.assertEqual(payload["next_action"], "orchestrator_resume")
        state = self._state()
        self.assertIsNone(state.get("active_job"))
        self.assertEqual(state["status"], "paused")
        self.assertTrue(any(job.get("id") == "job-malformed"
                            and job.get("status") == "reconciled_incomplete"
                            for job in state.get("failed_jobs", [])))

    def test_malformed_execution_record_keeps_a_proven_live_job(self):
        self._malformed_correction(identity=_check_identity())
        status, failed = self._mcp_json("orchestrator_status",
                                   {"run_id": self.run_id})
        self.assertFalse(failed, status)
        self.assertEqual(status["next_action"], "orchestrator_status")

        send, recv = self._stdio()
        send({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
              "params": {"name": "orchestrator_reconcile",
                         "arguments": {"run_id": self.run_id}}})
        payload, reconcile_failed = self._mcp_payload(recv())
        self.assertTrue(reconcile_failed, payload)
        self.assertIn("alive", payload["error"])
        state = self._state()
        self.assertEqual(state["status"], "running")
        self.assertEqual(state["active_job"]["id"], "job-malformed")
        self.assertFalse(any(job.get("id") == "job-malformed"
                             for job in state.get("failed_jobs", [])))

    def test_malformed_execution_record_stage_recovery_is_bounded(self):
        self._malformed_correction()
        result = self.stage()
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["next_action"], "orchestrator_reconcile")
        self.assertIn("not proven stopped", result["error"])
        self.assertIn("reconciliation", result["pause_reason"])
        state = self._state()
        self.assertEqual(state["status"], "uncertain")
        self.assertEqual(state["active_job"]["id"], "job-malformed")

    def test_live_job_without_a_journal_marker_reports_its_saved_evidence(self):
        identity = _check_identity()
        jobdir = self.folder / "jobs" / "job-nomarker"
        jobdir.mkdir(parents=True)
        orc.atomic_json(jobdir / "execution.json", {"status": "running"})
        self._rewrite(
            status="running", phase="implement", plan=self.PLAN,
            correction=CORRECTION, active_check=None,
            active_job={"id": "job-nomarker", "kind": "implementer",
                        "role": "implementer", "status": "running",
                        "path": str(jobdir), **identity,
                        "route": {"provider": "opencode",
                                  "worker_provider": "opencode-go",
                                  "model": "opencode-go/deepseek-v4.1-flash",
                                  "effort": "high", "billing": "go"}})
        status, failed = self._mcp_json("orchestrator_status",
                                   {"run_id": self.run_id})
        self.assertFalse(failed, status)
        line = status["status_line"]
        self.assertEqual(status["next_action"], "orchestrator_status")
        self.assertEqual(status["next"]["action"], "orchestrator_status")
        self.assertEqual(status["progression"]["next_action"],
                         "orchestrator_status")
        self.assertEqual(status["recovery_classification"]["class"], "monitor")
        self.assertEqual(status["launch"]["state"], "running")
        self.assertEqual(line["actor"], "Implementer")
        self.assertEqual(line["lifecycle"], "running")
        self.assertEqual(line["provider_label"], "OpenCode Go")
        self.assertEqual(line["model"], "opencode-go/deepseek-v4.1-flash")
        self.assertEqual(line["effort"], "high")
        self.assertEqual(line["batch"], "Batch 1/1")
        self.assertIsNone(line["elapsed_seconds"])
        self.assertIn(CORRECTION, line["task"])
        self.assertIn("Correct batch 1", line["task"])
        self.assertIn("Running · elapsed unavailable", line["header"])

    def test_owned_dispatched_job_without_a_marker_shares_observation(self):
        identity = _check_identity()
        jobdir = self.folder / "jobs" / "job-dispatched-nomarker"
        jobdir.mkdir(parents=True)
        self._rewrite(
            status="running", phase="implement", plan=self.PLAN,
            correction=CORRECTION, active_check=None,
            active_job={"id": "job-dispatched-nomarker",
                        "kind": "implementer", "role": "implementer",
                        "status": "dispatched", "path": str(jobdir),
                        **identity})
        status, failed = self._mcp_json("orchestrator_status",
                                   {"run_id": self.run_id})
        self.assertFalse(failed, status)
        line = status["status_line"]
        for action in (status["next_action"], status["next"]["action"],
                       status["progression"]["next_action"],
                       status["recovery_classification"]["next_action"]):
            self.assertEqual(action, "orchestrator_status")
        self.assertEqual(status["recovery_classification"]["class"], "monitor")
        self.assertEqual(status["launch"]["state"], "launching")
        self.assertFalse(status["launch"]["model_active"])
        self.assertEqual(line["actor"], "Implementer")
        self.assertEqual(line["lifecycle"], "launching")
        self.assertIn("Launching", line["header"])

    def test_expired_check_without_a_marker_names_its_blocker(self):
        commands = [["python3", "-m", "unittest",
                     "--expired-marker-sentinel"]]
        dead = dead_process_identity()
        self._rewrite(
            status="running", phase="verify", plan=self.PLAN,
            active_job=None,
            active_check={"id": "check-marker", "argv": commands[0],
                          "pid": dead["pid"], "pid_start": None,
                          "pgid": dead["pgid"], "sid": dead["sid"]},
            check_progress={"identity": {"argv": commands},
                            "evidence": {"commands": [{"argv": commands[0]}]}})
        status, failed = self._mcp_json("orchestrator_status",
                                   {"run_id": self.run_id})
        self.assertFalse(failed, status)
        line = status["status_line"]
        self.assertEqual(status["next_action"], "orchestrator_reconcile")
        self.assertEqual(status["next"]["action"], "orchestrator_reconcile")
        self.assertEqual(status["progression"]["next_action"],
                         "orchestrator_reconcile")
        self.assertEqual(status["recovery_classification"]["class"], "reconcile")
        self.assertEqual(status["recovery_classification"]["next_action"],
                         "orchestrator_reconcile")
        self.assertEqual(status["launch"]["state"], "blocked")
        self.assertEqual(status["launch"]["blocked_by"]["code"],
                         "verification_ownership_unproven")
        self.assertEqual(line["actor"], "Operator")
        self.assertEqual(line["lifecycle"], "blocked")
        self.assertIn("Blocked", line["header"])
        self.assertIn("Blocked: verification_ownership_unproven",
                      line["detail"])
        self.assertNotIn("Queued", line["text"])
        self.assertNotIn("--expired-marker-sentinel", line["text"])
        reconciled, reconcile_failed = self._mcp_json(
            "orchestrator_reconcile", {"run_id": self.run_id})
        self.assertFalse(reconcile_failed, reconciled)
        self.assertIsNone(self._state().get("active_check"))

    def test_finished_verification_keeps_supervisor_and_names_the_reviewer(self):
        self._attempt(stage="verify", role=None, agent_label="Supervisor",
                      started_ago=10,
                      route={"provider": "supervisor", "model": None,
                             "effort": None, "effective": {}})
        self._end(stage="verify", attempt="attempt-1", elapsed=4.0,
                  next_action="orchestrator_stage")
        self._rewrite(status="running", phase="review", plan=self.PLAN,
                      active_job=None, active_check=None)
        status = orc.status_run(self.run_id)
        line = status["status_line"]
        self.assertEqual(status["next_action"], "orchestrator_stage")
        self.assertEqual(line["actor"], "Supervisor")
        self.assertEqual(line["lifecycle"], "finished")
        self.assertIn("Supervisor · Batch 1/1 · Finished in 4s",
                      line["header"])
        self.assertNotIn("model unavailable", line["header"])
        self.assertNotIn("effort unavailable", line["header"])
        self.assertIn("Next: fresh independent review.", line["detail"])

    def test_live_fallback_route_without_effort_does_not_inherit_it(self):
        identity = _check_identity()
        jobdir = self.folder / "jobs" / "job-noeffort"
        jobdir.mkdir(parents=True)
        orc.atomic_json(jobdir / "execution.json", {"status": "running"})
        self._attempt(attempt="attempt-noeffort")
        self._rewrite(
            status="running", phase="implement", plan=self.PLAN,
            correction=CORRECTION, active_check=None,
            active_job={"id": "job-noeffort", "kind": "implementer",
                        "role": "implementer", "status": "running",
                        "path": str(jobdir), **identity,
                        "route": {"provider": "codex",
                                  "model": "gpt-fixture-exact",
                                  "effort": None,
                                  "billing": "subscription",
                                  "fallback": True}})
        status, failed = self._mcp_json("orchestrator_status",
                                   {"run_id": self.run_id})
        self.assertFalse(failed, status)
        line = status["status_line"]
        self.assertEqual(line["provider_label"], "Codex")
        self.assertEqual(line["model"], "gpt-fixture-exact")
        self.assertEqual(line["model_display"], "GPT Fixture Exact")
        self.assertIsNone(line["effort"])
        self.assertIn("Codex / GPT Fixture Exact · effort unavailable",
                      line["header"])
        self.assertNotIn("High", line["header"])
        self.assertIn("approved fallback", line["header"])
        self.assertIsNone(status["stage_progress"]["effort"])
        self.assertIsNone(status["next"]["effort"])


class ControllingChatLifecycleTests(unittest.TestCase):
    """One disposable run: review, correction, fresh review, acceptance."""

    def setUp(self):
        ControlTests.setUp(self)
        self.runs = self.root / "v124-runs"
        self.history = self.root / "v124-history"
        self.fakebin = _write_fake_cli(self.root)
        self.env = {"PATH": str(self.fakebin) + ":" + os.environ["PATH"],
                    "FAKE_HISTORY": str(self.history), "OPENAI_API_KEY": ""}
        self.state_patch = patch.object(orc, "DEFAULT_STATE", self.runs)
        self.state_patch.start()
        self.addCleanup(self.state_patch.stop)
        self.env_patch = patch.dict(os.environ, self.env)
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        self.history.mkdir(parents=True, exist_ok=True)
        started = orc.start_run(project=str(self.project),
                                goal="Keep the controlling chat in one turn",
                                host="codex", skip_doctor=True, interactive=True)
        self.run_id = started["run_id"]
        self.folder = self.runs / self.run_id
        self.payloads = []

    def _mcp(self, name, arguments):
        response = orc.mcp_handle({
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": name, "arguments": arguments}})
        payload = json.loads(response["result"]["content"][0]["text"])
        if response["result"].get("isError"):
            self.fail(f"{name} failed: {payload}")
        return payload

    def _stage(self, expected):
        payload = self._mcp("orchestrator_stage", {"run_id": self.run_id})
        self.assertTrue(payload["ok"], payload)
        self.assertEqual(payload["stage"], expected, payload)
        self.payloads.append(payload)
        return payload

    def _state(self):
        return orc.load(self.run_id)[1]

    def _journal(self):
        return _records(self.folder)

    def _starts(self, stage=None):
        rows = [row for row in self._journal()
                if row.get("event") == "stage_start"]
        if stage:
            rows = [row for row in rows if row.get("stage") == stage]
        return rows

    def _jobs(self, role):
        return [job for job in self._state().get("completed_jobs", [])
                if job.get("role") == role]

    def test_single_turn_correction_to_final_verdict(self):
        self._stage("plan")
        self._stage("implement")
        verify_results = []
        verify_thread = threading.Thread(target=lambda: verify_results.append(
            self._mcp("orchestrator_stage", {"run_id": self.run_id})))
        verify_thread.start()
        try:
            _wait_for(lambda: orc.status_run(self.run_id)["status_line"]
                      ["lifecycle"] == "verifying")
            check_status = self._mcp("orchestrator_status",
                                     {"run_id": self.run_id})
        finally:
            verify_thread.join(timeout=60)
        self.assertFalse(verify_thread.is_alive())
        self.assertEqual(len(verify_results), 1)
        self.assertTrue(verify_results[0]["ok"], verify_results[0])
        self.payloads.append(verify_results[0])
        observed_check = check_status["status_line"]
        self.assertEqual(observed_check["actor"], "Supervisor")
        self.assertEqual(observed_check["check"], {"ordinal": 1, "total": 1})
        self.assertIsNone(observed_check["model"])
        self.assertIsNone(observed_check["effort"])
        self.assertIn("Supervisor · check 1/1", observed_check["header"])
        self.assertIn("Verifying for", observed_check["header"])
        self.assertIsNotNone(observed_check["elapsed_seconds"])
        self.assertEqual(check_status["next_action"], "orchestrator_status")
        first_verification = self._state()["verification"]["path"]
        # A durable historical refusal with its own artifact and journal event
        # precedes the first successful review.  Resume clears the pause; the
        # refusal must remain audit evidence, not the live blocker.
        historical_dir = self.folder / "jobs" / "reviewer-historical"
        historical_dir.mkdir(parents=True)
        _append(self.folder, {"event": "stage_start", "stage": "review",
                              "role": "reviewer", "agent_label": "Reviewer",
                              "task": "Review the first candidate",
                              "attempt": "review-historical"})
        with patch.object(orc._STAGE_CONTEXT, "attempt", "review-historical",
                          create=True):
            orc._record_prelaunch_refusal(
                self.folder, self._state(), historical_dir, {},
                "reviewer-historical", "reviewer", "reviewer",
                reason_code="transport_too_large",
                reasons=["140000 exceeds 129501"])
        _append(self.folder, {"event": "stage_end", "stage": "review",
                              "attempt": "review-historical",
                              "outcome": "blocked",
                              "error": ("Dispatch not attempted: "
                                        "140000 exceeds 129501")})
        historical_artifact = historical_dir / "preflight-rejected.json"
        self.assertEqual(
            json.loads(historical_artifact.read_text())["attempt"],
            "review-historical")
        resumed = orc.resume_run(self.run_id)
        self.assertEqual(resumed["status"], "running")
        self._stage("review")
        first_review = self._jobs("reviewer")
        self.assertEqual(len(first_review), 1)

        correction_verdict = self._stage("accept")
        self.assertEqual(correction_verdict["status"], "running")
        self.assertEqual(correction_verdict["next_action"],
                         "orchestrator_stage")
        self.assertEqual(correction_verdict["next"]["phase"], "implement")
        self.assertEqual(correction_verdict["report"]["verdict"],
                         "changes_required")
        self.assertIn("not the approved", correction_verdict["report"]["reason"])
        self.assertIn("approved value",
                      correction_verdict["report"]["correction"])
        self.assertEqual(self._state()["corrections"], 1)
        self.assertEqual((self.project / "app.py").read_text(),
                         'value = "unapproved"\n')

        # The correction is held open while the controlling chat attaches.
        release = self.root / "release-correction"
        results = []
        with patch.dict(os.environ,
                        {"FAKE_CORRECTION_RELEASE": str(release)}):
            thread = threading.Thread(target=lambda: results.append(
                self._mcp("orchestrator_stage", {"run_id": self.run_id})))
            thread.start()
            try:
                _wait_for(lambda: orc.status_run(self.run_id)["stage_progress"]
                          .get("activity", "").endswith("worker reasoning"),
                          timeout=30)
                attached = self._mcp("orchestrator_status",
                                     {"run_id": self.run_id})
                self.assertEqual(attached["next_action"],
                                 "orchestrator_status")
                self.assertEqual(attached["next"]["action"],
                                 "orchestrator_status")
                self.assertEqual(attached["progression"]["next_action"],
                                 "orchestrator_status")
                self.assertEqual(
                    attached["recovery_classification"]["class"], "monitor")
                progress = attached["stage_progress"]
                self.assertTrue(progress["active"])
                self.assertTrue(progress["launch"]["model_active"])
                line = attached["status_line"]
                self.assertEqual(line["actor"], "Implementer")
                self.assertEqual(line["model"],
                                 "opencode-go/deepseek-v4.1-flash")
                self.assertEqual(line["provider_label"], "OpenCode Go")
                self.assertEqual(line["model_display"], "DeepSeek V4.1 Flash")
                self.assertEqual(line["effort"], "high")
                self.assertEqual(line["batch"], "Batch 1/1")
                self.assertEqual(line["lifecycle"], "running")
                self.assertGreater(line["elapsed_seconds"], 0)
                self.assertIn(CORRECTION, line["task"])
                self.assertIn("Correct batch 1", line["task"])
                self.assertIn("Next: supervisor verification after this report.",
                              line["detail"])
                observed_line = {
                    "header": line["header"], "revision": line["revision"],
                    "model": line["model"], "effort": line["effort"],
                    "batch": line["batch"], "task": line["task"],
                    "elapsed_seconds": line["elapsed_seconds"]}
                # Analysis and observed attempts correlate without a
                # duplicate dispatch while status was read.
                implement_starts = self._starts("implement")
                self.assertEqual(len(implement_starts), 2)
                self.assertEqual(len(self._jobs("implementer")), 1)
                polled = self._mcp("orchestrator_status",
                                   {"run_id": self.run_id})
                self.assertEqual(polled["status_line"]["revision"],
                                 line["revision"])
                self.assertEqual(len(self._starts("implement")), 2)
            finally:
                release.touch()
                thread.join(timeout=30)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(results), 1)
        corrected = results[0]
        self.payloads.append(corrected)
        self.assertTrue(corrected["ok"], corrected)
        self.assertEqual(corrected["stage"], "implement")
        self.assertEqual(corrected["next_phase"], "verify")
        self.assertEqual((self.project / "app.py").read_text(),
                         'value = "approved"\n')

        self._stage("verify")
        second_verification = self._state()["verification"]["path"]
        self.assertNotEqual(first_verification, second_verification)
        self.assertTrue(Path(first_verification).is_file())
        self.assertTrue(Path(second_verification).is_file())
        # The historical refusal event is now outside the bounded 200-record
        # tail.  A freshly verified review is runnable and the continuation
        # admits exactly one Review stage and one Reviewer job.
        for index in range(210):
            _append(self.folder, {"event": "fixture_history", "index": index})
        attached = self._mcp("orchestrator_status", {"run_id": self.run_id})
        self.assertEqual(attached["next_action"], "orchestrator_stage")
        self.assertIsNone(attached["stage_progress"]["launch"]["blocked_by"])
        self.assertIn("Next: fresh independent review",
                      attached["status_line"]["detail"])
        self.assertNotIn("140000", attached["status_line"]["text"])
        for detail in ("quick", "developer"):
            recap = self._mcp("orchestrator_recap",
                              {"run_id": self.run_id, "detail": detail})
            self.assertEqual(recap["next_action"], "orchestrator_stage")
            self.assertNotIn("140000", recap["text"])
        before_reviews = len(self._starts("review"))
        reviewed = self._stage("review")
        self.assertIsNone(reviewed["launch"]["blocked_by"])
        self.assertEqual(reviewed["next_action"], "orchestrator_stage")
        self.assertEqual(len(self._starts("review")), before_reviews + 1)
        reviews = self._jobs("reviewer")
        self.assertEqual(len(reviews), 2)
        self.assertNotEqual(reviews[0]["id"], reviews[1]["id"])
        # The earlier refusal artifact, event and saved state stay readable.
        self.assertTrue(historical_artifact.is_file())
        self.assertEqual(
            json.loads(historical_artifact.read_text())["attempt"],
            "review-historical")
        self.assertTrue(any(
            row.get("event") == "preflight_rejected"
            and row.get("job_id") == "reviewer-historical"
            for row in self._journal()))
        self.assertEqual(
            self._state()["preflight_rejection"]["reason_code"],
            "transport_too_large")
        # The acceptance call runs a fresh check before the Architect; the
        # status actor is the Supervisor for that check, then the Architect.
        accept_results = []
        accept_thread = threading.Thread(target=lambda: accept_results.append(
            self._mcp("orchestrator_stage", {"run_id": self.run_id})))
        accept_thread.start()
        try:
            _wait_for(lambda: orc.status_run(self.run_id)["status_line"]
                      ["lifecycle"] == "verifying")
            accept_check = self._mcp("orchestrator_status",
                                     {"run_id": self.run_id})
            _wait_for(lambda: orc.status_run(self.run_id)["status_line"]
                      ["actor"] == "Architect")
            accept_architect = self._mcp("orchestrator_status",
                                         {"run_id": self.run_id})
        finally:
            accept_thread.join(timeout=120)
        self.assertFalse(accept_thread.is_alive())
        self.assertEqual(len(accept_results), 1)
        final = accept_results[0]
        self.payloads.append(final)
        self.assertTrue(final["ok"], final)
        self.assertEqual(accept_check["stage_progress"]["stage"], "accept")
        self.assertEqual(accept_check["status_line"]["actor"], "Supervisor")
        self.assertEqual(accept_check["status_line"]["check"],
                         {"ordinal": 1, "total": 1})
        self.assertEqual(accept_check["next_action"], "orchestrator_status")
        self.assertEqual(accept_architect["status_line"]["actor"], "Architect")
        self.assertEqual(accept_architect["status_line"]["attempt_id"],
                         accept_check["status_line"]["attempt_id"])
        self.assertNotEqual(accept_architect["status_line"]["revision"],
                            accept_check["status_line"]["revision"])
        self.assertEqual(final["stage"], "accept")
        self.assertEqual(final["status"], "complete")
        self.assertEqual(final["next_action"], "none")
        self.assertEqual(final["report"]["verdict"], "approved")

        state = self._state()
        self.assertEqual(state["corrections"], 1)
        self.assertEqual(state["final_verdict"]["verdict"], "approved")
        status = self._mcp("orchestrator_status", {"run_id": self.run_id})
        self.assertEqual(status["product_version"], orc.PRODUCT_VERSION)
        self.assertEqual(status["next_action"], "none")
        self.assertEqual(status["status_line"]["lifecycle"], "complete")

        # One stage per call, in the order the supervisor returned.
        self.assertEqual([payload["stage"] for payload in self.payloads],
                         ["plan", "implement", "verify", "review", "accept",
                          "implement", "verify", "review", "accept"])
        implement_starts = self._starts("implement")
        self.assertEqual(len(implement_starts), 2)
        self.assertNotEqual(implement_starts[0]["attempt"],
                            implement_starts[1]["attempt"])
        review_starts = self._starts("review")
        # One historical refused marker plus the two admitted review attempts.
        self.assertEqual(len(review_starts), 3)
        self.assertEqual(review_starts[0]["attempt"], "review-historical")
        self.assertNotEqual(review_starts[1]["attempt"],
                            review_starts[2]["attempt"])
        accept_starts = self._starts("accept")
        self.assertEqual(len(accept_starts), 2)
        self.assertNotEqual(accept_starts[0]["attempt"],
                            accept_starts[1]["attempt"])
        # The first Reviewer is for the first candidate; the second Reviewer has
        # a distinct attempt and job for the corrected candidate.
        self.assertNotEqual(self._jobs("reviewer")[0]["id"],
                            self._jobs("reviewer")[1]["id"])
        self.assertEqual(self._state()["batch_index"], 1)
        # Compact, copyable correlation evidence for the implementation report.
        print("V124_EVIDENCE " + json.dumps({
            "run_id": self.run_id,
            "stage_sequence": [payload["stage"] for payload in self.payloads],
            "implement_attempts": [row["attempt"]
                                   for row in implement_starts],
            "implementer_jobs": [job["id"] for job in self._jobs("implementer")],
            "verification_records": [first_verification, second_verification],
            "review_attempts": [row["attempt"] for row in review_starts],
            "reviewer_jobs": [job["id"] for job in self._jobs("reviewer")],
            "accept_attempts": [row["attempt"] for row in accept_starts],
            "final_verdict": state["final_verdict"]["verdict"],
            "corrections": state["corrections"],
            "attached_header": observed_line["header"],
            "attached_model": observed_line["model"],
            "attached_effort": observed_line["effort"],
            "attached_batch": observed_line["batch"],
            "attached_task": observed_line["task"],
            "attached_elapsed_seconds": observed_line["elapsed_seconds"],
            "attached_revision": observed_line["revision"],
            "check_header": observed_check["header"],
            "check_elapsed_seconds": observed_check["elapsed_seconds"],
        }, sort_keys=True))

    def test_scripted_client_follows_the_continuation_through_a_held_correction(self):
        """A client (not the rendered host) chooses each step from the response.

        The driver never prescribes the stage order and never receives a user
        message; it observes the held correction in the same turn and then
        resumes only from the returned continuation.
        """
        seen = []
        while True:
            payload = self._mcp("orchestrator_stage", {"run_id": self.run_id})
            self.assertTrue(payload["ok"], payload)
            seen.append(payload)
            if (payload["stage"] == "accept"
                    and payload["report"]["verdict"] == "changes_required"):
                break
            self.assertEqual(payload["next_action"], "orchestrator_stage")
            self.assertEqual(payload["next"]["action"], "orchestrator_stage")
        self.assertEqual([item["stage"] for item in seen],
                         ["plan", "implement", "verify", "review", "accept"])
        self.assertEqual(payload["next"]["phase"], "implement")
        self.assertEqual(payload["next_action"], "orchestrator_stage")

        release = self.root / "release-scripted-correction"
        results = []
        with patch.dict(os.environ,
                        {"FAKE_CORRECTION_RELEASE": str(release)}):
            thread = threading.Thread(target=lambda: results.append(
                self._mcp("orchestrator_stage", {"run_id": self.run_id})))
            thread.start()
            try:
                _wait_for(lambda: orc.status_run(self.run_id)["stage_progress"]
                          .get("activity", "").endswith("worker reasoning"),
                          timeout=30)
                attached = self._mcp("orchestrator_status",
                                     {"run_id": self.run_id})
                line = attached["status_line"]
                self.assertEqual(attached["next_action"], "orchestrator_status")
                self.assertEqual(line["actor"], "Implementer")
                self.assertEqual(line["lifecycle"], "running")
                self.assertIn(CORRECTION, line["task"])
                self.assertGreater(line["elapsed_seconds"], 0)
                # Same turn: the chat takes another read-only observation (or
                # the owned tool result) before the user would ever need to
                # speak.  No stage is dispatched during observation.
                first_attempt = attached["stage_progress"]["attempt_id"]
                observed_again = self._mcp("orchestrator_status",
                                           {"run_id": self.run_id})
                self.assertEqual(observed_again["stage_progress"]["attempt_id"],
                                 first_attempt)
                self.assertEqual(observed_again["next_action"],
                                 "orchestrator_status")
                self.assertEqual(len(self._starts("implement")), 2)
            finally:
                release.touch()
                thread.join(timeout=30)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(results), 1)
        corrected = results[0]
        self.assertTrue(corrected["ok"], corrected)
        self.assertEqual(corrected["stage"], "implement")
        self.assertEqual(corrected["next_action"], "orchestrator_stage")
        seen.append(corrected)

        # Only the returned continuation drives the remaining steps.
        while corrected["next_action"] != "none":
            self.assertEqual(corrected["next_action"], "orchestrator_stage")
            corrected = self._mcp("orchestrator_stage",
                                  {"run_id": self.run_id})
            self.assertTrue(corrected["ok"], corrected)
            seen.append(corrected)
        self.assertEqual([item["stage"] for item in seen],
                         ["plan", "implement", "verify", "review", "accept",
                          "implement", "verify", "review", "accept"])

        state = self._state()
        self.assertEqual(state["status"], "complete")
        self.assertEqual(state["corrections"], 1)
        self.assertEqual(state["final_verdict"]["verdict"], "approved")
        implement_starts = self._starts("implement")
        review_starts = self._starts("review")
        self.assertEqual(len(implement_starts), 2)
        self.assertEqual(len(self._jobs("implementer")), 2)
        self.assertEqual(len(review_starts), 2)
        self.assertEqual(len(self._jobs("reviewer")), 2)
        self.assertNotEqual(self._jobs("reviewer")[0]["id"],
                            self._jobs("reviewer")[1]["id"])
        print("V124_SCRIPTED_EVIDENCE " + json.dumps({
            "run_id": self.run_id,
            "stage_sequence": [item["stage"] for item in seen],
            "continuation_actions": [item["next_action"] for item in seen],
            "implementer_jobs": [job["id"] for job in self._jobs("implementer")],
            "reviewer_jobs": [job["id"] for job in self._jobs("reviewer")],
            "corrections": state["corrections"],
            "final_verdict": state["final_verdict"]["verdict"],
            "attached_header": line["header"],
            "attached_model": line["model"],
            "attached_effort": line["effort"],
            "attached_batch": line["batch"],
            "attached_task": line["task"],
            "attached_elapsed_seconds": line["elapsed_seconds"],
            "attached_revision": line["revision"],
            "user_continuation_messages": 0,
        }, sort_keys=True))

    def test_version_cli_and_skill_report_the_public_release(self):
        proc = subprocess.run([sys.executable, str(SRC), "version"],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["product_version"],
                         orc.PRODUCT_VERSION)
        skill = (SRC.parent.parent / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn(f"Public product version **{orc.PRODUCT_VERSION}**", skill)
        contracts = (SRC.parent.parent / "references/contracts.md").read_text(
            encoding="utf-8")
        self.assertIn("status_line", contracts)
        self.assertIn("outcome", contracts)


if __name__ == "__main__":
    unittest.main()
