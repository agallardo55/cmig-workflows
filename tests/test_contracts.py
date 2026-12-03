"""Offline interface checks; never executes an app, builder, merge or paid API."""
from pathlib import Path
import json
import re
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def load(path):
    data = yaml.safe_load(path.read_text())
    if True in data:
        data['on'] = data.pop(True)
    return data


class Contracts(unittest.TestCase):
    def test_only_explicit_reusable_entrypoints(self):
        for name in ('pr-gates', 'codex-build', 'auto-merge'):
            data = load(ROOT / f'.github/workflows/{name}.yml')
            self.assertEqual(set(data['on']), {'workflow_call'})
            self.assertTrue(data['jobs'])
            # Every secret is supplied by a caller, never a literal or default.
            for secret in data['on']['workflow_call']['secrets'].values():
                self.assertEqual(secret, {'required': False})

    def test_all_external_actions_are_commit_pinned(self):
        for file in (ROOT / '.github/workflows').glob('*.yml'):
            for job in load(file)['jobs'].values():
                for step in job.get('steps', []):
                    action = step.get('uses', '')
                    if action and not action.startswith('./'):
                        self.assertRegex(action, r'^[\w./-]+@[0-9a-f]{40}$')

    def test_callers_are_short_and_version_pinned(self):
        for file in (ROOT / 'templates/callers').glob('*.yml'):
            self.assertLessEqual(len(file.read_text().splitlines()), 15)
            job, = load(file)['jobs'].values()
            self.assertEqual(job['uses'], f'agallardo55/cmig-workflows/.github/workflows/{file.name}@v1')
            self.assertEqual(job['secrets'], 'inherit')

    def test_nested_merge_is_same_release_and_caller_policy(self):
        gates = load(ROOT / '.github/workflows/pr-gates.yml')
        merge = [j for j in gates['jobs'].values() if j.get('uses')]
        self.assertEqual(len(merge), 1)
        self.assertEqual(merge[0]['uses'], './.github/workflows/auto-merge.yml')
        auto = load(ROOT / '.github/workflows/auto-merge.yml')
        steps = auto['jobs']['reconcile']['steps']
        self.assertEqual(steps[0]['with']['ref'], '${{ github.event.repository.default_branch }}')
        self.assertFalse(steps[0]['with']['persist-credentials'])
        self.assertEqual(steps[-1]['run'], 'python3 .cmig-policy/scripts/run_policy.py merge scripts/full_speed_merge.py')

    def test_provenance_and_no_credentials_or_environment_files(self):
        records = json.loads((ROOT / 'provenance.json').read_text())
        self.assertEqual(set(records), {'pr-gates', 'codex-build', 'auto-merge'})
        for record in records.values():
            self.assertRegex(record['source_sha256'], r'^[a-f0-9]{64}$')
            self.assertRegex(record['commit'], r'^[a-f0-9]{40}$')
        for path in ROOT.rglob('*'):
            if '.git' in path.parts or '__pycache__' in path.parts or not path.is_file():
                continue
            self.assertNotIn(path.suffix, ('.pem', '.key', '.p12'))
            self.assertFalse(path.name == '.env' or path.name.startswith('.env.'))
            if path.suffix in ('.yml', '.json', '.md'):
                self.assertIsNone(re.search(r'(?:gh[pousr]_|github_pat_|sk-(?:proj-|ant-)?)[A-Za-z0-9_-]{20,}', path.read_text()), str(path))


if __name__ == '__main__':
    unittest.main()
