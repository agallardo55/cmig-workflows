import hashlib
import json
from pathlib import Path
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[1]


class Injection(unittest.TestCase):
    def test_artifact_is_bound_to_canonical_release_and_digest(self):
        meta = json.loads((ROOT / 'standards-source.json').read_text())
        self.assertEqual(meta['canonical_repository'], 'agallardo55/cmig-engineering')
        self.assertEqual(meta['canonical_tag'], 'invariants-v1')
        self.assertEqual(meta['sha256'], hashlib.sha256((ROOT / 'INVARIANTS.md').read_bytes()).hexdigest())

    def test_each_sandbox_receives_only_verified_release_text_and_digest(self):
        workflow = yaml.safe_load((ROOT / '.github/workflows/codex-build.yml').read_text())
        for name in ('build', 'fix'):
            job = workflow['jobs'][name]
            steps = job['steps']
            checkout = next(s for s in steps if s.get('name') == 'Read the immutable public standards release')
            self.assertEqual(checkout['with']['repository'], 'agallardo55/cmig-workflows')
            self.assertEqual(checkout['with']['ref'], 'standards-v1')
            self.assertFalse(checkout['with']['persist-credentials'])
            verify = next(s for s in steps if s.get('name', '').startswith('Verify and stage pinned invariants'))
            self.assertIn('sha256sum -c -', verify['run'])
            self.assertIn('test ! -L', verify['run'])
            self.assertIn('builder.invariants_prompt()', verify['run'])
            self.assertLess(steps.index(verify), next(i for i,s in enumerate(steps) if 'Infisical' in s.get('name','')))
            agent = next(s for s in steps if s.get('name', '').startswith('Run Codex as an unprivileged'))
            self.assertIn('CMIG_INVARIANTS_FILE="$agent_home/builder/INVARIANTS.md"', agent['run'])
            self.assertIn('CMIG_INVARIANTS_SHA256="$CMIG_INVARIANTS_SHA256"', agent['run'])
            self.assertNotIn('CODEX_PR_TOKEN', agent.get('env', {}))
            self.assertEqual(job['env']['CMIG_INVARIANTS_SHA256'], json.loads((ROOT/'standards-source.json').read_text())['sha256'])


if __name__ == '__main__':
    unittest.main()
