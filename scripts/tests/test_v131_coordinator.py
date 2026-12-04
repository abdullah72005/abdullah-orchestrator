"""v1.3.1: one controlling turn follows a pending, quiet worker to completion."""
from __future__ import annotations

import json
import io
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

import test_orchestrator as baseline
orc = baseline.orc


def _wait_for(predicate, timeout=60.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = predicate()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError("condition was not met in time")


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
        stream.write(kind + '\n')
    if kind == 'plan':
        report = {'contract_version': 2, 'status': 'complete', 'summary': 'plan',
                  'invariants': ['Keep behavior'], 'blocker': '',
                  'batches': [{'title': 'batch', 'goal': 'change app',
                               'acceptance': ['done'],
                               'checks': [[sys.executable, '-c', 'pass']],
                               'risk': 'ordinary'}]}
    else:
        report = {'contract_version': 2, 'verdict': 'approved',
                  'reason': 'inspected app.py', 'inspected': ['app.py'],
                  'correction': '', 'dismissed_findings': []}
    output.write_text(json.dumps(report))
else:
    role = args[args.index('--agent') + 1].replace('abdullah-', '')
    with history.open('a') as stream:
        stream.write(role + '\n')
    if role == 'implementer':
        path = pathlib.Path('app.py')
        path.write_text(path.read_text() + '# implemented\n')
        release = os.environ.get('FAKE_IMPLEMENTER_RELEASE')
        if release:
            print(json.dumps({'type': 'reasoning', 'sessionID': 'ses-long',
                              'timestamp': int(time.time() * 1000),
                              'part': {'type': 'reasoning'}}), flush=True)
            pathlib.Path(os.environ['FAKE_IMPLEMENTER_READY']).touch()
            until = time.monotonic() + 60
            while not pathlib.Path(release).exists():
                if time.monotonic() >= until:
                    sys.exit(7)
                time.sleep(0.02)
    report = {'contract_version': 2, 'status': 'complete', 'summary': role,
              'findings': [], 'evidence': ['app.py:1'], 'files': ['app.py'],
              'tests': ['focused'], 'unknowns': [], 'blocker': ''}
    print(json.dumps({'type': 'text', 'sessionID': 'ses-long',
                      'part': {'text': json.dumps(report)}}), flush=True)
    print(json.dumps({'type': 'step_finish', 'sessionID': 'ses-long',
                      'part': {'reason': 'stop'}}), flush=True)
'''


def install_fake_clis(root):
    fakebin = root / "bin"
    fakebin.mkdir(exist_ok=True)
    fake = fakebin / "fake_cli.py"
    fake.write_text(FAKE_CLI)
    fake.chmod(0o755)
    for name in ("codex", "opencode"):
        link = fakebin / name
        if link.exists() or link.is_symlink():
            link.unlink()
        link.symlink_to(fake)
    return fakebin


def tool_call(name, arguments, request_id=1):
    response = orc.mcp_handle({
        "jsonrpc": "2.0", "id": request_id, "method": "tools/call",
        "params": {"name": name, "arguments": arguments}})
    result = response["result"]
    payload = json.loads(result["content"][0]["text"])
    return payload, bool(result.get("isError"))


class FeedStream:
    """Blocking stdio line feed the test can close to model a host EOF."""

    def __init__(self):
        self.queue = queue.Queue()

    def send(self, message):
        self.queue.put(json.dumps(message, ensure_ascii=False) + "\n")

    def close(self):
        self.queue.put(None)

    def __iter__(self):
        return self

    def __next__(self):
        item = self.queue.get(timeout=30)
        if item is None:
            raise StopIteration
        return item

    def reconfigure(self, **kwargs):
        pass


class CoordinatorContinuityTests(unittest.TestCase):
    def setUp(self):
        baseline.ControlTests.setUp(self)
        self.runs = self.root / "coordinator-runs"
        self.history = self.root / "history"
        self.fakebin = install_fake_clis(self.root)
        self.env_patch = patch.dict(os.environ, {
            "PATH": str(self.fakebin) + ":" + os.environ["PATH"],
            "FAKE_HISTORY": str(self.history), "OPENAI_API_KEY": ""})
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        state_patch = patch.object(orc, "DEFAULT_STATE", self.runs)
        state_patch.start()
        self.addCleanup(state_patch.stop)
        self.addCleanup(orc._join_attempt_finalizers, 10)

    def start(self):
        started, error = tool_call("orchestrator_start", {
            "project": str(self.project), "goal": "Add accessible feature",
            "host": "codex", "skip_doctor": True,
            "require_explorer": False, "plan_approval": False,
            "automatic": False})
        self.assertFalse(error, started)
        self.run_id = started["run_id"]
        return started

    def test_pending_waits_reach_the_one_worker_result_and_final(self):
        self.start()
        planned, error = tool_call("orchestrator_stage",
                                   {"run_id": self.run_id})
        self.assertFalse(error, planned)
        self.assertEqual(planned["stage"], "plan")

        release = self.root / "release-implementer"
        ready = self.root / "ready-implementer"
        results = []
        os.environ["FAKE_IMPLEMENTER_RELEASE"] = str(release)
        os.environ["FAKE_IMPLEMENTER_READY"] = str(ready)
        thread = threading.Thread(
            target=lambda: results.append(
                tool_call("orchestrator_stage", {"run_id": self.run_id})))
        thread.start()
        try:
            _wait_for(ready.exists)
            _wait_for(lambda: orc.status_run(self.run_id)["stage_progress"]
                      .get("activity", "").endswith("worker reasoning"))
            attempt = orc.status_run(self.run_id)["stage_progress"]["attempt_id"]
            for request_id in (20, 21):
                waited, wait_error = tool_call(
                    "orchestrator_wait",
                    {"run_id": self.run_id, "attempt_id": attempt,
                     "timeout_seconds": 0.2}, request_id=request_id)
                self.assertFalse(wait_error, waited)
                self.assertTrue(waited["pending"])
                self.assertTrue(waited["attached"])
                self.assertEqual(waited["next_action"], "orchestrator_wait")
                self.assertFalse(waited["final_allowed"])
                self.assertEqual(waited["attempt_id"], attempt)
                progress = waited["stage_progress"]
                self.assertGreaterEqual(
                    progress["supervisor_activity_age_seconds"], 0)
                self.assertIsNotNone(progress["worker_stream_age_seconds"])
                self.assertTrue(progress["active"])
            # A second stage call cannot join the owned foreground invocation;
            # it returns a typed pending observation, never a duplicate launch.
            pending, pending_error = tool_call(
                "orchestrator_stage", {"run_id": self.run_id}, request_id=22)
            self.assertFalse(pending_error, pending)
            self.assertTrue(pending["pending"])
            self.assertEqual(pending["next_action"], "orchestrator_status")
            self.assertFalse(pending["final_allowed"])
            self.assertEqual(pending["stage_progress"]["attempt_id"], attempt)
            self.assertTrue(thread.is_alive())
            self.assertEqual(
                self.history.read_text().splitlines().count("implementer"), 1)
        finally:
            release.touch()
            thread.join(timeout=60)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(results), 1)
        implemented, error = results[0]
        self.assertFalse(error, implemented)
        self.assertEqual(implemented["outcome"], "complete")
        self.assertEqual(implemented["next_action"], "orchestrator_stage")
        self.assertFalse(implemented["final_allowed"])
        self.assertEqual(
            self.history.read_text().splitlines().count("implementer"), 1)

        # Follow the saved action through verification, review and acceptance
        # without another user message.
        stages = []
        for _ in range(8):
            status, status_error = tool_call(
                "orchestrator_status", {"run_id": self.run_id}, request_id=30)
            self.assertFalse(status_error, status)
            if status["next_action"] == "none":
                break
            action = status["next_action"]
            if action == "orchestrator_stage":
                result, error = tool_call(
                    "orchestrator_stage", {"run_id": self.run_id},
                    request_id=31)
                self.assertFalse(error, result)
                stages.append(result["stage"])
                continue
            if action == "orchestrator_status":
                time.sleep(0.05)
                continue
            self.fail(f"unexpected continuation without a user message: {action}")
        final, final_error = tool_call(
            "orchestrator_status", {"run_id": self.run_id}, request_id=40)
        self.assertFalse(final_error, final)
        self.assertEqual(final["next_action"], "none")
        self.assertTrue(final["final_allowed"])
        self.assertEqual(final["status"], "complete")
        self.assertEqual(stages, ["verify", "review", "accept"])
        self.assertEqual(
            self.history.read_text().splitlines().count("implementer"), 1)


    def test_host_forced_end_reattaches_by_run_id_without_relaunch(self):
        self.start()
        planned, error = tool_call("orchestrator_stage",
                                   {"run_id": self.run_id})
        self.assertFalse(error, planned)
        release = self.root / "release-eof"
        ready = self.root / "ready-eof"
        os.environ["FAKE_IMPLEMENTER_RELEASE"] = str(release)
        os.environ["FAKE_IMPLEMENTER_READY"] = str(ready)
        instream = FeedStream()
        outstream = io.BytesIO()
        server = threading.Thread(
            target=orc.mcp_serve, args=(instream, outstream), daemon=True)
        server.start()
        self.addCleanup(lambda: release.exists() or release.touch())
        try:
            instream.send({
                "jsonrpc": "2.0", "id": 50, "method": "tools/call",
                "params": {"name": "orchestrator_stage",
                           "arguments": {"run_id": self.run_id}}})
            _wait_for(ready.exists)
            _wait_for(lambda: orc.status_run(self.run_id)["stage_progress"]
                      .get("active"), timeout=30)
            attempt = orc.status_run(self.run_id)["stage_progress"]["attempt_id"]
            # A genuine host EOF: the transport ends while the foreground stage
            # still owns its live attempt.
            instream.close()
            server.join(timeout=20)
            self.assertFalse(server.is_alive(),
                             "host EOF did not release the MCP reader")
        finally:
            release.touch()
        orc._join_attempt_finalizers(10)
        after = orc.status_run(self.run_id)
        self.assertIn(after["status"], {"paused", "uncertain", "running"})
        self.assertEqual(after["stage_progress"]["attempt_id"], attempt)
        self.assertEqual(after["last_stop"]["source"], "mcp_eof")
        self.assertEqual(
            self.history.read_text().splitlines().count("implementer"), 1)
        # A fresh session reattaches by run ID and observes the same recorded
        # attempt; it does not launch a replacement worker.
        runs, runs_error = tool_call("orchestrator_runs", {"limit": 20},
                                     request_id=60)
        self.assertFalse(runs_error, runs)
        self.assertIn(self.run_id,
                      [item.get("run_id") or item.get("id")
                       for item in runs.get("runs", [])])
        attached, attached_error = tool_call(
            "orchestrator_status", {"run_id": self.run_id}, request_id=61)
        self.assertFalse(attached_error, attached)
        self.assertEqual(attached["stage_progress"]["attempt_id"], attempt)
        self.assertEqual(
            self.history.read_text().splitlines().count("implementer"), 1)


if __name__ == "__main__":
    unittest.main()
