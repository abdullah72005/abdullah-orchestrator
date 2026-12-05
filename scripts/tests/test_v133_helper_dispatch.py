"""Confined helper dispatch uses the real worker process boundary."""
import copy
import json
from pathlib import Path
import unittest

import test_orchestrator as baseline
import test_v132_coordinator as coordinator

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


class HelperStageTests(unittest.TestCase):
    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

    def test_two_helpers_overlap_and_lead_receives_their_evidence(self):
        import sys
        baseline.fast_route_resolution(self)
        plan = {'contract_version': 2, 'status': 'complete', 'summary': 'plan',
                'invariants': [], 'blocker': '', 'required_exploration': {},
                'batches': [{'title': 'substantial', 'goal': 'change two areas',
                             'acceptance': ['first area works', 'second area works'],
                             'checks': [[sys.executable, '-c', 'pass']],
                             'risk': 'ordinary'}]}
        self.state.update(phase='implement', plan=plan,
                          plan_version=orc.content_hash(plan), plan_revision=1,
                          amendment_epoch=0, authority_epoch=0,
                          plan_authority={'approved': True},
                          model_routes={'implementer': orc.model_route(
                              self.cfg, 'codex', 'implementer', project=self.project)})
        orc.save(self.rundir, self.state)
        worker = self.root / 'fixture-bin' / 'opencode'
        log = self.root / 'launches'
        barrier = self.root / 'barrier'
        barrier.mkdir()
        worker.write_text("""#!/usr/bin/env python3
import json, os, pathlib, sys, time
if '--version' in sys.argv:
    print('1.18.35'); sys.exit(0)
agent = sys.argv[sys.argv.index('--agent') + 1]
with pathlib.Path(%r).open('a') as out:
    out.write(json.dumps({'agent':agent, 'prompt':sys.argv[-1]}) + '\\n')
if agent == 'abdullah-explorer':
    directory = pathlib.Path(%r)
    (directory / str(os.getpid())).write_text('started')
    limit = time.monotonic() + 15
    while len(list(directory.iterdir())) < 2 and time.monotonic() < limit:
        time.sleep(.02)
    if len(list(directory.iterdir())) < 2:
        sys.exit(2)
    summary = 'slice evidence ' + str(os.getpid())
else:
    summary = 'lead complete'
report = {'contract_version':2, 'status':'complete', 'summary':summary,
          'files':[], 'tests':[], 'evidence':[summary], 'unknowns':[], 'blocker':''}
print(json.dumps({'type':'text','sessionID':'ses_fixture',
                  'part':{'type':'text','text':json.dumps(report)}}))
print(json.dumps({'type':'step_finish','sessionID':'ses_fixture',
                  'part':{'type':'step-finish','reason':'stop'}}))
""" % (str(log), str(barrier)))
        worker.chmod(0o755)
        result = orc.stage_run('test-run00')
        launches = [json.loads(line) for line in log.read_text().splitlines()]
        helpers = [item for item in launches if item['agent'] == 'abdullah-explorer']
        lead = [item for item in launches if item['agent'] == 'abdullah-implementer']
        self.assertEqual(len(helpers), 2, result)
        self.assertEqual(len(lead), 1, result)
        self.assertEqual(len(list(barrier.iterdir())), 2)
        self.assertGreaterEqual(lead[0]['prompt'].count('slice evidence'), 2)
        saved = orc.read_json(self.rundir / 'state.json')
        self.assertEqual(saved['phase'], 'verify')
        self.assertEqual([item['status'] for item in
                          saved['parallel_helpers']['lanes'].values()],
                         ['complete', 'complete'])
        self.assertTrue(all((Path(item['lane_dir']) / 'intent.json').is_file()
                            for item in saved['parallel_helpers']['lanes'].values()))
        from unittest.mock import patch
        saved['phase'] = 'implement'
        with patch.object(orc, 'call_model', side_effect=AssertionError('duplicate launch')):
            reused = orc._helper_evidence(self.rundir, saved, self.cfg, self.project,
                                          plan['batches'][0],
                                          orc.source_snapshot(self.project), None)
        self.assertEqual(len(reused), 2)
        saved['phase'] = 'verify'
        orc.save(self.rundir, saved)
        verification = orc.stage_run('test-run00')
        self.assertTrue(verification['ok'], verification)
        self.assertEqual(orc.read_json(self.rundir / 'state.json')['phase'], 'review')


class ReviewerHelperStageTests(coordinator.CoordinatorV132Tests):
    def test_reviewer_helpers_overlap_and_lead_synthesizes(self):
        from unittest.mock import patch
        plan = coordinator.make_plan()
        plan['batches'][0]['acceptance'] = ['first area works', 'second area works']
        with patch.object(coordinator, 'make_plan', return_value=plan):
            self.prepare(phase='review')
        worker = self.root / 'fixture-bin' / 'opencode'
        log = self.root / 'review-launches'
        barrier = self.root / 'review-barrier'
        barrier.mkdir()
        worker.write_text("""#!/usr/bin/env python3
import json, os, pathlib, sys, time
if '--version' in sys.argv:
    print('1.18.35'); sys.exit(0)
prompt = sys.argv[-1]
helper = 'Analyze this slice read-only' in prompt
with pathlib.Path(%r).open('a') as out:
    out.write(json.dumps({'helper':helper, 'prompt':prompt}) + '\\n')
if helper:
    directory = pathlib.Path(%r)
    (directory / str(os.getpid())).write_text('started')
    limit = time.monotonic() + 15
    while len(list(directory.iterdir())) < 2 and time.monotonic() < limit:
        time.sleep(.02)
    if len(list(directory.iterdir())) < 2: sys.exit(2)
summary = ('review slice evidence ' + str(os.getpid())) if helper else 'whole review'
report = {'contract_version':2, 'status':'complete', 'summary':summary, 'findings':[],
          'files':[], 'tests':[], 'evidence':[summary], 'unknowns':[], 'blocker':''}
print(json.dumps({'type':'text','sessionID':'ses_review',
                  'part':{'type':'text','text':json.dumps(report)}}))
print(json.dumps({'type':'step_finish','sessionID':'ses_review',
                  'part':{'type':'step-finish','reason':'stop'}}))
""" % (str(log), str(barrier)))
        worker.chmod(0o755)
        result = orc.stage_run('test-run00')
        launches = [json.loads(line) for line in log.read_text().splitlines()]
        helpers = [item for item in launches if item['helper']]
        leads = [item for item in launches if not item['helper']]
        self.assertEqual(len(helpers), 2, result)
        self.assertEqual(len(leads), 1, result)
        self.assertGreaterEqual(leads[0]['prompt'].count('review slice evidence'), 2)
        self.assertEqual(orc.read_json(self.rundir / 'state.json')['phase'], 'accept')
