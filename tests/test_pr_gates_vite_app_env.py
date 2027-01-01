"""Offline tests for optional vite_app_env input in pr-gates.yml ci build step."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest

from test_contracts import ROOT, load


class PrGatesViteAppEnvContractTests(unittest.TestCase):
    def setUp(self):
        self.pr_gates = load(ROOT / '.github/workflows/pr-gates.yml')
        self.caller = load(ROOT / 'templates/callers/pr-gates.yml')
        self.ci_steps = self.pr_gates['jobs']['ci']['steps']
        self.build_step = next(s for s in self.ci_steps if s.get('name') == 'Build')

    def test_workflow_call_declares_optional_vite_app_env_with_empty_default(self):
        inputs = self.pr_gates['on']['workflow_call']['inputs']
        self.assertIn('vite_app_env', inputs)
        spec = inputs['vite_app_env']
        self.assertEqual(spec['type'], 'string')
        self.assertIs(spec['required'], False)
        self.assertEqual(spec['default'], '')

    def test_default_caller_template_omits_vite_app_env(self):
        job = self.caller['jobs']['gates']
        self.assertNotIn('vite_app_env', job.get('with', {}))

    def test_vite_app_env_is_scoped_strictly_to_build_step_via_env_mapping(self):
        self.assertEqual(self.build_step['if'], "${{ env.CI_MODE == 'run' }}")
        self.assertEqual(self.build_step['env'], {'INPUT_VITE_APP_ENV': '${{ inputs.vite_app_env }}'})
        # Never interpolate inputs.* directly inside run: (prevents script injection).
        self.assertNotIn('${{', self.build_step['run'])

        # No other job or step in pr-gates.yml references vite_app_env or VITE_APP_ENV.
        for job_id, job in self.pr_gates['jobs'].items():
            for step in job.get('steps', []):
                if job_id == 'ci' and step is self.build_step:
                    continue
                rendered = str(step)
                self.assertNotIn('vite_app_env', rendered, f'unexpected vite_app_env in {job_id}')
                self.assertNotIn('VITE_APP_ENV', rendered, f'unexpected VITE_APP_ENV in {job_id}')

    def _run_build_step(self, input_value: str, npm_exit_code: int = 0) -> tuple[subprocess.CompletedProcess[str], dict]:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            capture_path = tmp_path / 'captured.json'
            npm_shim = tmp_path / 'npm'
            npm_shim.write_text(
                '#!/usr/bin/env python3\n'
                'import json, os, sys\n'
                f'with open({str(capture_path)!r}, "w", encoding="utf-8") as fh:\n'
                '    json.dump({\n'
                '        "argv": sys.argv[1:],\n'
                '        "has_vite_app_env": "VITE_APP_ENV" in os.environ,\n'
                '        "vite_app_env": os.environ.get("VITE_APP_ENV"),\n'
                '        "has_input_var": "INPUT_VITE_APP_ENV" in os.environ,\n'
                '    }, fh)\n'
                f'sys.exit({npm_exit_code})\n',
                encoding='utf-8',
            )
            npm_shim.chmod(npm_shim.stat().st_mode | stat.S_IXUSR)

            env = {
                'PATH': f"{tmp_path}:{os.environ.get('PATH', '/usr/bin:/bin')}",
                'INPUT_VITE_APP_ENV': input_value,
            }
            proc = subprocess.run(
                ['bash', '--noprofile', '--norc', '-eo', 'pipefail', '-c', self.build_step['run']],
                env=env,
                capture_output=True,
                text=True,
            )
            captured = json.loads(capture_path.read_text(encoding='utf-8'))
            return proc, captured

    def test_empty_input_leaves_vite_app_env_completely_unset(self):
        proc, captured = self._run_build_step('')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(captured['argv'], ['run', 'build'])
        self.assertFalse(captured['has_vite_app_env'])
        self.assertIsNone(captured['vite_app_env'])
        self.assertFalse(captured['has_input_var'])

    def test_non_empty_input_passes_vite_app_env_only_to_build(self):
        proc, captured = self._run_build_step('production')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(captured['argv'], ['run', 'build'])
        self.assertTrue(captured['has_vite_app_env'])
        self.assertEqual(captured['vite_app_env'], 'production')
        self.assertFalse(captured['has_input_var'])

    def test_shell_metacharacters_in_input_are_never_executed(self):
        payload = '$(echo injected); touch /tmp/should-not-exist'
        proc, captured = self._run_build_step(payload)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(captured['vite_app_env'], payload)
        self.assertFalse(captured['has_input_var'])

    def test_build_failure_propagates_nonzero_exit_code(self):
        proc, captured = self._run_build_step('production', npm_exit_code=1)
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(captured['vite_app_env'], 'production')


if __name__ == '__main__':
    unittest.main()
