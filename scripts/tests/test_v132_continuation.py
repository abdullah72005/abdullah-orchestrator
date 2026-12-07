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

if __name__ == "__main__":
    unittest.main()
