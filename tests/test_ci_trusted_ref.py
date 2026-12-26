"""The ci job must run require_prior_ci.py from a trusted ref, not the PR checkout."""
import re
import unittest
from test_contracts import load, ROOT


class CiTrustedRef(unittest.TestCase):
    def setUp(self):
        self.workflow = load(ROOT / '.github/workflows/pr-gates.yml')
        self.ci = self.workflow['jobs']['ci']

    def test_require_prior_ci_runs_from_runner_temp(self):
        """require_prior_ci.py must run from $RUNNER_TEMP, not the working tree."""
        for step in self.ci['steps']:
            run = step.get('run', '')
            if 'require_prior_ci' not in run:
                continue
            self.assertIn('RUNNER_TEMP', run,
                          'require_prior_ci.py must be invoked from $RUNNER_TEMP')
            self.assertNotRegex(run, r'python3\s+scripts/require_prior_ci\.py',
                                'require_prior_ci.py must not run from the checkout')
            return
        self.fail('no step runs require_prior_ci.py')

    def test_trusted_checkout_before_pr_checkout(self):
        """A default-branch checkout must stage the script before the PR checkout."""
        steps = self.ci['steps']
        trusted_idx = None
        pr_idx = None
        for i, step in enumerate(steps):
            uses = step.get('uses', '')
            ref = step.get('with', {}).get('ref', '')
            if uses.startswith('actions/checkout@') and 'default_branch' in str(ref):
                trusted_idx = i
            elif uses.startswith('actions/checkout@') and not ref:
                pr_idx = i
        self.assertIsNotNone(trusted_idx,
                             'ci job must check out from the default branch')
        self.assertIsNotNone(pr_idx,
                             'ci job must check out the PR for tests')
        self.assertLess(trusted_idx, pr_idx,
                        'trusted checkout must come before the PR checkout')

    def test_fail_closed_when_script_missing(self):
        """The staging step must fail if require_prior_ci.py is absent."""
        for step in self.ci['steps']:
            run = step.get('run', '')
            if 'RUNNER_TEMP/require_prior_ci' in run and 'cp ' in run:
                self.assertIn('exit 1', run,
                              'staging step must exit 1 when the script is missing')
                return
        self.fail('no staging step found for require_prior_ci.py')


if __name__ == '__main__':
    unittest.main()
