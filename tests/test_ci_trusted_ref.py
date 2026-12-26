"""The ci job must run require_prior_ci.py from a trusted ref, not the PR checkout."""
import re
import unittest
from test_contracts import load, ROOT


class CiTrustedRef(unittest.TestCase):
    def setUp(self):
        self.workflow = load(ROOT / '.github/workflows/pr-gates.yml')
        self.ci = self.workflow['jobs']['ci']
        self.steps = self.ci['steps']

    def _find_step(self, predicate):
        for i, step in enumerate(self.steps):
            if predicate(step):
                return i, step
        return None, None

    def test_execution_uses_runner_temp_with_isolated_python(self):
        """The execution step must use python3 -I $RUNNER_TEMP/..., never scripts/."""
        idx, step = self._find_step(
            lambda s: 'require_prior_ci' in s.get('run', '')
            and 'cp ' not in s.get('run', ''))
        self.assertIsNotNone(idx, 'no execution step runs require_prior_ci.py')
        run = step['run']
        self.assertRegex(run, r'python3\s+-I\s+.*RUNNER_TEMP.*require_prior_ci',
                         'must invoke with python3 -I from $RUNNER_TEMP')
        self.assertNotRegex(run, r'python3\s+scripts/require_prior_ci\.py',
                            'must not run from the checkout working tree')

    def test_no_pr_checkout_runs_in_confirm_mode(self):
        """In confirm mode, no checkout without a ref: must execute."""
        for step in self.steps:
            uses = step.get('uses', '')
            if not uses.startswith('actions/checkout@'):
                continue
            ref = step.get('with', {}).get('ref', '')
            if not ref:
                cond = step.get('if', '')
                self.assertIn('run', cond,
                              f'bare checkout (no ref) must be gated to run mode, '
                              f'got if: {cond!r}')

    def test_trusted_checkout_and_staging_before_any_pr_checkout(self):
        """Default-branch checkout and staging must both precede any bare checkout."""
        trusted_idx, _ = self._find_step(
            lambda s: s.get('uses', '').startswith('actions/checkout@')
            and 'default_branch' in str(s.get('with', {}).get('ref', '')))
        staging_idx, _ = self._find_step(
            lambda s: 'RUNNER_TEMP/require_prior_ci' in s.get('run', '')
            and 'cp ' in s.get('run', ''))
        pr_idx, _ = self._find_step(
            lambda s: s.get('uses', '').startswith('actions/checkout@')
            and not s.get('with', {}).get('ref', ''))
        self.assertIsNotNone(trusted_idx,
                             'ci job must check out from the default branch')
        self.assertIsNotNone(staging_idx,
                             'ci job must stage the script to $RUNNER_TEMP')
        self.assertLess(trusted_idx, staging_idx,
                        'trusted checkout must come before staging')
        if pr_idx is not None:
            self.assertLess(staging_idx, pr_idx,
                            'staging must come before the PR checkout')

    def test_fail_closed_when_script_missing(self):
        """The staging step must exit 1 if require_prior_ci.py is absent."""
        _, step = self._find_step(
            lambda s: 'RUNNER_TEMP/require_prior_ci' in s.get('run', '')
            and 'cp ' in s.get('run', ''))
        self.assertIsNotNone(step, 'no staging step found for require_prior_ci.py')
        self.assertIn('exit 1', step['run'],
                      'staging step must exit 1 when the script is missing')

    def test_sparse_checkout_cone_mode_disabled(self):
        """The trusted checkout must set sparse-checkout-cone-mode: false."""
        _, step = self._find_step(
            lambda s: s.get('uses', '').startswith('actions/checkout@')
            and 'default_branch' in str(s.get('with', {}).get('ref', '')))
        self.assertIsNotNone(step, 'no trusted checkout found')
        self.assertFalse(step['with'].get('sparse-checkout-cone-mode', True),
                         'sparse-checkout-cone-mode must be false')


if __name__ == '__main__':
    unittest.main()
