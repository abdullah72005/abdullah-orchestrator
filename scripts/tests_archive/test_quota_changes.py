import unittest
import contextlib
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from test_orchestrator import ControlTests, orc, dead_process_identity


class QuotaChanges(unittest.TestCase):
    def setUp(self):
        ControlTests.setUp(self)
        self.state['single_batch_fast_path'] = True

    def real_verification(self, checks=None, final=False, title='one'):
        """Create an actual supervisor record; pathless fixtures are not valid."""
        evidence = orc.run_checks(
            self.rundir, self.state, self.cfg, self.project,
            {'title': title, 'checks': checks or [['true']]}, final=final)
        self.state['verification'] = {
            'path': evidence['path'], 'passed': True,
            'candidate_hash': evidence['after_hash'],
            'evidence_version': evidence['evidence_version'],
            'record_sha256': orc._sha256_file(Path(evidence['path']))}
        self.state['check_progress'] = None
        orc.save(self.rundir, self.state)
        return self.state['verification']

    def test_single_batch_accept_runs_final_checks_before_one_decision(self):
        plan = {'batches': [{'title': 'one', 'checks': [['true']]}]}
        self.state.update(phase='accept', plan=plan,
                          review={'status': 'complete', 'findings': []})
        self.real_verification()
        verdict = {'verdict': 'approved', 'reason': 'inspected', 'inspected': ['app.py'],
                   'correction': '', 'dismissed_findings': []}
        real_checks = orc.run_checks
        with patch.object(orc, 'run_checks', wraps=real_checks) as checks, \
                patch.object(orc, 'strong_call', return_value=verdict) as strong:
            orc.advance(self.rundir, self.state, self.cfg)
        checks.assert_not_called()
        self.assertEqual(strong.call_count, 1)
        self.assertEqual(self.state['status'], 'complete')
        self.assertEqual(len(self.state['accepted_batches']), 1)
        self.assertTrue(self.state['final_evidence']['final'])
        self.assertTrue(self.state['final_evidence']['reuse'])
        self.assertEqual(self.state['final_acceptance']['mode'],
                         'reused_supervisor_verification')

    def test_explorer_requires_full_evidence(self):
        with self.assertRaises(ValueError):
            orc.validate_report('explorer', {'status':'complete', 'summary':'done'})

    def test_explorer_cli_run_identifiers(self):
        for args in (['explore', 'test-run00', '--task', 'inspect'],
                     ['explore', '--run', 'test-run00', '--task', 'inspect']):
            with self.subTest(args=args), patch.object(orc, 'explore') as explore:
                self.assertEqual(orc.main(args), 0)
                self.assertEqual(explore.call_args.args[0].run, 'test-run00')
        for args in (['explore', '--task', 'inspect'],
                     ['explore', 'one', '--run', 'two', '--task', 'inspect']):
            with self.subTest(args=args), patch.object(orc, 'explore') as explore, contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(orc.main(args), 2)
                self.assertIn('exactly one run ID', err.getvalue())
                explore.assert_not_called()

    def test_architect_explorer_command_uses_positional_id(self):
        self.state['explorer_policy'] = 'on_demand'
        context = orc.architect_context(self.rundir, self.state, 'plan')
        self.assertIn(' explore ' + self.state['id'] + ' --task ', context['explorer_dispatch'])
        self.assertNotIn(' explore --run ', context['explorer_dispatch'])

    def test_handoff_rejects_missing_authorization(self):
        with self.assertRaisesRegex(ValueError, 'authorization'):
            orc.validate_handoff({}, self.project, False)

    def test_context_does_not_repeat_current_batch_in_plan(self):
        batch = {'title':'unique batch', 'goal':'implement', 'acceptance':['x'], 'checks':[['true']], 'risk':'ordinary'}
        self.state['plan'] = {'summary':'plan', 'invariants':['x'], 'batches':[batch]}
        context = orc.architect_context(self.rundir, self.state, 'decision')
        self.assertNotIn('batches', context['approved_plan'])
        self.assertEqual(context['batch'], batch)

    def handoff(self):
        return {'goal':'Add a feature', 'provenance':'Approved by user', 'architectural_decisions':'Keep API stable',
                'execution_restrictions':'No deploy', 'source':orc.source_snapshot(self.project),
                'plan':{'status':'complete', 'summary':'approved', 'invariants':['Keep API stable'], 'blocker':'',
                        'batches':[{'title':'one','goal':'change','acceptance':['works'], 'checks':[['true']], 'risk':'ordinary'}]}}

    def test_handoff_valid_stale_and_incomplete(self):
        handoff = self.handoff()
        self.assertEqual(orc.validate_handoff(handoff, self.project, True, 'Add a feature'), handoff['plan'])
        with self.assertRaises(ValueError):
            orc.validate_handoff(handoff, self.project, True, 'different goal')
        handoff['plan']['batches'][0]['acceptance'] = []
        with self.assertRaises(ValueError):
            orc.validate_handoff(handoff, self.project, True, 'Add a feature')
        handoff = self.handoff()
        (self.project / 'app.py').write_text('changed')
        with self.assertRaisesRegex(ValueError, 'stale'):
            orc.validate_handoff(handoff, self.project, True, 'Add a feature')

    def _begin_handoff(self):
        goal = self.root / 'goal.txt'
        goal.write_text('Add a feature')
        handoff = self.root / 'handoff.json'
        handoff.write_text(json.dumps(self.handoff()))
        args = SimpleNamespace(project=str(self.project), goal_file=str(goal), approved_handoff=str(handoff),
                               authorize_handoff=True, plan_approval=False, require_explorer=False,
                               skip_doctor=True, host='codex', background=False)
        with patch.object(orc, 'DEFAULT_STATE', self.root / 'new-runs'), \
                patch.object(orc, 'serve') as serve, \
                contextlib.redirect_stdout(io.StringIO()):
            orc.begin(args)
            folder = next((self.root / 'new-runs').glob('*/state.json')).parent
            state = orc.read_json(folder / 'state.json')
        serve.assert_called_once()
        return folder, state

    def test_explicit_handoff_start_persists_and_requires_confirmation(self):
        _, state = self._begin_handoff()
        # Authorizing the handoff imports the proposal and requests
        # confirmation; it is not consent and must not skip the gate.
        self.assertEqual(state['phase'], 'plan')
        self.assertEqual(state['status'], 'awaiting_plan_approval')
        authorization = state['handoff_authorization']
        self.assertEqual(authorization['version'], 2)
        self.assertTrue(authorization['requested'])
        self.assertFalse(authorization['confirmed'])
        self.assertFalse(authorization['explicit_user_authorization'])
        self.assertFalse(state['plan_authority']['approved'])
        self.assertIn('approve-plan', state['pause_reason'])
        self.assertEqual(state['approved_handoff']['execution_restrictions'], 'No deploy')

    def test_confirmed_handoff_approval_then_allows_implement(self):
        folder, state = self._begin_handoff()
        run_id = state['id']
        authorization = {'actor': 'test-operator', 'method': 'interactive-tty-confirmation',
                         'action': 'approve-plan', 'run_id': run_id, 'at': orc.now()}
        with patch.object(orc, 'DEFAULT_STATE', self.root / 'new-runs'), \
                patch.object(orc, 'require_human_operator', return_value=authorization), \
                patch.object(orc, 'permission_preflight',
                             return_value={'ok': True, 'missing': []}):
            orc.approve_plan_run(run_id, f'approve-plan:{run_id}')
        state = orc.read_json(folder / 'state.json')
        self.assertEqual(state['status'], 'running')
        self.assertEqual(state['phase'], 'implement')
        self.assertTrue(state['handoff_authorization']['confirmed'])
        self.assertTrue(state['handoff_authorization']['explicit_user_authorization'])
        self.assertTrue(state['plan_authority']['approved'])
        self.assertEqual(state['plan_authority']['approval']['approval_kind'], 'plan')
        with patch.object(orc, 'DEFAULT_STATE', self.root / 'new-runs'), \
                patch.object(orc, 'advance') as advance:
            result = orc.stage_run(run_id)
        advance.assert_called_once()
        self.assertTrue(result['ok'])

    def test_handoff_detects_source_change_after_required_exploration(self):
        self.state.update(phase='implement', handoff_authorization={'explicit_user_authorization':True},
                          baseline=orc.source_snapshot(self.project), plan=self.handoff()['plan'],
                          completed_jobs=[{'role':'explorer'}])
        (self.project / 'app.py').write_text('changed')
        with patch.object(orc, 'call_model') as model:
            orc.advance(self.rundir, self.state, self.cfg)
        model.assert_not_called()
        self.assertEqual(self.state['status'], 'blocked')

    def test_changed_candidate_goes_back_to_verification(self):
        self.state.update(phase='accept', plan={'batches':[{'title':'one','checks':[['true']]}]},
                          verification={'candidate_hash':'old','passed':True}, review={'status':'complete','findings':[]})
        with patch.object(orc, 'strong_call') as strong:
            orc.advance(self.rundir, self.state, self.cfg)
        strong.assert_not_called()
        self.assertEqual(self.state['phase'], 'verify')
        self.assertIsNone(self.state['review'])

    def test_failed_final_checks_do_not_accept(self):
        self.state.update(phase='accept', plan={'batches': [{'title': 'one', 'checks': [['false']]}]},
                          review={'status': 'complete', 'findings': []})
        self.real_verification()
        with patch.object(orc, 'strong_call') as strong:
            orc.advance(self.rundir, self.state, self.cfg)
        strong.assert_not_called()
        self.assertEqual(self.state['status'], 'blocked')

    def test_incomplete_review_does_not_accept(self):
        self.state.update(phase='accept', plan={'batches': [{'title': 'one', 'checks': [['true']]}]},
                          review={'status': 'blocked', 'findings': []})
        self.real_verification()
        with patch.object(orc, 'strong_call') as strong:
            orc.advance(self.rundir, self.state, self.cfg)
        strong.assert_not_called()
        self.assertEqual(self.state['status'], 'blocked')

    def test_recovered_decision_is_consumed_without_second_call(self):
        plan = {'batches': [{'title': 'one', 'checks': [['true']]}]}
        self.state.update(phase='accept', plan=plan,
                          plan_version=orc.content_hash(plan),
                          review={'status': 'complete', 'findings': []})
        batch_ref = self.real_verification()
        self.state['single_batch_verification'] = dict(batch_ref)
        final_evidence = orc.run_checks(
            self.rundir, self.state, self.cfg, self.project,
            {'title': 'feature integration', 'checks': [['true']]}, final=True)
        self.state['verification'] = {
            'path': final_evidence['path'], 'passed': True,
            'candidate_hash': final_evidence['after_hash'],
            'evidence_version': final_evidence['evidence_version'],
            'record_sha256': orc._sha256_file(Path(final_evidence['path']))}
        verdict = {'verdict': 'approved', 'reason': 'inspected', 'inspected': ['app.py'],
                   'correction': '', 'dismissed_findings': []}
        binding = orc.make_decision_binding(
            self.state, self.project, [batch_ref, self.state['verification']])
        jobdir = self.rundir / 'jobs' / 'decision-recovered'
        jobdir.mkdir(parents=True)
        orc.atomic_json(jobdir / 'execution.json', {'returncode': 0})
        orc.atomic_json(jobdir / 'report.json', verdict)
        orc.atomic_json(jobdir / 'decision-binding.json', binding)
        orc.atomic_json(jobdir / 'dispatch.json', {
            'kind': 'decision', 'role': 'architect',
            'source': orc.source_snapshot(self.project)})
        orc.atomic_json(jobdir / 'completion.json', {
            'final_snapshot': orc.source_snapshot(self.project), 'session_id': None})
        self.state['active_job'] = {'id': 'recovered', 'kind': 'decision', 'role': 'architect',
                                    'path': str(jobdir), 'status': 'running',
                                    **dead_process_identity()}
        self.assertTrue(orc.recover_finished_dispatch(self.rundir, self.state))
        with patch.object(orc, 'strong_call') as strong:
            orc.advance(self.rundir, self.state, self.cfg)
        strong.assert_not_called()
        self.assertEqual(self.state['status'], 'complete')

    def test_consumed_blocked_decision_gets_new_evidence_aware_call(self):
        plan = {'batches': [{'title': 'one', 'checks': [['true']]}]}
        verdict = {'verdict': 'approved', 'reason': 'inspected',
                   'inspected': ['app.py'], 'correction': '',
                   'dismissed_findings': []}
        self.state.update(
            phase='accept', status='blocked', plan=plan,
            review={'status': 'complete', 'findings': []},
            single_batch_fast_path=True, last_consumed_job_id='decision-old',
            completed_jobs=[{'id': 'decision-old', 'kind': 'decision', 'role': 'architect',
                             'path': str(self.rundir / 'jobs' / 'decision-old'),
                             'status': 'complete'}])
        self.real_verification()
        real_checks = orc.run_checks
        with patch.object(orc, 'run_checks', wraps=real_checks) as checks, \
                patch.object(orc, 'strong_call', return_value=verdict) as strong:
            orc.advance(self.rundir, self.state, self.cfg)
        self.assertEqual(strong.call_count, 1)
        checks.assert_not_called()
        self.assertTrue(self.state['final_evidence']['reuse'])
        self.assertEqual(self.state['status'], 'complete')
        self.assertEqual(self.state['final_verdict']['verdict'], 'approved')

    def test_serious_finding_cannot_be_silently_accepted(self):
        finding = {'severity': 'high', 'confidence': 'confirmed',
                   'location': 'app.py:1', 'claim': 'bug', 'evidence': 'code'}
        self.state.update(phase='accept', plan={'batches': [{'title': 'one', 'checks': [['true']]}]},
                          review={'status': 'complete', 'findings': [finding]})
        self.real_verification()
        verdict = {'verdict': 'approved', 'reason': 'inspected', 'inspected': ['app.py'],
                   'correction': '', 'dismissed_findings': []}
        with patch.object(orc, 'strong_call', return_value=verdict):
            orc.advance(self.rundir, self.state, self.cfg)
        self.assertEqual(self.state['status'], 'blocked')
        self.assertFalse(self.state['accepted_batches'])

    def test_explorer_adapter_tracks_real_fake_process_and_blocks_duplicate_after_interruption(self):
        fake = self.root / 'opencode'
        fake.write_text('''#!/usr/bin/env python3
import json, sys, time
if '--version' in sys.argv:
    print('1.18.35'); sys.exit(0)
assert sys.argv[sys.argv.index('--variant')+1] == 'low'
assert sys.argv[sys.argv.index('--model')+1].startswith('opencode-go/')
if 'interrupt-me' in sys.argv[-1]: time.sleep(5)
report={'contract_version':2,'status':'complete','summary':'read','files':['app.py'],'tests':[], 'evidence':['app.py:1'], 'unknowns':[], 'blocker':''}
print(json.dumps({'type':'text','sessionID':'ses_fake','part':{'text':json.dumps(report)}}))
print(json.dumps({'type':'step_finish','sessionID':'ses_fake','part':{'reason':'stop'}}))
''')
        fake.chmod(0o755)
        self.state.update(explorer_policy='on_demand', status='running', phase='plan',
                          active_job={'id': 'parent-job', 'role': 'architect',
                                      'status': 'running'})
        args = SimpleNamespace(run='test-run00', task='inspect app',
                               parent_job='parent-job')
        with patch.object(orc, 'load', return_value=(self.rundir, self.state)), patch.object(orc, 'config', return_value=self.cfg), patch.dict(os.environ, {'PATH':str(self.root)+':'+os.environ['PATH']}), contextlib.redirect_stdout(io.StringIO()):
            orc.explore(args)
            tracker = self.rundir / 'explorations' / 'tracker'
            state = orc.read_json(tracker / 'state.json')
            self.assertEqual(state['completed_jobs'][-1]['session_id'], 'ses_fake')
            self.cfg['limits']['max_worker_seconds'] = 0.1
            args.task = 'interrupt-me'
            with self.assertRaises(TimeoutError):
                orc.explore(args)
            with self.assertRaisesRegex(RuntimeError, 'reconciliation'):
                orc.explore(args)
            orc.reconcile_explorer('test-run00')
            self.assertIsNone(orc.read_json(tracker / 'state.json')['active_job'])
