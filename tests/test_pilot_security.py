"""Regression guards for trusted helper execution and credential fail-closed behavior."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from test_contracts import load, ROOT


class Security(unittest.TestCase):
    def setUp(self):
        self.workflow = load(ROOT / '.github/workflows/cmig-os-build.yml')

    def test_every_job_stages_before_helpers_actions_or_artifacts(self):
        for name, job in self.workflow['jobs'].items():
            with self.subTest(job=name):
                steps = job['steps']
                self.assertTrue(steps[0]['uses'].startswith('actions/checkout@'))
                stage = steps[1]
                self.assertEqual(stage['name'], 'Stage trusted helpers before any workspace execution')
                for helper in ('codex_build.py', 'codex_agent_sandbox.sh', 'pilot_invariants.py', 'codex_tooling_cap.py'):
                    self.assertIn(helper, stage['run'])
                self.assertIn('root -g root -m 0444', stage['run'])
                self.assertIn('test ! -L', stage['run'])
                self.assertIn('python3 -I - sandbox-check', stage['run'])
                for step in steps[2:]:
                    run = step.get('run', '')
                    self.assertNotRegex(run, r'(?:python3|bash) scripts/(?:codex|pilot_)')
                    for line in run.splitlines():
                        if 'python3 ' in line:
                            self.assertIn('python3 -I ', line)
                self.assertEqual(job['env']['GIT_CONFIG_COUNT'], '1')
                self.assertEqual(job['env']['GIT_CONFIG_KEY_0'], 'core.hooksPath')
                self.assertEqual(job['env']['GIT_CONFIG_VALUE_0'], '/dev/null')

    def test_rules_verified_inline_before_any_helper_consumption(self):
        steps = self.workflow['jobs']['build']['steps']
        verify = next(i for i,s in enumerate(steps) if s.get('name','').startswith('Verify pinned core rules'))
        prepare = next(i for i,s in enumerate(steps) if s.get('name','').startswith('Prepare issue'))
        inject = next(i for i,s in enumerate(steps) if s.get('name','').startswith('Inject verified'))
        self.assertLess(verify, prepare)
        self.assertLess(verify, inject)
        self.assertIn('sha256sum -c -', steps[verify]['run'])
        self.assertIn('test ! -L', steps[verify]['run'])
        self.assertIn('root -g root -m 0444', steps[verify]['run'])
        self.assertIn('$RUNNER_TEMP/trusted/INVARIANTS.md', steps[inject]['run'])

    def test_mutated_workspace_and_pythonpath_cannot_replace_staged_driver(self):
        # Exercise the actual isolated-python invocation shape with hostile cwd imports.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            trusted, workspace = base/'trusted', base/'workspace'
            trusted.mkdir()
            workspace.mkdir()
            driver = trusted/'codex_build.py'
            driver.write_text('import json; print(json.dumps({"trusted": True}))')
            (workspace/'codex_build.py').write_text('raise RuntimeError("workspace hijack")')
            (workspace/'json.py').write_text('raise RuntimeError("import hijack")')
            (workspace/'sitecustomize.py').write_text('raise RuntimeError("startup hijack")')
            result = subprocess.run([sys.executable, '-I', str(driver)], cwd=workspace,
                                    env=dict(os.environ, PYTHONPATH=str(workspace)),
                                    capture_output=True, text=True, check=True)
            self.assertEqual(result.stdout.strip(), '{"trusted": true}')
            self.assertEqual(result.stderr, '')

    def test_no_long_lived_credentials_loaded_or_copied_to_agent(self):
        build = self.workflow['jobs']['build']
        self.assertFalse(any(s.get('uses') == './.github/actions/infisical-secrets' for s in build['steps']))
        run = next(s for s in build['steps'] if s.get('name','').startswith('Run Codex as'))
        self.assertNotIn('install-auth', str(build))
        self.assertNotIn('$agent_home/.codex', run['run'])
        self.assertNotIn('codex-auth/auth.json', run['run'])
        self.assertEqual(run['run'].count('env -u OPENAI_API_KEY -u CODEX_API_KEY -u CODEX_AUTH_JSON'), 2)
        self.assertIn('python3 -I - agent', run['run'])
        self.assertIn('< "$RUNNER_TEMP/trusted/codex_build.py"', run['run'])

    def test_missing_broker_fails_before_inference_and_publisher_credentials(self):
        build = self.workflow['jobs']['build']
        gate = next(s for s in build['steps'] if s.get('id') == 'credentials')
        # Execute only the credential boundary guard; no credentials or network used.
        result = subprocess.run(['bash', '-c', gate['run']], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Credentialed inference is disabled', result.stdout)
        self.assertNotIn('ready=true', gate['run'])
        for step in build['steps']:
            if step.get('name','').startswith(('Run Codex as', 'Collect agent', 'Hand off')):
                self.assertIn("steps.credentials.outputs.ready == 'true'", step['if'])
        self.assertIn("needs.build.outputs.credential_boundary_ready == 'true'", self.workflow['jobs']['publish']['if'])


if __name__ == '__main__':
    unittest.main()
