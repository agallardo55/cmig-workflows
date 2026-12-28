"""Tests for 3-step PR review failover, Codex-to-Claude builder failover, and reusable DB migration gates."""
import sys
import unittest
from pathlib import Path

from test_contracts import load, ROOT

sys.path.insert(0, str(ROOT / 'scripts'))
import review_policy as rp  # noqa: E402
import fallback_review as fr  # noqa: E402
import sql_migration_lint as sml  # noqa: E402

SHA = 'a' * 40
OTHER = 'b' * 40
ACTIONS_BOT = {'login': 'github-actions[bot]', 'type': 'Bot'}


class FallbackReviewPolicyTests(unittest.TestCase):
    def test_trusted_fallback_comment_clears_and_blocks_head(self):
        clean_comment = {
            'id': 1,
            'user': ACTIONS_BOT,
            'created_at': '2026-12-27T20:00:00Z',
            'body': (
                f'<!-- cmig-fallback-review provider=openai-codex head={SHA} -->\n'
                f'Reviewed commit: {SHA}\nNo changes are requested.'
            ),
        }
        self.assertEqual(rp.verdict([], [clean_comment], SHA), 'clean')

        block_comment = dict(
            clean_comment,
            id=2,
            created_at='2026-12-27T20:01:00Z',
            body=(
                f'<!-- cmig-fallback-review provider=openai-codex head={SHA} -->\n'
                f'Reviewed commit: {SHA}\nChanges requested.'
            ),
        )
        self.assertEqual(rp.verdict([], [clean_comment, block_comment], SHA), 'blocked')

    def test_spoofed_or_mismatched_fallback_never_clears(self):
        spoofed = {
            'id': 3,
            'user': {'login': 'someone', 'type': 'User'},
            'created_at': '2026-12-27T20:00:00Z',
            'body': (
                f'<!-- cmig-fallback-review provider=openai-codex head={SHA} -->\n'
                f'Reviewed commit: {SHA}\nNo changes are requested.'
            ),
        }
        self.assertEqual(rp.verdict([], [spoofed], SHA), 'unknown')

        mismatched = dict(
            spoofed,
            user=ACTIONS_BOT,
            body=(
                f'<!-- cmig-fallback-review provider=openai-codex head={OTHER} -->\n'
                f'Reviewed commit: {SHA}\nNo changes are requested.'
            ),
        )
        self.assertEqual(rp.verdict([], [mismatched], SHA), 'unknown')


class PrGatesFailoverWiringTests(unittest.TestCase):
    def test_pr_gates_has_three_tier_review_failover(self):
        wf = load(ROOT / '.github/workflows/pr-gates.yml')
        review = wf['jobs']['review']
        self.assertEqual(review['permissions']['issues'], 'write')
        steps = {s.get('id'): s for s in review['steps'] if s.get('id')}
        ids = [s.get('id') for s in review['steps'] if s.get('id')]
        for required_id in (
            'claude',
            'claude-bot',
            'check-primary-review',
            'anthropic-fallback-key',
            'claude-api-fallback',
            'claude-bot-api-fallback',
            'check-secondary-review',
            'openai-fallback-key',
            'openai-fallback-review',
            'require-review-posted',
        ):
            self.assertIn(required_id, steps)
        self.assertTrue(steps['claude']['continue-on-error'])
        self.assertTrue(steps['claude-bot']['continue-on-error'])
        self.assertLess(ids.index('claude'), ids.index('check-primary-review'))
        self.assertLess(ids.index('check-primary-review'), ids.index('anthropic-fallback-key'))
        self.assertLess(ids.index('anthropic-fallback-key'), ids.index('claude-api-fallback'))
        self.assertLess(ids.index('claude-api-fallback'), ids.index('check-secondary-review'))
        self.assertLess(ids.index('check-secondary-review'), ids.index('openai-fallback-key'))
        self.assertLess(ids.index('openai-fallback-key'), ids.index('openai-fallback-review'))
        self.assertLess(ids.index('openai-fallback-review'), ids.index('require-review-posted'))
        self.assertIn('fallback_review.py', steps['openai-fallback-review']['run'])


class ReusableDbMigrationGatesTests(unittest.TestCase):
    def test_supabase_migration_gate_workflow_contract(self):
        wf = load(ROOT / '.github/workflows/db-migrations-supabase.yml')
        self.assertEqual(set(wf['on']), {'workflow_call'})
        steps = wf['jobs']['supabase-migrations']['steps']
        text = '\n'.join(str(s.get('run', '')) for s in steps)
        self.assertIn('sql_migration_lint.py', text)
        self.assertIn('supabase start -x', text)
        self.assertIn('supabase db reset --local', text)
        self.assertIn('supabase stop --no-backup', text)
        self.assertIn('.down.sql', text)

    def test_d1_migration_gate_workflow_contract(self):
        wf = load(ROOT / '.github/workflows/db-migrations-d1.yml')
        self.assertEqual(set(wf['on']), {'workflow_call'})
        steps = wf['jobs']['d1-migrations']['steps']
        text = '\n'.join(str(s.get('run', '')) for s in steps)
        self.assertIn('sql_migration_lint.py', text)
        self.assertIn('wrangler d1 migrations apply', text)
        self.assertIn('--local', text)
        self.assertIn('.down.sql', text)
        self.assertNotIn('supabase', text)

    def test_bundled_sql_linter_and_fallback_review_smoke(self):
        res = sml.lint_sql('CREATE TABLE t (id int);\nALTER TABLE t ENABLE ROW LEVEL SECURITY;', engine='supabase')
        self.assertTrue(res['ok'])
        parsed = fr.parse_verdict_json('{"plain_english":"ok","blocking_issues":[],"follow_ups":[],"verdict":"clean"}')
        self.assertEqual(parsed['verdict'], 'clean')


if __name__ == '__main__':
    unittest.main()
