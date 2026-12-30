"""Contract and policy tests for waiting PENDING status and require_prior_ci wiring."""
import sys
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import run_policy
from test_contracts import ROOT, load

HEAD = 'a' * 40
BOT = {'login': 'claude[bot]', 'type': 'Bot'}


class GatePendingStatusWiringTests(unittest.TestCase):
    def setUp(self):
        self.pr_gates = load(ROOT / '.github/workflows/pr-gates.yml')
        self.caller = load(ROOT / 'templates/callers/pr-gates.yml')

    def test_gate_codex_has_statuses_write_outputs_and_opt_in_env(self):
        job = self.pr_gates['jobs']['gate-codex']
        self.assertEqual(job['permissions']['statuses'], 'write')
        self.assertEqual(self.caller['permissions']['statuses'], 'write')
        self.assertEqual(job['outputs']['gate_outcome'], '${{ steps.gate.outputs.gate_outcome }}')
        gate_step = job['steps'][-1]
        self.assertEqual(gate_step['id'], 'gate')
        self.assertEqual(gate_step['env']['GATE_PENDING_STATUS'], "${{ vars.GATE_PENDING_STATUS || 'false' }}")
        self.assertEqual(gate_step['env']['GATE_STATUS_CONTEXT'], "${{ vars.GATE_STATUS_CONTEXT || 'cmig/gate-codex' }}")

    def test_auto_merge_and_fix_route_never_run_on_waiting_outcome(self):
        auto_if = str(self.pr_gates['jobs']['auto-merge']['if'])
        self.assertIn("needs.gate-codex.result == 'success'", auto_if)
        self.assertIn("needs.gate-codex.outputs.gate_outcome != 'waiting'", auto_if)
        fix_if = str(self.pr_gates['jobs']['gate-fix-route']['if'])
        self.assertIn("needs.gate-codex.outputs.gate_outcome != 'waiting'", fix_if)

    def test_ci_skips_non_gate_labels_with_not_needed_name_and_wires_wait_envs(self):
        ci_job = self.pr_gates['jobs']['ci']
        self.assertIn("'ci (not needed)'", str(ci_job['name']))
        self.assertIn('approved-sensitive', str(ci_job['if']))
        # ci runs PR code in run mode and must never receive statuses: write or actions: write
        self.assertEqual(ci_job['permissions'], {'contents': 'read', 'checks': 'read', 'actions': 'read'})
        confirm_step = next(s for s in ci_job['steps'] if 'python3 -I' in str(s.get('run', '')))
        self.assertEqual(confirm_step['env']['PRIOR_CI_WAIT_SECONDS'], "${{ vars.PRIOR_CI_WAIT_SECONDS || '300' }}")
        self.assertEqual(confirm_step['env']['PRIOR_CI_CHECK_WORKFLOW_RUNS'], '1')
        self.assertEqual(confirm_step['env']['REQUIRED_CI_NAME'], "${{ vars.PRIOR_CI_NAME || 'ci' }}")

    def test_ci_regate_is_trusted_default_branch_only_and_retriggers_waiting_runs(self):
        job = self.pr_gates['jobs']['ci-regate']
        self.assertEqual(job['needs'], ['ci'])
        self.assertIn("needs.ci.result == 'success'", str(job['if']))
        self.assertEqual(job['permissions'], {'contents': 'read', 'checks': 'read', 'actions': 'write'})
        checkout = next(s for s in job['steps'] if str(s.get('uses', '')).startswith('actions/checkout@'))
        self.assertEqual(checkout['with']['ref'], '${{ github.event.repository.default_branch }}')
        self.assertFalse(checkout['with']['persist-credentials'])
        run_step = job['steps'][-1]
        self.assertIn('--rerun-waiting', run_step['run'])


class RunPolicyWaitingOutcomeTests(unittest.TestCase):
    def test_unknown_verdict_raises_waiting_while_blocked_raises_failed(self):
        class GateBlock(ValueError):
            def __init__(self, msg, outcome='failed', topic='other'):
                super().__init__(msg)
                self.outcome = outcome
                self.topic = topic

        caller = SimpleNamespace(check_claude=lambda *a: None, GateBlock=GateBlock)
        captured = []

        def fake_run_gate():
            # Unknown (no review yet) -> waiting/review_missing
            try:
                caller.check_claude([], [], HEAD)
            except GateBlock as exc:
                captured.append((exc.outcome, exc.topic))
            # Blocked (Changes requested.) -> failed/claude_changes
            blocked = [{
                'id': 1, 'user': BOT, 'state': 'COMMENTED', 'commit_id': HEAD,
                'submitted_at': '2026-12-30T01:00:00Z', 'body': 'Changes requested.',
            }]
            try:
                caller.check_claude(blocked, [], HEAD)
            except GateBlock as exc:
                captured.append((exc.outcome, exc.topic))

        caller.run_gate = fake_run_gate
        with patch('run_policy.load', return_value=caller), \
             patch('run_policy.fast_path_clearance', return_value=False), \
             patch.dict('os.environ', {'PR_NUMBER': '1'}), \
             patch.object(sys, 'argv', ['policy', 'gate', 'trusted.py']):
            run_policy.main()

        self.assertEqual(captured, [('waiting', 'review_missing'), ('failed', 'claude_changes')])

    def test_waiting_gate_block_propagates_nonzero_through_run_policy(self):
        class GateBlock(ValueError):
            def __init__(self, msg, outcome='failed', topic='other'):
                super().__init__(msg)
                self.outcome = outcome
                self.topic = topic

        caller = SimpleNamespace(check_claude=lambda *a: None, GateBlock=GateBlock)
        caller.run_gate = lambda: caller.check_claude([], [], HEAD)
        with patch('run_policy.load', return_value=caller), \
             patch('run_policy.fast_path_clearance', return_value=False), \
             patch.dict('os.environ', {'PR_NUMBER': '1'}), \
             patch.object(sys, 'argv', ['policy', 'gate', 'trusted.py']):
            with self.assertRaises(GateBlock) as caught:
                run_policy.main()
        self.assertEqual((caught.exception.outcome, caught.exception.topic), ('waiting', 'review_missing'))


if __name__ == '__main__':
    unittest.main()
