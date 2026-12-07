"""v1.4 batch 01: report repair and exactly one same-session re-ask."""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

import test_orchestrator as baseline

orc = baseline.orc

VALID = {"contract_version": 2, "status": "complete", "summary": "reasked",
         "files": [], "tests": [], "evidence": ["app.py:1"], "unknowns": [], "blocker": ""}


FAKE_CLI = r'''#!/usr/bin/env python3
import json, os, pathlib, sys
if '--version' in sys.argv:
    print('1.18.35')
    sys.exit(0)
counter = pathlib.Path(os.environ['FAKE_COUNT'])
count = int(counter.read_text()) if counter.exists() else 0
count += 1
counter.write_text(str(count))
mode = os.environ.get('FAKE_MODE')
session = os.environ.get('FAKE_SESSION') or None
def emit(text, include_session=True):
    event = {'type': 'text', 'part': {'text': text}}
    finish = {'type': 'step_finish', 'part': {'reason': 'stop'}}
    if include_session:
        event['sessionID'] = session
        finish['sessionID'] = session
    print(json.dumps(event))
    print(json.dumps(finish))
valid = json.dumps(%(valid)r)
valid_reviewer = json.dumps({
    'contract_version': 2, 'status': 'complete', 'summary': 'reasked',
    'findings': [], 'files': ['app.py'], 'tests': [],
    'evidence': ['app.py:1'], 'unknowns': [], 'blocker': ''})
if mode == 'repair':
    emit('{"contract_version":2,"status":"complete","summary":"say "hi"",'
         '"files":[],"tests":[],"evidence":["app.py:1"],"unknowns":[],"blocker":""}')
elif mode == 'reask':
    if count == 1:
        emit('{"contract_version":2,"status":"complete","summary":"ok",,'
             '"files":[],"tests":[],"evidence":["app.py:1"],"unknowns":[],"blocker":""}')
    else:
        emit(valid)
elif mode == 'reask_edit':
    if count == 1:
        pathlib.Path('app.py').write_text('value = 2\n', encoding='utf-8')
        emit('{"contract_version":2,"status":"complete","summary":"ok",,'
             '"files":[],"tests":[],"evidence":["app.py:1"],"unknowns":[],"blocker":""}')
    else:
        emit(valid)
elif mode == 'reask_reviewer':
    if count == 1:
        emit('{"contract_version":2,"status":"complete","summary":"ok",,'
             '"findings":[]}')
    else:
        pathlib.Path(os.environ['FAKE_WRITE_PATH']).write_text(
            'value = 3\n', encoding='utf-8')
        emit(valid_reviewer)
elif mode == 'reask_fail':
    emit('{"contract_version":2,"status":"complete","summary":"ok",,'
         '"files":[],"tests":[],"evidence":["app.py:1"],"unknowns":[],"blocker":""}')
elif mode == 'no_session':
    emit('{"contract_version":2,"status":"complete","summary":"ok",,'
         '"files":[],"tests":[],"evidence":["app.py:1"],"unknowns":[],"blocker":""}',
         include_session=False)
else:
    emit(valid)
''' % {"valid": VALID}


class ReportRecoveryTests(unittest.TestCase):
    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

    def setUp(self):
        baseline.ControlTests.setUp(self)
        self.count = self.root / "count"
        bin_dir = self.root / "bin"
        bin_dir.mkdir(exist_ok=True)
        fake = bin_dir / "opencode"
        fake.write_text(FAKE_CLI)
        fake.chmod(0o755)
        self.env = {"PATH": f"{bin_dir}:{orc.os.environ['PATH']}",
                    "FAKE_COUNT": str(self.count),
                    "FAKE_SESSION": "ses-reask"}

    def dispatch(self, mode, **kwargs):
        with patch.dict(os.environ, {**self.env, "FAKE_MODE": mode}):
            return orc.call_model(
                self.rundir, self.state, self.cfg, kwargs.pop("role", "implementer"),
                kwargs.pop("kind", "implementer"), "Finish task", self.project,
                **kwargs)

    def journal_events(self):
        path = self.rundir / orc.JOURNAL_FILE
        if not path.exists():
            return []
        return [json.loads(line) for line in
                path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_unescaped_quote_report_is_repaired_without_another_model_call(self):
        report, job = self.dispatch("repair")
        self.assertEqual(report["summary"], "say \"hi\"")
        self.assertEqual(self.count.read_text(), "1")
        events = {item["event"] for item in self.journal_events()}
        self.assertIn("report_repaired", events)
        self.assertEqual(job["status"], "complete")

    def test_unrepairable_report_gets_exactly_one_reask(self):
        report, job = self.dispatch("reask")
        self.assertEqual(report["summary"], "reasked")
        self.assertEqual(self.count.read_text(), "2")
        events = {item["event"] for item in self.journal_events()}
        self.assertIn("report_reask_started", events)
        self.assertNotIn("report_reask_failed", events)
        attempt = self.state["retry_ledger"]["boundaries"][
            orc.retry_boundary_key(self.state)]["attempts"][-1]
        self.assertEqual(attempt["outcome"], "complete")

if __name__ == "__main__":
    unittest.main()
