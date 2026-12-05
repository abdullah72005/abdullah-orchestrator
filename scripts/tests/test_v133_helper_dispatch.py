"""Confined helper dispatch uses the real worker process boundary."""
import copy
import json
from pathlib import Path
import unittest

import test_orchestrator as baseline

orc = baseline.orc


class HelperDispatchTests(baseline.ControlTests):
    def test_implementer_helper_is_confined_and_writer_remains_writable(self):
        baseline.fast_route_resolution(self)
        worker = self.root / "fixture-bin" / "opencode"
        observation = self.root / "observation.json"
        worker.write_text("""#!/usr/bin/env python3
import json, os, pathlib, sys
if '--version' in sys.argv:
    print('1.18.35'); sys.exit(0)
config = json.loads(os.environ['OPENCODE_CONFIG_CONTENT'])
agent = sys.argv[sys.argv.index('--agent') + 1]
pathlib.Path(%r).write_text(json.dumps({'cwd': os.getcwd(), 'agent': agent,
    'profile': config['agent'][agent], 'argv': sys.argv}))
report = {'contract_version': 2, 'status': 'complete', 'summary': 'helper evidence',
          'files': [], 'tests': [], 'evidence': ['observed'], 'unknowns': [], 'blocker': ''}
print(json.dumps({'type':'text','sessionID':'ses_helper',
                  'part':{'type':'text','text':json.dumps(report)}}))
print(json.dumps({'type':'step_finish','sessionID':'ses_helper',
                  'part':{'type':'step-finish','reason':'stop'}}))
""" % str(observation))
        worker.chmod(0o755)
        slot = self.rundir / "helpers" / "slice-a"
        slot.mkdir(parents=True)
        helper = copy.deepcopy(self.state)
        helper.update(id="test-run00--slice-a", parent_run_id="test-run00",
                      phase="implement", active_job=None)
        route = orc.model_route(self.cfg, "codex", "implementer", project=self.project)
        report, job = orc.call_model(slot, helper, self.cfg, "implementer", "implementer",
                                     "Inspect source", self.project, route=route,
                                     control_dir=self.rundir, assignment="slice-a",
                                     access_mode="read_only")
        seen = json.loads(observation.read_text())
        self.assertEqual(job['route'], route)
        self.assertEqual(job['access_mode'], 'read_only')
        self.assertNotEqual(Path(seen['cwd']), self.project)
        self.assertTrue(job['read_projection']['source_sha256'])
        permissions = seen['profile']['permission']
        for key in ('edit', 'bash', 'task', 'external_directory'):
            self.assertEqual(permissions[key], 'deny')
        self.assertEqual(report['summary'], 'helper evidence')
        self.assertFalse(helper.get('batch_delta_chain'))
        self.assertFalse(self.state.get('completed_jobs'))
        writer_report, writer_job = orc.call_model(
            self.rundir, self.state, self.cfg, 'implementer', 'implementer',
            'Implement', self.project, route=route)
        writer = json.loads(observation.read_text())
        self.assertEqual(writer['agent'], 'abdullah-implementer')
        self.assertEqual(Path(writer['cwd']), self.project)
        self.assertEqual(writer['profile']['permission']['*'], 'allow')
        self.assertIsNone(writer_job['access_mode'])
        self.assertEqual(writer_report['summary'], 'helper evidence')
        with self.assertRaisesRegex(ValueError, 'isolated'):
            orc.call_model(self.rundir, self.state, self.cfg, 'implementer',
                           'implementer', 'Inspect', self.project,
                           access_mode='read_only')
        refused = {**route, 'provider': 'codex'}
        with self.assertRaisesRegex(RuntimeError, 'confinement'):
            orc.call_model(slot, helper, self.cfg, 'implementer', 'implementer',
                           'Inspect', self.project, route=refused,
                           control_dir=self.rundir, assignment='slice-a',
                           access_mode='read_only')
