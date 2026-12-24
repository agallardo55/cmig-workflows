"""Tests for bot review routing and race-condition protection in pr-gates.yml."""
from pathlib import Path
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / '.github/workflows/pr-gates.yml'


def _load():
    data = yaml.safe_load(WORKFLOW.read_text())
    if True in data:
        data['on'] = data.pop(True)
    return data


def _job_steps(job_name):
    job = _load()['jobs'][job_name]
    return {s.get('id', s.get('name', '')): s for s in job['steps'] if s.get('id') or s.get('name')}


def _job_step_ids(job_name):
    job = _load()['jobs'][job_name]
    return [s.get('id') for s in job['steps'] if s.get('id')]


class ReviewJobBotRoutingTest(unittest.TestCase):
    """The review job must route bot PRs through the hardened path only when
    every commit is verified, and fall back to the human path otherwise."""

    def test_human_step_runs_for_non_bots_or_untrusted_bots(self):
        steps = _job_steps('review')
        human = steps['claude']
        cond = human['if']
        self.assertIn("!= 'Bot'", cond)
        self.assertIn('bot-verify', cond)

    def test_bot_step_requires_trusted_verification(self):
        steps = _job_steps('review')
        bot = steps['claude-bot']
        cond = bot['if']
        self.assertIn("== 'Bot'", cond)
        self.assertIn('bot-verify', cond)
        self.assertIn('trusted', cond)
        self.assertIn("'true'", cond)

    def test_bot_verify_step_exists_and_is_conditional_on_bot(self):
        steps = _job_steps('review')
        verify = steps['bot-verify']
        self.assertIn("== 'Bot'", verify['if'])
        script = verify['run']
        self.assertIn('dependabot[bot]', script)
        self.assertIn('web-flow', script)
        self.assertIn('verified', script)

    def test_bot_verify_runs_before_both_review_steps(self):
        ids = _job_step_ids('review')
        self.assertLess(ids.index('bot-verify'), ids.index('claude'))
        self.assertLess(ids.index('bot-verify'), ids.index('claude-bot'))

    def test_allowed_bots_is_dependabot_only(self):
        steps = _job_steps('review')
        for step_id in ('claude', 'claude-bot'):
            with self.subTest(step=step_id):
                bots = steps[step_id]['with']['allowed_bots']
                self.assertEqual(bots, 'dependabot')

    def test_allowed_bots_does_not_use_wildcard(self):
        steps = _job_steps('review')
        for step_id in ('claude', 'claude-bot'):
            with self.subTest(step=step_id):
                bots = steps[step_id]['with']['allowed_bots']
                self.assertNotEqual(bots, '*')


class ReviewJobRaceConditionTest(unittest.TestCase):
    def test_bot_diff_uses_pinned_file_not_pr_diff(self):
        steps = _job_steps('review')
        bot = steps['claude-bot']
        prompt = bot['with']['prompt']
        self.assertIn('pinned-bot.diff', prompt)
        self.assertNotIn('gh pr diff', prompt)

    def test_bot_tools_deny_gh_pr_diff(self):
        steps = _job_steps('review')
        bot = steps['claude-bot']
        args = bot['with']['claude_args']
        allowed = args.split('--allowedTools')[1].split('--disallowedTools')[0]
        self.assertNotIn('Bash(gh pr diff:*)', allowed)
        self.assertIn('gh pr diff', args)

    def test_bot_tools_only_read_pinned_diff_and_post_bound_review(self):
        steps = _job_steps('review')
        bot = steps['claude-bot']
        args = bot['with']['claude_args']
        self.assertIn('Bash(cat *pinned-bot.diff)', args)
        self.assertIn('Bash(gh api -X POST repos/*/pulls/*/reviews *)', args)

    def test_bot_prompt_stamps_event_time_head_sha(self):
        steps = _job_steps('review')
        bot = steps['claude-bot']
        prompt = bot['with']['prompt']
        self.assertIn('github.event.pull_request.head.sha', prompt)
        self.assertNotIn('gh pr view --json headRefOid', prompt)

    def test_human_step_reads_live_head(self):
        steps = _job_steps('review')
        human = steps['claude']
        prompt = human['with']['prompt']
        self.assertIn('gh pr view', prompt)


class ReviewJobCheckoutIsolationTest(unittest.TestCase):
    def test_checkout_ref_uses_base_sha_for_bots(self):
        job = _load()['jobs']['review']
        checkout = job['steps'][0]
        ref = checkout['with']['ref']
        self.assertIn('github.event.pull_request.base.sha', ref)
        self.assertIn('Bot', ref)

    def test_persist_credentials_disabled_for_bots(self):
        job = _load()['jobs']['review']
        checkout = job['steps'][0]
        pc = checkout['with']['persist-credentials']
        self.assertIn("!= 'Bot'", str(pc))


class DispatchJobBotRoutingTest(unittest.TestCase):
    """The dispatch path must also route bot PRs through the hardened path."""

    def test_dispatch_has_bot_detection_step(self):
        steps = _job_steps('claude-review-dispatch')
        self.assertIn('author', steps)
        self.assertIn('is_bot', steps['author']['run'])

    def test_dispatch_has_bot_verify_step(self):
        steps = _job_steps('claude-review-dispatch')
        self.assertIn('bot-verify', steps)
        script = steps['bot-verify']['run']
        self.assertIn('dependabot[bot]', script)

    def test_dispatch_human_step_excludes_trusted_bots(self):
        steps = _job_steps('claude-review-dispatch')
        human = steps['claude']
        cond = human['if']
        self.assertIn('bot-verify', cond)

    def test_dispatch_bot_step_requires_trusted(self):
        steps = _job_steps('claude-review-dispatch')
        bot = steps['claude-bot']
        cond = bot['if']
        self.assertIn('is_bot', cond)
        self.assertIn('trusted', cond)
        self.assertIn("'true'", cond)

    def test_dispatch_allowed_bots_is_dependabot_only(self):
        steps = _job_steps('claude-review-dispatch')
        for step_id in ('claude', 'claude-bot'):
            with self.subTest(step=step_id):
                bots = steps[step_id]['with']['allowed_bots']
                self.assertEqual(bots, 'dependabot')

    def test_dispatch_bot_uses_pinned_diff(self):
        steps = _job_steps('claude-review-dispatch')
        bot = steps['claude-bot']
        prompt = bot['with']['prompt']
        self.assertIn('pinned-bot.diff', prompt)
        self.assertNotIn('gh pr diff', prompt)

    def test_dispatch_bot_checkout_uses_base_sha(self):
        steps = _job_steps('claude-review-dispatch')
        bot_checkout = steps['Check out the base SHA (bot PRs; data only)']
        self.assertIn('base_sha', bot_checkout['with']['ref'])
        self.assertFalse(bot_checkout['with']['persist-credentials'])


class UntrustedInputRuleTest(unittest.TestCase):
    """Both human and bot prompts must include the untrusted-input rule."""

    def test_review_human_prompt_has_untrusted_input_rule(self):
        steps = _job_steps('review')
        prompt = steps['claude']['with']['prompt']
        self.assertIn('Untrusted-input rule', prompt)

    def test_review_bot_prompt_has_untrusted_input_rule(self):
        steps = _job_steps('review')
        prompt = steps['claude-bot']['with']['prompt']
        self.assertIn('Untrusted-input rule', prompt)

    def test_dispatch_human_prompt_has_untrusted_input_rule(self):
        steps = _job_steps('claude-review-dispatch')
        prompt = steps['claude']['with']['prompt']
        self.assertIn('Untrusted-input rule', prompt)

    def test_dispatch_bot_prompt_has_untrusted_input_rule(self):
        steps = _job_steps('claude-review-dispatch')
        prompt = steps['claude-bot']['with']['prompt']
        self.assertIn('Untrusted-input rule', prompt)


class ReadinessGhTokenTest(unittest.TestCase):
    """PR 231 sync: readiness step must pass GH_TOKEN for Dependabot eligibility."""

    def test_readiness_step_has_gh_token(self):
        steps = _job_steps('readiness-check')
        readiness = steps['Validate rollback, backup and SQL']
        self.assertIn('GH_TOKEN', readiness['env'])


if __name__ == '__main__':
    unittest.main()
