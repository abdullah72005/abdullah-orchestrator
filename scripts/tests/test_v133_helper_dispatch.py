"""Confined helper dispatch uses the real worker process boundary."""
import copy
import json
from pathlib import Path
import unittest

import test_orchestrator as baseline
import test_v132_coordinator as coordinator
import test_v31_worker_routes as worker_routes

orc = baseline.orc


def helper_slices(count, focuses=None):
    return [{'id': f'analysis-{i}', 'paths': [f'component_{i}/'],
             'focus': focuses[i - 1] if focuses is not None else f'Inspect component {i}',
             'deliverable': f'Evidence for component {i}',
             'acceptance_refs': [i - 1 if focuses is not None else 0], 'depends_on': []}
            for i in range(1, count + 1)]


def install_solo_worker(test):
    worker = test.root / 'fixture-bin' / 'opencode'
    log = test.root / 'solo-launches'
    worker.write_text("""#!/usr/bin/env python3
import json, pathlib, sys
if '--version' in sys.argv:
    print('1.18.35'); sys.exit(0)
agent = sys.argv[sys.argv.index('--agent') + 1]
with pathlib.Path(%r).open('a') as out: out.write(agent + '\\n')
report = {'contract_version':2, 'status':'complete', 'summary':'solo complete',
          'files':[], 'tests':[], 'evidence':['inspected'], 'unknowns':[],
          'findings':[], 'blocker':''}
print(json.dumps({'type':'text','sessionID':'ses_solo',
                  'part':{'type':'text','text':json.dumps(report)}}))
print(json.dumps({'type':'step_finish','sessionID':'ses_solo',
                  'part':{'type':'step-finish','reason':'stop'}}))
""" % str(log))
    worker.chmod(0o755)
    return log


class PaidHelperTests(unittest.TestCase):
    setUp = worker_routes.WorkerRouteTests.setUp
    tearDown = worker_routes.WorkerRouteTests.tearDown
    write_config = worker_routes.WorkerRouteTests.write_config
    api_workers = worker_routes.WorkerRouteTests.api_workers
    grant = worker_routes.WorkerRouteTests.grant
    def test_paid_helpers_use_separately_reserved_slots(self):
        self._paid_helpers(2)

    def _paid_helpers(self, count):
        self.write_config(self.api_workers())
        route = orc.model_route(self.cfg, 'codex', 'implementer', project=self.project)
        plan = coordinator.make_plan()
        batch = plan['batches'][0]
        batch['acceptance'] = ['first', 'second']
        batch['helper_slices'] = helper_slices(count)
        self.state.update(phase='implement', plan=plan,
                          plan_version=orc.content_hash(plan), plan_revision=1,
                          model_routes={'implementer': route})
        self.grant('implementer', route, count=count)
        reports = orc._helper_evidence(self.rundir, self.state, self.cfg, self.project,
                                       batch, orc.source_snapshot(self.project), None)
        self.assertEqual(len(reports), count)
        ledger = orc.load_grant_ledger(self.rundir)
        reservations = ledger['grants']['grant-implementer']['reservations']
        self.assertEqual(len(reservations), count)
        self.assertEqual({item['reservation_scope'] for item in reservations}, {'helper'})
        self.assertEqual({item['state'] for item in reservations}, {'launched'})


class HelperDispatchTests(unittest.TestCase):
    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

class HelperStageTests(unittest.TestCase):
    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

    def test_controller_loss_reconciles_helpers_before_lead(self):
        import os
        import subprocess
        import sys
        import time
        baseline.fast_route_resolution(self)
        plan = coordinator.make_plan()
        plan['batches'][0]['acceptance'] = ['first area', 'second area']
        plan['batches'][0]['helper_slices'] = helper_slices(2, plan['batches'][0]['acceptance'])
        self.state.update(phase='implement', plan=plan,
                          plan_version=orc.content_hash(plan), plan_revision=1,
                          amendment_epoch=0, authority_epoch=0,
                          plan_authority={'approved': True})
        orc.save(self.rundir, self.state)
        worker = self.root / 'fixture-bin' / 'opencode'
        markers = self.root / 'loss-markers'
        markers.mkdir()
        worker.write_text("""#!/usr/bin/env python3
import json, os, pathlib, sys, time
if '--version' in sys.argv:
    print('1.18.35'); sys.exit(0)
agent = sys.argv[sys.argv.index('--agent') + 1]
prompt = sys.argv[-1]
(pathlib.Path(%r) / (agent + str(os.getpid()))).write_text(prompt)
if agent == 'abdullah-explorer' and '"slice": "second area"' in prompt: time.sleep(60)
summary = 'first helper evidence' if agent == 'abdullah-explorer' else 'lead covered slices'
report = {'contract_version':2, 'status':'complete', 'summary':summary,
          'files':[], 'tests':[], 'evidence':['covered'], 'unknowns':[], 'blocker':''}
print(json.dumps({'type':'text','sessionID':'ses_loss',
                  'part':{'type':'text','text':json.dumps(report)}}))
print(json.dumps({'type':'step_finish','sessionID':'ses_loss',
                  'part':{'type':'step-finish','reason':'stop'}}))
""" % str(markers))
        worker.chmod(0o755)
        command = ("import os, pathlib, unittest, test_orchestrator as b; "
                   "b.orc.DEFAULT_STATE=pathlib.Path(os.environ['FIXTURE_RUNS']); "
                   "b.orc.CONFIG_PATH=pathlib.Path(os.environ['FIXTURE_CONFIG']); "
                   "os.environ['ABDULLAH_STATE_DIR']=os.environ['FIXTURE_RUNS']; "
                   "os.environ['ABDULLAH_CONFIG']=os.environ['FIXTURE_CONFIG']; "
                   "t=unittest.TestCase(); b.fast_route_resolution(t); "
                   "b.orc.stage_run('test-run00')")
        env = dict(os.environ)
        env['PYTHONPATH'] = str(Path(__file__).parent)
        env['FIXTURE_RUNS'] = str(self.root / 'runs')
        env['FIXTURE_CONFIG'] = str(self.root / 'config.json')
        controller = subprocess.Popen([sys.executable, '-c', command], env=env,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: controller.kill() if controller.poll() is None else None)
        self.addCleanup(controller.stderr.close)
        limit = time.monotonic() + 35
        while len(list(markers.iterdir())) < 2 and time.monotonic() < limit:
            if controller.poll() is not None:
                self.fail(f'controller exited early: {controller.stderr.read()}')
            time.sleep(.1)
        self.assertEqual(len(list(markers.iterdir())), 2)
        while not list((self.rundir / 'helpers').rglob('helper-result.json')) and time.monotonic() < limit:
            time.sleep(.1)
        self.assertEqual(len(list((self.rundir / 'helpers').rglob('helper-result.json'))), 1)
        controller.kill()
        controller.wait(timeout=10)
        limit = time.monotonic() + 25
        problems = [1]
        while problems and time.monotonic() < limit:
            saved = orc.read_json(self.rundir / 'state.json')
            problems = orc._reconcile_parallel_lane_processes(self.rundir, saved)
            if problems: time.sleep(.2)
        self.assertFalse(problems)
        result = orc.stage_run('test-run00')
        self.assertTrue(result['ok'], result)
        self.assertEqual(orc.read_json(self.rundir / 'state.json')['phase'], 'verify')
        self.assertEqual(len([p for p in markers.iterdir()
                              if p.name.startswith('abdullah-explorer')]), 2)
        helpers = [p for p in markers.iterdir()
                   if p.name.startswith('abdullah-explorer')]
        self.assertTrue(all("6,000 characters" in p.read_text()
                            for p in helpers))
        lead = [p for p in markers.iterdir() if p.name.startswith('abdullah-implementer')]
        self.assertEqual(len(lead), 1)
        self.assertIn('first helper evidence', lead[0].read_text())

    def _implementer_barrier(self, count):
        import sys
        baseline.fast_route_resolution(self)
        plan = {'contract_version': 2, 'status': 'complete', 'summary': 'plan',
                'invariants': [], 'blocker': '', 'required_exploration': {},
                'batches': [{'title': 'substantial', 'goal': 'change two areas',
                             'acceptance': ['first area works', 'second area works'],
                             'helper_slices': helper_slices(count),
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
    limit = time.monotonic() + 35
    while len(list(directory.iterdir())) < %d and time.monotonic() < limit:
        time.sleep(.02)
    if len(list(directory.iterdir())) < %d:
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
""" % (str(log), str(barrier), count, count))
        worker.chmod(0o755)
        result = orc.stage_run('test-run00')
        launches = [json.loads(line) for line in log.read_text().splitlines()]
        helpers = [item for item in launches if item['agent'] == 'abdullah-explorer']
        lead = [item for item in launches if item['agent'] == 'abdullah-implementer']
        self.assertEqual(len(helpers), count, result)
        self.assertEqual(len(lead), 1, result)
        self.assertEqual(len(list(barrier.iterdir())), count)
        self.assertGreaterEqual(lead[0]['prompt'].count('slice evidence'), count)
        saved = orc.read_json(self.rundir / 'state.json')
        self.assertEqual(saved['phase'], 'verify')
        self.assertEqual([item['status'] for item in
                          saved['parallel_helpers']['lanes'].values()],
                         ['complete'] * count)
        self.assertTrue(all((Path(item['lane_dir']) / 'intent.json').is_file()
                            for item in saved['parallel_helpers']['lanes'].values()))
        from unittest.mock import patch
        saved['phase'] = 'implement'
        with patch.object(orc, 'call_model', side_effect=AssertionError('duplicate launch')):
            reused = orc._helper_evidence(self.rundir, saved, self.cfg, self.project,
                                          plan['batches'][0],
                                          orc.source_snapshot(self.project), None)
            first_slot = Path(saved['parallel_helpers']['lanes']['analysis-1']['lane_dir'])
            (first_slot / 'helper-result.json').unlink()
            recovered = orc._helper_evidence(self.rundir, saved, self.cfg, self.project,
                                             plan['batches'][0],
                                             orc.source_snapshot(self.project), None)
        self.assertEqual(len(reused), count)
        self.assertEqual(len(recovered), count)
        saved['phase'] = 'verify'
        orc.save(self.rundir, saved)
        verification = orc.stage_run('test-run00')
        self.assertTrue(verification['ok'], verification)
        self.assertEqual(orc.read_json(self.rundir / 'state.json')['phase'], 'review')


class ReviewerHelperStageTests(unittest.TestCase):
    setUp = coordinator.CoordinatorV132Tests.setUp
    tearDown = coordinator.CoordinatorV132Tests.tearDown
    prepare = coordinator.CoordinatorV132Tests.prepare
    reviewer_report = staticmethod(coordinator.CoordinatorV132Tests.reviewer_report)
    review_stubs = coordinator.CoordinatorV132Tests.review_stubs

    def _reviewer_barrier(self, count):
        from unittest.mock import patch
        plan = coordinator.make_plan()
        plan['batches'][0]['acceptance'] = ['first area works', 'second area works']
        plan['batches'][0]['helper_slices'] = helper_slices(count)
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
    limit = time.monotonic() + 35
    while len(list(directory.iterdir())) < %d and time.monotonic() < limit:
        time.sleep(.02)
    if len(list(directory.iterdir())) < %d: sys.exit(2)
summary = ('review slice evidence ' + str(os.getpid())) if helper else 'whole review'
report = {'contract_version':2, 'status':'complete', 'summary':summary, 'findings':[],
          'files':[], 'tests':[], 'evidence':[summary], 'unknowns':[], 'blocker':''}
print(json.dumps({'type':'text','sessionID':'ses_review',
                  'part':{'type':'text','text':json.dumps(report)}}))
print(json.dumps({'type':'step_finish','sessionID':'ses_review',
                  'part':{'type':'step-finish','reason':'stop'}}))
""" % (str(log), str(barrier), count, count))
        worker.chmod(0o755)
        result = orc.stage_run('test-run00')
        launches = [json.loads(line) for line in log.read_text().splitlines()]
        helpers = [item for item in launches if item['helper']]
        leads = [item for item in launches if not item['helper']]
        self.assertEqual(len(helpers), count, result)
        self.assertEqual(len(leads), 1, result)
        self.assertGreaterEqual(leads[0]['prompt'].count('review slice evidence'), count)
        saved = orc.read_json(self.rundir / 'state.json')
        self.assertEqual(saved['phase'], 'accept')
        for lane in saved['parallel_helpers']['lanes'].values():
            slot = orc.read_json(Path(lane['lane_dir']) / 'state.json')
            job = slot['completed_jobs'][-1]
            self.assertEqual(job['role'], 'reviewer')
            self.assertTrue(orc.packet_binding_matches(job['review_packet_binding'],
                                                       saved['review_projection']))
