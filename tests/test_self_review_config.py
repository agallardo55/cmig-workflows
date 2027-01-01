"""No network, credentials, model invocation or settings writes."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from test_contracts import load, ROOT


class ExplicitRepositoryConfiguration(unittest.TestCase):
    def setUp(self):
        self.workflow = load(ROOT / '.github/workflows/self-review.yml')
        self.job = self.workflow['jobs']['claude-review']
        self.steps = self.job['steps']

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

    def test_allowed_tools_and_permissions_lock_review_file_and_post_command(self):
        self.assertEqual(
            self.job['permissions'],
            {
                'contents': 'read',
                'pull-requests': 'write',
                'issues': 'read',
                'checks': 'read',
                'id-token': 'write',
            },
        )
        claude = next(s for s in self.steps if 'claude-code-action' in s.get('uses', ''))
        self.assertEqual(claude.get('id'), 'claude')
        args = claude['with']['claude_args']

        allowed_match = re.search(r'--allowedTools\s+"([^"]+)"', args)
        self.assertIsNotNone(allowed_match)
        allowed = [t.strip() for t in allowed_match.group(1).split(',') if t.strip()]

        pr_expr = '${{ steps.guard.outputs.number }}'
        review_file = f'.cmig-self-review-{pr_expr}.md'
        expected_allowed = [
            'Bash(gh pr diff:*)',
            'Bash(gh pr view:*)',
            'Bash(gh issue view:*)',
            f'Bash(gh pr review {pr_expr} --comment --body-file {review_file})',
            # Claude Code checks Write tool calls against Edit(path) rules, not Write(path);
            # single leading slash anchors strictly to workspace root.
            f'Edit(/{review_file})',
        ]
        self.assertEqual(allowed, expected_allowed)
        self.assertFalse(any(t.startswith('Write(') or t in {'Write', 'Edit', 'Bash'} for t in allowed))

        disallowed_match = re.search(r'--disallowedTools\s+"([^"]+)"', args)
        self.assertIsNotNone(disallowed_match)
        disallowed = {t.strip() for t in disallowed_match.group(1).split(',') if t.strip()}
        for required_deny in (
            'Bash(gh pr review *--approve*)',
            'Bash(gh pr review *--request-changes*)',
            'Bash(gh pr review * -a*)',
            'Bash(gh pr review * -r*)',
            'Bash(gh pr merge:*)',
        ):
            self.assertIn(required_deny, disallowed)

        prompt = claude['with']['prompt']
        post_cmd = f'gh pr review {pr_expr} --comment --body-file {review_file}'
        prompt_lines = [line.strip() for line in prompt.splitlines()]
        self.assertIn(post_cmd, prompt_lines)
        self.assertNotIn(f'{post_cmd}.', prompt)
        self.assertIn(review_file, prompt)

    def test_verdict_step_stays_strict_and_prints_only_safe_denial_diagnostics(self):
        verdict_step = self.steps[-1]
        self.assertEqual(verdict_step['name'], 'Require an exact-head verdict')
        self.assertEqual(verdict_step['env']['EXECUTION_FILE'], '${{ steps.claude.outputs.execution_file }}')
        run = verdict_step['run']
        self.assertIn("python3 -I - <<'PY'", run)
        script = run.split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]

        head = 'a' * 40
        other = 'b' * 40

        def run_verdict(mock_head, mock_verdict, exec_payload=None, pass_exec_file=True):
            with tempfile.TemporaryDirectory() as tmp:
                ws = Path(tmp)
                policy_dir = ws / '.review-policy' / 'scripts'
                policy_dir.mkdir(parents=True)
                (policy_dir / 'review_policy.py').write_text(
                    f"def snapshot(pr): return ({{'head': {{'sha': {mock_head!r}}}}}, [], [])\n"
                    f"def verdict(r, c, h): return {mock_verdict!r}\n",
                    encoding='utf-8',
                )
                exec_file = ''
                if pass_exec_file and exec_payload is not None:
                    ef = ws / 'claude-execution-output.json'
                    ef.write_text(json.dumps(exec_payload), encoding='utf-8')
                    exec_file = str(ef)
                env = {
                    'PATH': os.environ.get('PATH', ''),
                    'PR': '22',
                    'EXPECTED_HEAD': head,
                    'EXECUTION_FILE': exec_file,
                }
                return subprocess.run(
                    [sys.executable, '-I', '-'],
                    input=script,
                    cwd=ws,
                    env=env,
                    capture_output=True,
                    text=True,
                )

        # 1. Missing verdict with permission denials: must fail and log ONLY counts + tool names.
        sensitive_payload = [
            {'type': 'assistant', 'message': 'PROMPT_SECRET_CONTENT_DO_NOT_LEAK'},
            {
                'type': 'result',
                'subtype': 'success',
                'is_error': False,
                'result': 'FINAL_MODEL_TEXT_DO_NOT_LEAK',
                'permission_denials': [
                    {
                        'tool_name': 'Write',
                        'tool_use_id': 'tu_1',
                        'tool_input': {'file_path': '/x/.cmig-self-review-22.md', 'content': 'FILE_BODY_DO_NOT_LEAK'},
                    },
                    {
                        'tool_name': 'Write',
                        'tool_use_id': 'tu_2',
                        'tool_input': {'file_path': '/x/.cmig-self-review-22.md', 'content': 'TOKEN_VAL_DO_NOT_LEAK'},
                    },
                    {
                        'tool_name': 'Bash',
                        'tool_use_id': 'tu_3',
                        'tool_input': {'command': 'cat > .cmig-self-review-22.md <<EOF\nBASH_INPUT_DO_NOT_LEAK\nEOF'},
                    },
                ],
            },
        ]
        res = run_verdict(head, 'unknown', exec_payload=sensitive_payload)
        combined = res.stdout + res.stderr
        self.assertNotEqual(res.returncode, 0)
        self.assertIn('No final clean Claude verdict on the expected head; review remains blocking.', combined)
        self.assertIn('permission_denials=3 refused_tools=Bash(1),Write(2)', combined)
        for forbidden in (
            'PROMPT_SECRET_CONTENT_DO_NOT_LEAK',
            'FINAL_MODEL_TEXT_DO_NOT_LEAK',
            'FILE_BODY_DO_NOT_LEAK',
            'TOKEN_VAL_DO_NOT_LEAK',
            'BASH_INPUT_DO_NOT_LEAK',
        ):
            self.assertNotIn(forbidden, combined)

        # 2. Blocked verdict must still fail.
        res_blocked = run_verdict(head, 'blocked', exec_payload=[{'type': 'result', 'permission_denials': []}])
        self.assertNotEqual(res_blocked.returncode, 0)
        self.assertIn('permission_denials=0 refused_tools=none', res_blocked.stdout + res_blocked.stderr)

        # 3. Head mismatch even with clean verdict must still fail.
        res_moved = run_verdict(other, 'clean', pass_exec_file=False)
        self.assertNotEqual(res_moved.returncode, 0)
        self.assertIn('execution_file=none', res_moved.stdout + res_moved.stderr)

        # 4. Exact-head clean verdict passes with exit 0.
        res_clean = run_verdict(head, 'clean', exec_payload=sensitive_payload)
        self.assertEqual(res_clean.returncode, 0, res_clean.stdout + res_clean.stderr)
        self.assertEqual(res_clean.stdout + res_clean.stderr, '')
