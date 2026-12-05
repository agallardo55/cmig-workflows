"""No network, credentials, model invocation or settings writes."""
import os
import subprocess
import unittest
from test_contracts import load, ROOT


class ExplicitRepositoryConfiguration(unittest.TestCase):
    def setUp(self):
        self.steps = load(ROOT / '.github/workflows/self-review.yml')['jobs']['claude-review']['steps']

    def test_identifiers_use_variables_without_defaults(self):
        loader = next(s for s in self.steps if s.get('uses', '').startswith('Infisical/'))
        self.assertEqual(loader['with']['identity-id'], '${{ vars.INFISICAL_IDENTITY_ID }}')
        self.assertEqual(loader['with']['project-slug'], '${{ vars.INFISICAL_PROJECT_SLUG }}')

    def test_missing_variables_fail_before_loader_without_printing_values(self):
        guard = next(s for s in self.steps if s.get('name') == 'Require explicit Infisical repository variables')
        loader = next(s for s in self.steps if s.get('uses', '').startswith('Infisical/'))
        self.assertLess(self.steps.index(guard), self.steps.index(loader))
        self.assertEqual(guard['if'], "steps.guard.outputs.run == 'true'")
        for identity, project in [('', ''), ('fixture-identity', ''), ('', 'fixture-project')]:
            result = subprocess.run(['bash', '-c', guard['run']], capture_output=True, text=True,
                                    env={**os.environ, 'IDENTITY_ID': identity, 'PROJECT_SLUG': project})
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn('fixture-', result.stdout + result.stderr)
        result = subprocess.run(['bash', '-c', guard['run']], capture_output=True, text=True,
                                env={**os.environ, 'IDENTITY_ID': 'fixture-identity', 'PROJECT_SLUG': 'fixture-project'})
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout + result.stderr, '')
