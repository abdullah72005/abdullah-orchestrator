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


class HelperPlanTests(unittest.TestCase):
    def test_generated_plan_schema_and_validated_assignments(self):
        batch_schema = orc.schema('plan')['properties']['batches']['items']
        self.assertIn('helper_slices', batch_schema['properties'])
        self.assertIn('helper_slices', batch_schema['required'])
        self.assertIn('helper_slices', orc.report_prompt('plan', {'goal': 'test'}))
        plan = coordinator.make_plan()
        plan['batches'][0]['helper_slices'] = helper_slices(5)
        orc.validate_report('plan', plan)
        self.assertEqual(len(orc._helper_plan_records(plan['batches'][0])), 5)

    def test_invalid_helper_proposals_stay_usable_and_solo(self):
        for mutation in ('duplicate', 'case_duplicate', 'overlap', 'dependent', 'fix_test',
                         'unbound', 'glob', 'nul', 'drive', 'empty', 'six'):
            plan = coordinator.make_plan()
            batch = plan['batches'][0]
            batch['helper_slices'] = helper_slices(6 if mutation == 'six' else 2)
            if mutation == 'duplicate': batch['helper_slices'][1]['id'] = 'analysis-1'
            if mutation == 'case_duplicate': batch['helper_slices'][1]['id'] = 'ANALYSIS-1'
            if mutation == 'overlap': batch['helper_slices'][1]['paths'] = ['component_1/file.py']
            if mutation == 'dependent': batch['helper_slices'][1]['depends_on'] = ['analysis-1']
            if mutation == 'fix_test':
                batch['helper_slices'][0]['paths'] = ['src/app.py']
                batch['helper_slices'][1]['paths'] = ['tests/test_app.py']
            if mutation == 'unbound': batch['helper_slices'][1]['acceptance_refs'] = [99]
            if mutation == 'glob': batch['helper_slices'][1]['paths'] = ['src/*.py']
            if mutation == 'nul': batch['helper_slices'][1]['paths'] = ['src/\x00.py']
            if mutation == 'drive': batch['helper_slices'][1]['paths'] = ['C:/outside.py']
            if mutation == 'empty': batch['helper_slices'][1]['deliverable'] = ' '
            with self.subTest(mutation=mutation):
                with self.assertRaises(ValueError):
                    orc._helper_plan_records(batch)
                orc.validate_report('plan', plan)

    def test_invalid_helper_proposal_does_not_weaken_core_plan_validation(self):
        plan = coordinator.make_plan()
        batch = plan['batches'][0]
        batch['helper_slices'] = helper_slices(2)
        batch['helper_slices'][1]['depends_on'] = ['analysis-1']
        batch['checks'] = []
        with self.assertRaises(ValueError):
            orc.validate_report('plan', plan)

    def test_helper_scope_symlink_alias_counts_as_overlap(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / 'project'
            (root / 'src').mkdir(parents=True)
            (root / 'src' / 'app.py').write_text('value = 1\n')
            (root / 'alias').symlink_to(Path('src'), target_is_directory=True)
            for paths in (['src/app.py', 'alias/app.py'], ['src', 'alias/app.py']):
                batch = coordinator.make_plan()['batches'][0]
                batch['helper_slices'] = helper_slices(2)
                batch['helper_slices'][0]['paths'] = [paths[0]]
                batch['helper_slices'][1]['paths'] = [paths[1]]
                with self.subTest(paths=paths), self.assertRaisesRegex(ValueError, 'overlap'):
                    orc._helper_plan_records(batch, project=root)

    def test_disjoint_alias_scope_keeps_lexical_display_path(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / 'project'
            (root / 'src').mkdir(parents=True)
            (root / 'other').mkdir()
            (root / 'src' / 'app.py').write_text('value = 1\n')
            (root / 'other' / 'app.py').write_text('value = 2\n')
            (root / 'alias').symlink_to(Path('other'), target_is_directory=True)
            batch = coordinator.make_plan()['batches'][0]
            batch['helper_slices'] = helper_slices(2)
            batch['helper_slices'][0]['paths'] = ['src/app.py']
            batch['helper_slices'][1]['paths'] = ['alias/app.py']
            records = orc._helper_plan_records(batch, project=root)
            self.assertEqual(records[0]['paths'], ['src/app.py'])
            self.assertEqual(records[1]['paths'], ['alias/app.py'])

    def test_helper_scope_symlink_escape_is_refused(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / 'project'
            root.mkdir()
            (root / 'escape').symlink_to(Path(folder), target_is_directory=True)
            batch = coordinator.make_plan()['batches'][0]
            batch['helper_slices'] = helper_slices(2)
            batch['helper_slices'][0]['paths'] = ['escape/file.py']
            with self.assertRaisesRegex(ValueError, 'outside the checkout'):
                orc._helper_plan_records(batch, project=root)


class PaidHelperTests(unittest.TestCase):
    setUp = worker_routes.WorkerRouteTests.setUp
    tearDown = worker_routes.WorkerRouteTests.tearDown
    write_config = worker_routes.WorkerRouteTests.write_config
    api_workers = worker_routes.WorkerRouteTests.api_workers
    grant = worker_routes.WorkerRouteTests.grant
    def test_insufficient_helper_grant_starts_no_worker(self):
        import os
        self.write_config(self.api_workers())
        route = orc.model_route(self.cfg, 'codex', 'implementer', project=self.project)
        plan = coordinator.make_plan()
        batch = plan['batches'][0]
        batch['acceptance'] = ['first', 'second']
        batch['helper_slices'] = helper_slices(2, batch['acceptance'])
        self.state.update(phase='implement', plan=plan,
                          plan_version=orc.content_hash(plan), plan_revision=1,
                          model_routes={'implementer': route})
        self.grant('implementer', route, count=1)
        os.environ['FAKE_HISTORY'] = str(self.root / 'paid-history')
        reports = orc._helper_evidence(self.rundir, self.state, self.cfg, self.project,
                                       batch, orc.source_snapshot(self.project), None)
        self.assertEqual(reports, [])
        self.assertFalse((self.root / 'paid-history').exists())
        self.assertEqual({lane['status'] for lane in
                          self.state['parallel_helpers']['lanes'].values()}, {'blocked'})
        ledger = orc.load_grant_ledger(self.rundir)
        grant = ledger['grants']['grant-implementer']
        self.assertEqual(orc._grant_usage(grant), 0)

    def test_paid_helpers_use_separately_reserved_slots(self):
        self._paid_helpers(2)

    def test_five_paid_helpers_use_five_reserved_slots(self):
        self._paid_helpers(5)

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

    def test_helper_evidence_is_never_omitted_by_context_compaction(self):
        context = {'task': 'review', 'helper_evidence': 'x' * 5000,
                   'helper_assignments': [{'assignment': 'analysis-1', 'status': 'complete'}],
                   'helper_assignment': {'id': 'analysis-1', 'paths': ['src/a.py']},
                   'optional_bulk': 'y' * 15000}
        compact = json.loads(orc._bounded_context(context, 7000))
        self.assertEqual(compact['helper_evidence'], context['helper_evidence'])
        self.assertEqual(compact['helper_assignments'], context['helper_assignments'])
        self.assertEqual(compact['helper_assignment'], context['helper_assignment'])
        with self.assertRaisesRegex(ValueError, 'Essential handoff'):
            orc._bounded_context(context, 1000)
    def test_helper_grant_reuse_does_not_steal_writer_reservation(self):
        from unittest.mock import patch
        route = {'provider': 'opencode', 'model': 'provider/model',
                 'effort': 'high', 'billing': 'api'}
        route_sha = orc.route_authorization_sha(route)
        ledger = {'grants': {'grant': {'role': 'implementer', 'route_sha256': route_sha,
            'reservations': [
                {'id': 'writer', 'state': 'reserved', 'role': 'implementer',
                 'route_sha256': route_sha, 'lane': 'analysis-1'},
                {'id': 'helper', 'state': 'reserved', 'role': 'implementer',
                 'route_sha256': route_sha, 'lane': 'analysis-1',
                 'reservation_scope': 'helper'}]}}}
        with patch.object(orc, 'load_grant_ledger', return_value=ledger):
            writers = orc._held_lane_reservations(self.rundir, self.state,
                                                  'implementer', route, scope='writer')
            helpers = orc._held_lane_reservations(self.rundir, self.state,
                                                  'implementer', route, scope='helper')
        self.assertEqual(writers['analysis-1']['id'], 'writer')
        self.assertEqual(helpers['analysis-1']['id'], 'helper')
        problem = orc._reservation_expectation_problem(
            writers['analysis-1'], {'reservation_scope': 'helper'}, self.state,
            'implementer', route_sha, 0, ledger['grants']['grant'])
        self.assertIn('reservation scope', problem)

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
        helper['model_routes'] = {'implementer': copy.deepcopy(route)}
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
        with self.assertRaisesRegex(ValueError, 'approved Implementer route'):
            orc.call_model(slot, helper, self.cfg, 'implementer', 'implementer',
                           'Inspect', self.project, route=refused,
                           control_dir=self.rundir, assignment='slice-a',
                           access_mode='read_only')
        helper['model_routes']['implementer'] = copy.deepcopy(refused)
        with self.assertRaisesRegex(RuntimeError, 'confinement'):
            orc.call_model(slot, helper, self.cfg, 'implementer', 'implementer',
                           'Inspect', self.project, control_dir=self.rundir,
                           assignment='slice-a', access_mode='read_only')


class HelperStageTests(unittest.TestCase):
    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

    def test_normal_planning_stage_persists_helper_assignments(self):
        from unittest.mock import patch
        baseline.fast_route_resolution(self)
        plan = coordinator.make_plan()
        plan['batches'][0]['helper_slices'] = helper_slices(5)
        orc.validate_report('plan', plan)
        with patch.object(orc, 'strong_call', return_value=plan):
            result = orc.stage_run('test-run00')
        self.assertTrue(result['ok'], result)
        saved = orc.read_json(self.rundir / 'state.json')
        self.assertEqual(saved['plan']['batches'][0]['helper_slices'], helper_slices(5))

    def test_legacy_typo_and_test_stay_solo_without_reservations(self):
        from unittest.mock import patch
        baseline.fast_route_resolution(self)
        plan = coordinator.make_plan()
        plan['batches'][0]['acceptance'] = ['Fix one typo in app.py',
                                           'Test the same typo in app.py']
        self.state.update(phase='implement', plan=plan,
                          plan_version=orc.content_hash(plan), plan_revision=1,
                          amendment_epoch=0, authority_epoch=0,
                          plan_authority={'approved': True})
        orc.save(self.rundir, self.state)
        log = install_solo_worker(self)
        with patch.object(orc, '_reserve_parallel_authority', wraps=orc._reserve_parallel_authority) as reserve:
            result = orc.stage_run('test-run00')
        self.assertTrue(result['ok'], result)
        reserve.assert_not_called()
        self.assertEqual(log.read_text().splitlines(), ['abdullah-implementer'])
        saved = orc.read_json(self.rundir / 'state.json')
        self.assertEqual(saved['phase'], 'verify')
        self.assertEqual(saved['parallel_helpers']['lanes'], {})

    def test_saved_fix_and_test_assignments_stay_solo(self):
        from unittest.mock import patch
        baseline.fast_route_resolution(self)
        plan = coordinator.make_plan()
        batch = plan['batches'][0]
        batch['acceptance'] = ['Fix one typo in app.py', 'Test the same typo in app.py']
        batch['helper_slices'] = helper_slices(2, batch['acceptance'])
        batch['helper_slices'][0]['paths'] = ['src/app.py']
        batch['helper_slices'][1]['paths'] = ['tests/test_app.py']
        self.state.update(phase='implement', plan=plan,
                          plan_version=orc.content_hash(plan), plan_revision=1,
                          amendment_epoch=0, authority_epoch=0,
                          plan_authority={'approved': True})
        orc.save(self.rundir, self.state)
        log = install_solo_worker(self)
        with patch.object(orc, '_reserve_parallel_authority', wraps=orc._reserve_parallel_authority) as reserve:
            result = orc.stage_run('test-run00')
        self.assertTrue(result['ok'], result)
        reserve.assert_not_called()
        self.assertEqual(log.read_text().splitlines(), ['abdullah-implementer'])
        self.assertIn('dependent', orc.read_json(self.rundir / 'state.json')
                      ['parallel_helpers']['solo_reason'])

    def test_invalid_generated_helper_proposal_proceeds_solo(self):
        from unittest.mock import patch
        baseline.fast_route_resolution(self)
        plan = coordinator.make_plan()
        batch = plan['batches'][0]
        batch['acceptance'] = ['first area', 'second area']
        batch['helper_slices'] = helper_slices(2, batch['acceptance'])
        batch['helper_slices'][1]['depends_on'] = ['analysis-1']
        log = self.root / 'plan-solo-launches'
        fake = """#!/usr/bin/env python3
import json, pathlib, sys
args = sys.argv[1:]
name = pathlib.Path(sys.argv[0]).name
if '--version' in args:
    print('1.18.35'); sys.exit(0)
with pathlib.Path(%r).open('a') as out:
    out.write((('architect' if name == 'codex' else
                args[args.index('--agent') + 1].replace('abdullah-', '')) + '\\n'))
if name == 'codex':
    output = pathlib.Path(args[args.index('--output-last-message') + 1])
    output.write_text(%r)
    sys.exit(0)
report = {'contract_version': 2, 'status': 'complete', 'summary': 'solo complete',
          'files': [], 'tests': [], 'evidence': ['inspected'], 'unknowns': [],
          'findings': [], 'blocker': ''}
print(json.dumps({'type': 'text', 'sessionID': 'ses_plan',
                  'part': {'type': 'text', 'text': json.dumps(report)}}))
print(json.dumps({'type': 'step_finish', 'sessionID': 'ses_plan',
                  'part': {'type': 'step-finish', 'reason': 'stop'}}))
""" % (str(log), json.dumps(plan))
        for name in ('codex', 'opencode'):
            worker = self.root / 'fixture-bin' / name
            worker.write_text(fake)
            worker.chmod(0o755)
        with patch.object(orc, '_reserve_parallel_authority',
                          wraps=orc._reserve_parallel_authority) as reserve:
            planning = orc.stage_run('test-run00')
            self.assertTrue(planning['ok'], planning)
            self.assertEqual(orc.read_json(self.rundir / 'state.json')['phase'],
                             'implement')
            implementation = orc.stage_run('test-run00')
        self.assertTrue(implementation['ok'], implementation)
        reserve.assert_not_called()
        saved = orc.read_json(self.rundir / 'state.json')
        self.assertEqual(saved['phase'], 'verify')
        self.assertEqual(saved['parallel_helpers']['lanes'], {})
        self.assertIn('invalid helper assignments',
                      saved['parallel_helpers']['solo_reason'])
        self.assertEqual(log.read_text().splitlines(), ['architect', 'implementer'])

    def test_aliased_helper_scopes_fall_back_solo_without_reservation(self):
        from unittest.mock import patch
        (self.project / 'src').mkdir()
        (self.project / 'src' / 'app.py').write_text('value = 1\n')
        (self.project / 'alias').symlink_to(Path('src'), target_is_directory=True)
        source = orc.source_snapshot(self.project)
        for paths in (['src/app.py', 'alias/app.py'], ['src', 'alias/app.py']):
            batch = coordinator.make_plan()['batches'][0]
            batch['helper_slices'] = helper_slices(2)
            batch['helper_slices'][0]['paths'] = [paths[0]]
            batch['helper_slices'][1]['paths'] = [paths[1]]
            self.state.pop('parallel_helpers', None)
            with self.subTest(paths=paths), patch.object(
                    orc, '_reserve_parallel_authority') as reserve:
                result = orc._helper_evidence(
                    self.rundir, self.state, self.cfg, self.project, batch,
                    source, None)
                self.assertEqual(result, [])
                reserve.assert_not_called()
                self.assertIn('overlap',
                              self.state['parallel_helpers']['solo_reason'])
                self.assertEqual(self.state['parallel_helpers']['lanes'], {})

    def test_invalid_saved_assignments_fall_back_before_reservation(self):
        from unittest.mock import patch
        batch = coordinator.make_plan()['batches'][0]
        batch['helper_slices'] = helper_slices(2)
        batch['helper_slices'][1]['depends_on'] = ['analysis-1']
        with patch.object(orc, '_reserve_parallel_authority') as reserve:
            result = orc._helper_evidence(self.rundir, self.state, self.cfg, self.project,
                                          batch, orc.source_snapshot(self.project), None)
        self.assertEqual(result, [])
        reserve.assert_not_called()
        self.assertIn('invalid helper assignments', self.state['parallel_helpers']['solo_reason'])

    def test_unreadable_scope_falls_back_and_preserves_previous_helper_evidence(self):
        from unittest.mock import patch
        batch = coordinator.make_plan()['batches'][0]
        batch['helper_slices'] = helper_slices(2)
        previous = {'binding': 'old', 'lanes': {'old': {'status': 'complete'}}}
        self.state['parallel_helpers'] = copy.deepcopy(previous)
        with patch.object(orc, '_helper_plan_records', side_effect=OSError('unreadable')):
            result = orc._helper_evidence(self.rundir, self.state, self.cfg, self.project,
                                          batch, orc.source_snapshot(self.project), None)
        self.assertEqual(result, [])
        self.assertEqual(self.state['parallel_helper_history'][-1], previous)
        self.assertIn('unreadable', self.state['parallel_helpers']['solo_reason'])

    def test_five_helper_evidence_overflow_marks_omitted_slices(self):
        plan = coordinator.make_plan()
        batch = plan['batches'][0]
        batch['helper_slices'] = helper_slices(5)
        self.state.update(phase='implement', plan=plan,
                          plan_version=orc.content_hash(plan), plan_revision=1,
                          amendment_epoch=0)
        source = orc.source_snapshot(self.project)
        binding = orc.content_hash({'role': 'implementer', 'projection': None,
            'plan': self.state['plan_version'], 'revision': 1, 'amendment': 0,
            'batch': 0, 'source': orc.signature(source), 'slices': orc._helper_plan_records(batch)})
        lanes = {}
        for record in orc._helper_plan_records(batch):
            name = record['id']
            slot = self.rundir / 'helpers' / binding / name
            slot.mkdir(parents=True)
            report = {'status': 'complete', 'summary': 'x' * 7000}
            orc.atomic_json(slot / 'helper-result.json', {'binding': binding,
                'status': 'complete', 'report': report, 'report_sha256': orc.content_hash(report)})
            lanes[name] = {'status': 'complete', 'lane_dir': str(slot), 'slice': record['focus']}
        self.state['parallel_helpers'] = {'binding': binding, 'role': 'implementer',
                                          'phase': 'implement', 'lanes': lanes}
        reports = orc._helper_evidence(self.rundir, self.state, self.cfg, self.project,
                                      batch, source, None)
        self.assertEqual(len(reports), 3)
        self.assertEqual(sum(item['status'] == 'failed' for item in lanes.values()), 2)
        self.assertTrue(all(item.get('coverage_reason') for item in lanes.values()
                            if item['status'] == 'failed'))

    def test_oversized_helper_report_is_truncated_not_discarded(self):
        plan = coordinator.make_plan()
        batch = plan['batches'][0]
        batch['acceptance'] = ['first', 'second']
        batch['helper_slices'] = helper_slices(2, batch['acceptance'])
        self.state.update(phase='implement', plan=plan,
                          plan_version=orc.content_hash(plan), plan_revision=1,
                          amendment_epoch=0)
        source = orc.source_snapshot(self.project)
        binding = orc.content_hash({'role': 'implementer', 'projection': None,
            'plan': self.state['plan_version'], 'revision': 1, 'amendment': 0,
            'batch': 0, 'source': orc.signature(source), 'slices': orc._helper_plan_records(batch)})
        lanes = {}
        for index, text in enumerate(batch['acceptance'], 1):
            name = f'analysis-{index}'
            slot = self.rundir / 'helpers' / binding / name
            slot.mkdir(parents=True)
            report = {'status': 'complete', 'summary': 'x' * (31000 if index == 1 else 3)}
            orc.atomic_json(slot / 'helper-result.json', {'binding': binding,
                'status': 'complete', 'report': report, 'report_sha256': orc.content_hash(report)})
            lanes[name] = {'status': 'complete', 'lane_dir': str(slot), 'slice': text}
        self.state['parallel_helpers'] = {'binding': binding, 'role': 'implementer',
                                          'phase': 'implement', 'lanes': lanes}
        reports = orc._helper_evidence(self.rundir, self.state, self.cfg, self.project,
                                      batch, source, None)
        self.assertEqual([item['assignment'] for item in reports],
                         ['analysis-1', 'analysis-2'])
        first = next(item for item in reports if item['assignment'] == 'analysis-1')
        self.assertTrue(first['truncated'])
        self.assertLessEqual(len(first['report']['projection']),
                             orc.HELPER_REPORT_HANDOFF_LIMIT)
        self.assertEqual(lanes['analysis-1']['status'], 'complete')
        self.assertIn('truncated', lanes['analysis-1']['coverage_reason'])
        journal = [json.loads(line) for line in
                   (self.rundir / orc.JOURNAL_FILE).read_text().splitlines()
                   if line.strip()]
        self.assertTrue(any(row.get('event') == 'helper_evidence_truncated'
                            and row.get('assignment') == 'analysis-1'
                            for row in journal))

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

    def test_stopped_orphan_helper_recovers_without_redispatch(self):
        from unittest.mock import patch
        plan = coordinator.make_plan()
        batch = plan['batches'][0]
        batch['acceptance'] = ['first', 'second']
        batch['helper_slices'] = helper_slices(2, batch['acceptance'])
        self.state.update(phase='implement', plan=plan,
                          plan_version=orc.content_hash(plan), plan_revision=1,
                          amendment_epoch=0)
        source = orc.source_snapshot(self.project)
        binding = orc.content_hash({'role': 'implementer', 'projection': None,
            'plan': self.state['plan_version'], 'revision': 1, 'amendment': 0,
            'batch': 0, 'source': orc.signature(source), 'slices': orc._helper_plan_records(batch)})
        lanes = {}
        for index, text in enumerate(batch['acceptance'], 1):
            name = f'analysis-{index}'
            slot = self.rundir / 'helpers' / binding / name
            slot.mkdir(parents=True)
            lanes[name] = {'status': 'running' if index == 1 else 'complete',
                           'lane_dir': str(slot), 'slice': text}
            if index == 1:
                job_dir = slot / 'jobs' / 'orphan'
                job_dir.mkdir(parents=True)
                orc.atomic_json(job_dir / 'dispatch.json', {
                    'source': source, 'kind': 'implementer', 'role': 'implementer',
                    'access_mode': 'read_only'})
                child = copy.deepcopy(self.state)
                child.update(id='test-run00--analysis-1', parent_run_id='test-run00',
                             active_job={'id': 'orphan', 'kind': 'implementer',
                                         'role': 'implementer', 'status': 'running',
                                         'path': str(job_dir), 'access_mode': 'read_only'})
                attempt = orc.reserve_stage_attempt(child, lane=name, job_id='orphan')['attempt']
                attempt.update(dispatched=True, attempt_state='dispatched')
                orc.save(slot, child)
            else:
                report = {'contract_version': 2, 'status': 'complete', 'summary': 'second',
                          'files': [], 'tests': [], 'evidence': ['second'],
                          'unknowns': [], 'blocker': ''}
                orc.atomic_json(slot / 'helper-result.json', {'binding': binding,
                    'status': 'complete', 'report': report, 'report_sha256': orc.content_hash(report)})
        self.state['parallel_helpers'] = {'binding': binding, 'role': 'implementer',
                                          'phase': 'implement', 'lanes': lanes}
        live = {'stopped': False, 'survivors': [{'pid': 123}],
                'reasons': ['live'], 'liveness': {'alive': True}}
        with patch.object(orc, 'inspect_execution', return_value=live), \
             patch.object(orc, 'call_model', side_effect=AssertionError('duplicate launch')):
            with self.assertRaisesRegex(RuntimeError, 'custody is unproven'):
                orc._helper_evidence(self.rundir, self.state, self.cfg,
                                     self.project, batch, source, None)
        inspection = {'stopped': True, 'survivors': [], 'reasons': [], 'liveness': {'alive': False}}
        dispatch_path = Path(lanes['analysis-1']['lane_dir']) / 'jobs' / 'orphan' / 'dispatch.json'
        orc.atomic_json(dispatch_path, {'source': {}, 'kind': 'implementer',
                                        'role': 'implementer', 'access_mode': 'read_only'})
        with patch.object(orc, 'inspect_execution', return_value=inspection), \
             patch.object(orc, 'recover_finished_dispatch', return_value=False):
            with self.assertRaisesRegex(RuntimeError, 'source cannot be proven'):
                orc._helper_evidence(self.rundir, self.state, self.cfg,
                                     self.project, batch, source, None)
        orc.atomic_json(dispatch_path, {'source': source, 'kind': 'implementer',
                                        'role': 'implementer', 'access_mode': 'read_only'})
        with patch.object(orc, 'inspect_execution', return_value=inspection), \
             patch.object(orc, 'recover_finished_dispatch', return_value=False), \
             patch.object(orc, 'call_model', side_effect=AssertionError('duplicate launch')):
            result = orc._helper_evidence(self.rundir, self.state, self.cfg,
                                          self.project, batch, source, None)
        self.assertEqual([item['assignment'] for item in result], ['analysis-2'])
        child = orc.read_json(Path(lanes['analysis-1']['lane_dir']) / 'state.json')
        self.assertIsNone(child['active_job'])
        self.assertEqual(lanes['analysis-1']['status'], 'failed')

    def test_recovery_refuses_unattested_completed_helper(self):
        plan = coordinator.make_plan()
        batch = plan['batches'][0]
        batch['acceptance'] = ['first', 'second']
        batch['helper_slices'] = helper_slices(2, batch['acceptance'])
        self.state.update(phase='implement', plan=plan,
                          plan_version=orc.content_hash(plan), plan_revision=1,
                          amendment_epoch=0)
        source = orc.source_snapshot(self.project)
        binding = orc.content_hash({'role': 'implementer', 'projection': None,
            'plan': self.state['plan_version'], 'revision': 1, 'amendment': 0,
            'batch': 0, 'source': orc.signature(source), 'slices': orc._helper_plan_records(batch)})
        slot = self.rundir / 'helpers' / binding / 'analysis-1'
        slot.mkdir(parents=True)
        job_dir = slot / 'jobs' / 'old'
        job_dir.mkdir(parents=True)
        orc.atomic_json(job_dir / 'report.json', {'status': 'blocked'})
        child = copy.deepcopy(self.state)
        child['completed_jobs'] = [{'id': 'old', 'status': 'complete',
            'path': str(job_dir), 'access_mode': 'read_only',
            'read_projection': {'source_sha256': orc.source_write_sha(source)}}]
        orc.save(slot, child)
        self.state['parallel_helpers'] = {'binding': binding, 'role': 'implementer',
            'lanes': {'analysis-1': {'status': 'interrupted', 'lane_dir': str(slot),
                                      'slice': 'first'}}}
        with self.assertRaisesRegex(RuntimeError, 'completion.*attest'):
            orc._helper_evidence(self.rundir, self.state, self.cfg, self.project,
                                 batch, source, None)

    def test_helper_rate_limit_enters_automatic_recovery_ledger(self):
        plan = coordinator.make_plan()
        batch = plan['batches'][0]
        batch['acceptance'] = ['first', 'second']
        batch['helper_slices'] = helper_slices(2, batch['acceptance'])
        self.state.update(phase='implement', plan=plan,
                          plan_version=orc.content_hash(plan), plan_revision=1,
                          amendment_epoch=0, automatic_continuation={'enabled': True})
        source = orc.source_snapshot(self.project)
        binding = orc.content_hash({'role': 'implementer', 'projection': None,
            'plan': self.state['plan_version'], 'revision': 1, 'amendment': 0,
            'batch': 0, 'source': orc.signature(source), 'slices': orc._helper_plan_records(batch)})
        lanes = {}
        for index, text in enumerate(batch['acceptance'], 1):
            name = f'analysis-{index}'
            slot = self.rundir / 'helpers' / binding / name
            slot.mkdir(parents=True)
            lanes[name] = {'status': 'failed', 'lane_dir': str(slot), 'slice': text}
            orc.atomic_json(slot / 'helper-result.json', {
                'binding': binding, 'status': 'failed',
                'error': 'rate_limited' if index == 1 else 'failed'})
            if index == 1:
                child = copy.deepcopy(self.state)
                child['id'] = 'test-run00--analysis-1'
                attempt = orc.reserve_stage_attempt(child, lane=name, job_id='rate-job')['attempt']
                attempt['dispatched'] = True
                orc.record_stage_attempt_outcome(
                    child, attempt, outcome='failed', failure_class='rate_limit',
                    reason_code='rate_limited', job_id='rate-job', stopped=True,
                    source_intact=True, budgeted=True)
                orc.save(slot, child)
        self.state['parallel_helpers'] = {'binding': binding, 'role': 'implementer',
                                          'phase': 'implement', 'lanes': lanes}
        orc.save(self.rundir, self.state)
        with self.assertRaisesRegex(RuntimeError, 'rate_limited'):
            orc._helper_evidence(self.rundir, self.state, self.cfg, self.project,
                                 batch, source, None)
        view = orc._automatic_recovery_view(self.state)
        self.assertEqual(view['state'], 'cooling')
        self.assertEqual(view['last_failure_class'], 'rate_limit')
        self.assertEqual(orc._automatic_recovery_conditions(self.state)['reason'], 'cooldown')
        self.state['automatic_recovery']['next_attempt_at'] = '2000-01-01T00:00:00+00:00'
        self.assertTrue(orc._automatic_recovery_conditions(self.state)['allowed'])

    def test_rate_limited_helper_does_not_launch_lead_on_same_route(self):
        baseline.fast_route_resolution(self)
        plan = coordinator.make_plan()
        plan['batches'][0]['acceptance'] = ['first area works', 'second area works']
        plan['batches'][0]['helper_slices'] = helper_slices(2, plan['batches'][0]['acceptance'])
        self.state.update(phase='implement', plan=plan,
                          plan_version=orc.content_hash(plan), plan_revision=1,
                          amendment_epoch=0, authority_epoch=0,
                          plan_authority={'approved': True})
        orc.save(self.rundir, self.state)
        worker = self.root / 'fixture-bin' / 'opencode'
        log = self.root / 'failure-launches'
        worker.write_text("""#!/usr/bin/env python3
import json, pathlib, sys
if '--version' in sys.argv:
    print('1.18.35'); sys.exit(0)
agent = sys.argv[sys.argv.index('--agent') + 1]
prompt = sys.argv[-1]
with pathlib.Path(%r).open('a') as out:
    out.write(json.dumps({'agent':agent, 'prompt':prompt}) + '\\n')
if agent == 'abdullah-explorer' and '"slice": "first area works"' in prompt:
    print(json.dumps({'type':'error','sessionID':'ses_rate',
                      'error':{'status':429,'message':'rate limit exceeded'}}))
    sys.exit(2)
summary = 'second slice evidence' if agent == 'abdullah-explorer' else 'lead covered missing slice'
report = {'contract_version':2, 'status':'complete', 'summary':summary,
          'files':[], 'tests':[], 'evidence':[summary], 'unknowns':[], 'blocker':''}
print(json.dumps({'type':'text','sessionID':'ses_fixture',
                  'part':{'type':'text','text':json.dumps(report)}}))
print(json.dumps({'type':'step_finish','sessionID':'ses_fixture',
                  'part':{'type':'step-finish','reason':'stop'}}))
""" % str(log))
        worker.chmod(0o755)
        result = orc.stage_run('test-run00')
        launches = [json.loads(line) for line in log.read_text().splitlines()]
        self.assertEqual(len([item for item in launches if item['agent'] == 'abdullah-explorer']), 2)
        lead = [item for item in launches if item['agent'] == 'abdullah-implementer']
        self.assertEqual(len(lead), 0, result)
        saved = orc.read_json(self.rundir / 'state.json')
        self.assertEqual(saved['phase'], 'implement')
        self.assertEqual(saved['status'], 'rate_limited')
        self.assertEqual(sorted(lane['status'] for lane in
                                saved['parallel_helpers']['lanes'].values()),
                         ['complete', 'failed'])
        saved['parallel_helpers']['rate_limit_until'] = '2000-01-01T00:00:00+00:00'
        orc.save(self.rundir, saved)
        resumed = orc.resume_run('test-run00')
        self.assertTrue(resumed['ok'], resumed)
        final = orc.stage_run('test-run00')
        launches = [json.loads(line) for line in log.read_text().splitlines()]
        self.assertEqual(len([item for item in launches if item['agent'] == 'abdullah-explorer']), 2)
        lead = [item for item in launches if item['agent'] == 'abdullah-implementer']
        self.assertEqual(len(lead), 1, final)
        self.assertIn('second slice evidence', lead[0]['prompt'])
        self.assertIn('cover any missing slices', lead[0]['prompt'])
        self.assertIn('analysis-1', lead[0]['prompt'])
        self.assertIn('first area works', lead[0]['prompt'])
        self.assertIn('"status": "failed"', lead[0]['prompt'])
        self.assertEqual(orc.read_json(self.rundir / 'state.json')['phase'], 'verify')

    def test_serial_and_parallel_equivalent_work_timing(self):
        import time
        baseline.fast_route_resolution(self)
        worker = self.root / 'fixture-bin' / 'opencode'
        worker.write_text("""#!/usr/bin/env python3
import json, sys, time
if '--version' in sys.argv:
    print('1.18.35'); sys.exit(0)
agent = sys.argv[sys.argv.index('--agent') + 1]
prompt = sys.argv[-1]
if agent == 'abdullah-explorer':
    time.sleep(16)
    summary = 'completed one timed slice'
else:
    if 'completed one timed slice' not in prompt:
        time.sleep(32)
    summary = 'completed both timed slices'
report = {'contract_version':2, 'status':'complete', 'summary':summary,
          'files':[], 'tests':[], 'evidence':[summary], 'unknowns':[], 'blocker':''}
print(json.dumps({'type':'text','sessionID':'ses_timing',
                  'part':{'type':'text','text':json.dumps(report)}}))
print(json.dumps({'type':'step_finish','sessionID':'ses_timing',
                  'part':{'type':'step-finish','reason':'stop'}}))
""")
        worker.chmod(0o755)
        timings = {}
        for mode, acceptance in [('parallel', ['slice one', 'slice two']),
                                 ('serial', ['slice one and slice two'])]:
            plan = coordinator.make_plan()
            plan['batches'][0]['acceptance'] = acceptance
            plan['batches'][0]['helper_slices'] = helper_slices(2, acceptance) if mode == 'parallel' else None
            self.state.update(status='running', phase='implement', plan=plan,
                              plan_version=orc.content_hash(plan), plan_revision=1,
                              amendment_epoch=0, authority_epoch=0,
                              plan_authority={'approved': True},
                              completed_jobs=[], failed_jobs=[], active_job=None,
                              implementation=None, implementation_job=None)
            self.state.pop('retry_ledger', None)
            orc.save(self.rundir, self.state)
            started = time.monotonic()
            result = orc.stage_run('test-run00')
            timings[mode] = time.monotonic() - started
            self.assertTrue(result['ok'], result)
            self.assertEqual(orc.read_json(self.rundir / 'state.json')['phase'], 'verify')
        print('equivalent 32-second fixture work: parallel=%.2fs serial=%.2fs' %
              (timings['parallel'], timings['serial']))
        self.assertLess(timings['parallel'], timings['serial'])

    def test_stop_during_helper_fanout_never_launches_lead(self):
        import sys
        import threading
        import time
        baseline.fast_route_resolution(self)
        plan = coordinator.make_plan()
        plan['batches'][0]['acceptance'] = ['first area works', 'second area works']
        plan['batches'][0]['helper_slices'] = helper_slices(2, plan['batches'][0]['acceptance'])
        self.state.update(phase='implement', plan=plan,
                          plan_version=orc.content_hash(plan), plan_revision=1,
                          amendment_epoch=0, authority_epoch=0,
                          plan_authority={'approved': True})
        orc.save(self.rundir, self.state)
        worker = self.root / 'fixture-bin' / 'opencode'
        markers = self.root / 'stop-markers'
        markers.mkdir()
        worker.write_text("""#!/usr/bin/env python3
import os, pathlib, sys, time
if '--version' in sys.argv:
    print('1.18.35'); sys.exit(0)
agent = sys.argv[sys.argv.index('--agent') + 1]
(pathlib.Path(%r) / (agent + str(os.getpid()))).write_text('running')
time.sleep(60)
""" % str(markers))
        worker.chmod(0o755)
        result = []
        thread = threading.Thread(target=lambda: result.append(orc.stage_run('test-run00')))
        thread.start()
        self.addCleanup(lambda: thread.join(timeout=15))
        limit = time.monotonic() + 35
        while len(list(markers.iterdir())) < 2 and time.monotonic() < limit:
            time.sleep(.1)
        self.assertEqual(len(list(markers.iterdir())), 2)
        snapshot = orc.status_run('test-run00')
        attempt = snapshot['stage_progress']['attempt_id']
        self.assertEqual(len(snapshot['stage_progress']['assignments']), 2)
        self.assertEqual({item['role'] for item in snapshot['stage_progress']['assignments']},
                         {'implementer'})
        self.assertTrue(all(item['expected'] for item in snapshot['stage_progress']['assignments']))
        attached = orc.stage_run('test-run00')
        self.assertTrue(attached['attached'])
        self.assertTrue(attached['pending'])
        self.assertEqual(len(list(markers.iterdir())), 2)
        orc.interrupt_run('test-run00', expected_attempt=attempt)
        thread.join(timeout=30)
        self.assertFalse(thread.is_alive())
        self.assertFalse(any(path.name.startswith('abdullah-implementer')
                             for path in markers.iterdir()))
        stopped = orc.read_json(self.rundir / 'state.json')
        self.assertNotEqual(stopped['phase'], 'verify')
        limit = time.monotonic() + 15
        problems = orc._reconcile_parallel_lane_processes(self.rundir, stopped)
        while problems and time.monotonic() < limit:
            time.sleep(.2)
            problems = orc._reconcile_parallel_lane_processes(self.rundir, stopped)
        self.assertFalse(problems)
        from unittest.mock import patch
        with patch.object(orc, 'call_model', side_effect=AssertionError('duplicate launch')):
            reused = orc._helper_evidence(self.rundir, stopped, self.cfg, self.project,
                                          plan['batches'][0],
                                          orc.source_snapshot(self.project), None)
        self.assertEqual(reused, [])

    def test_two_helpers_overlap_and_lead_receives_their_evidence(self):
        self._implementer_barrier(2)

    def test_five_helpers_overlap_and_lead_receives_their_evidence(self):
        self._implementer_barrier(5)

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

    def test_reviewer_typo_batch_with_solo_plan_stays_solo(self):
        from unittest.mock import patch
        plan = coordinator.make_plan()
        plan['batches'][0]['acceptance'] = ['Fix one typo in app.py',
                                           'Test the same typo in app.py']
        plan['batches'][0]['helper_slices'] = None
        with patch.object(coordinator, 'make_plan', return_value=plan):
            self.prepare(phase='review')
        log = install_solo_worker(self)
        with patch.object(orc, '_reserve_parallel_authority', wraps=orc._reserve_parallel_authority) as reserve:
            result = orc.stage_run('test-run00')
        self.assertTrue(result['ok'], result)
        reserve.assert_not_called()
        self.assertEqual(log.read_text().splitlines(), ['abdullah-reviewer'])
        self.assertEqual(orc.read_json(self.rundir / 'state.json')['phase'], 'accept')
    def test_missing_review_slice_accepts_explicit_lead_coverage(self):
        from unittest.mock import patch
        self.prepare(phase='review')
        stubs = self.review_stubs()
        report = self.reviewer_report()
        report['evidence'].append('helper-coverage:analysis-1: inspected app.py')
        def missing(*args, **kwargs):
            self.state['parallel_helpers'] = {
                'role': 'reviewer', 'lanes': {'analysis-1': {'status': 'failed'}}}
            return []
        job = {'id': 'reviewer-new', 'kind': 'reviewer', 'role': 'reviewer',
               'status': 'complete', 'path': str(self.rundir / 'jobs/reviewer-new')}
        with stubs[0], stubs[1], stubs[2], patch.object(
                orc, 'call_model', return_value=(report, job)), patch.object(
                orc, '_helper_evidence', side_effect=missing):
            orc.advance(self.rundir, self.state, self.cfg)
        self.assertEqual(orc.read_json(self.rundir / 'state.json')['phase'], 'accept')

    def test_missing_review_slice_requires_lead_coverage_evidence(self):
        from unittest.mock import patch
        self.prepare(phase='review')
        stubs = self.review_stubs()
        def missing(*args, **kwargs):
            self.state['parallel_helpers'] = {
                'role': 'reviewer', 'lanes': {'analysis-1': {'status': 'failed', 'slice': 'first area'}}}
            return []
        with stubs[0], stubs[1], stubs[2], stubs[3] as model, patch.object(
                orc, '_helper_evidence', side_effect=missing):
            orc.advance(self.rundir, self.state, self.cfg)
        context = model.call_args.args[5][orc.PROMPT_REQUEST_KEY]['context']
        self.assertEqual(context['helper_assignments'],
                         [{'assignment': 'analysis-1', 'slice': 'first area', 'status': 'failed'}])
        saved = orc.read_json(self.rundir / 'state.json')
        self.assertNotEqual(saved['phase'], 'accept')
        self.assertIn('coverage', saved['pause_reason'].lower())

    def test_reviewer_helpers_overlap_and_lead_synthesizes(self):
        self._reviewer_barrier(2)

    def test_five_reviewer_helpers_overlap_and_lead_synthesizes(self):
        self._reviewer_barrier(5)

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
