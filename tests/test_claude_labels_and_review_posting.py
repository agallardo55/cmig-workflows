"""Regression tests for claude-labels PR write permission and policy-safe review posting."""
import unittest

from test_contracts import ROOT, load


class ClaudeLabelsAndReviewPostingTests(unittest.TestCase):
    def setUp(self):
        self.pr_gates = load(ROOT / '.github/workflows/pr-gates.yml')
        self.caller = load(ROOT / 'templates/callers/pr-gates.yml')

    def test_claude_labels_has_pull_requests_write_and_caller_permits_it(self):
        perms = self.pr_gates['jobs']['claude-labels']['permissions']
        self.assertEqual(perms['contents'], 'read')
        self.assertEqual(perms['pull-requests'], 'write')
        self.assertEqual(perms['issues'], 'write')
        self.assertEqual(perms['actions'], 'write')

        caller_perms = self.caller['permissions']
        self.assertEqual(caller_perms['pull-requests'], 'write')
        self.assertEqual(caller_perms['issues'], 'write')

    def test_human_claude_review_steps_use_body_file_without_disabling_sandbox(self):
        targets = [
            ('review', 'claude', '${{ github.event.pull_request.number }}'),
            ('review', 'claude-api-fallback', '${{ github.event.pull_request.number }}'),
            ('claude-review-dispatch', 'claude', '${{ steps.pr.outputs.number }}'),
        ]
        for job_name, step_id, pr_expr in targets:
            with self.subTest(job=job_name, step=step_id):
                steps = self.pr_gates['jobs'][job_name]['steps']
                step = next(s for s in steps if s.get('id') == step_id)
                args = step['with']['claude_args']
                prompt = step['with']['prompt']
                review_file = f'.claude-review-{pr_expr}.md'
                review_cmd = f'gh pr review {pr_expr} --comment --body-file {review_file}'

                self.assertIn(f'Bash({review_cmd})', args)
                self.assertIn(f'Write({review_file})', args)
                self.assertIn(f'Edit({review_file})', args)
                self.assertNotIn('Bash(gh pr review * --comment *)', args)
                self.assertNotIn('"sandbox":{"enabled":false}', args)
                self.assertIn('Bash(gh pr review *--request-changes*)', args)
                self.assertIn('Bash(gh pr review *--approve*)', args)
                self.assertIn('Bash(gh pr merge:*)', args)
                self.assertIn(review_cmd, prompt)
                self.assertNotIn('--body "', prompt)


if __name__ == '__main__':
    unittest.main()
