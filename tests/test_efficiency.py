"""Offline regression cases: no Actions, model, merge, or paid API calls."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from review_policy import verdict, events
from run_policy import dependency_fast_path, dependency_clearance
import run_policy
import review_policy
import tempfile
import json
import hashlib
from test_contracts import load, ROOT

HEAD = 'a' * 40
BOT = {'login': 'claude[bot]', 'type': 'Bot'}


def review(state, body, seq=1, head=HEAD):
    return {'id': seq, 'user': BOT, 'state': state, 'body': body,
            'commit_id': head, 'submitted_at': f'2026-12-03T20:00:{seq:02d}Z'}


class VerdictTests(unittest.TestCase):
    def test_equal_second_ties_choose_stricter_not_unrelated_ids(self):
        clean = review('COMMENTED', 'No changes are requested.', 99)
        clean['submitted_at'] = '2026-12-03T20:00:00Z'
        for state, body, expected in [('CHANGES_REQUESTED', '', 'blocked'),
                                      ('DISMISSED', '', 'unknown')]:
            strict = review(state, body, 1)
            strict['submitted_at'] = clean['submitted_at']
            self.assertEqual(verdict([clean, strict], [], HEAD), expected)
            comment = dict(strict, created_at=strict['submitted_at'],
                           body=f'Reviewed commit: {HEAD}\nChanges requested.')
            comment.pop('commit_id')
            comment.pop('state')
            self.assertEqual(verdict([clean], [comment], HEAD), 'blocked')

    def test_legacy_clean_suffix_and_formal_approval_are_explicitly_supported(self):
        self.assertEqual(verdict([review('COMMENTED', 'No changes are requested. This is fine to merge.')], [], HEAD), 'clean')
        self.assertEqual(verdict([review('APPROVED', '')], [], HEAD), 'clean')

    def test_guard_retries_blocked_dismissed_and_unknown_same_head(self):
        for state, body, run in [('CHANGES_REQUESTED', '', 'true'), ('DISMISSED', '', 'true'),
                                 ('COMMENTED', 'Incomplete.', 'true'),
                                 ('COMMENTED', 'No changes are requested.', 'false')]:
            with tempfile.TemporaryDirectory() as tmp, \
                 patch.dict('os.environ', {'PR': '2', 'WANT_SHA': HEAD, 'RESOLVE_PR': '0',
                                           'GITHUB_OUTPUT': str(Path(tmp) / 'out')}), \
                 patch('review_policy.snapshot', return_value=({'head': {'sha': HEAD}}, [review(state, body)], [])), \
                 patch('run_policy.dependency_clearance', return_value=False):
                review_policy.main()
                self.assertIn(f'run={run}\n', (Path(tmp) / 'out').read_text())

    def test_review_guard_rejects_head_race_before_model(self):
        pr = {'head': {'sha': HEAD}}
        with patch.dict('os.environ', {'PR': '2', 'WANT_SHA': 'b' * 40}), \
             patch('review_policy.snapshot', return_value=(pr, [], [])):
            with self.assertRaisesRegex(ValueError, 'head moved'):
                review_policy.main()

    def test_final_comment_supersedes_same_head_changes(self):
        rows = [review('CHANGES_REQUESTED', '', 1),
                review('COMMENTED', 'No changes are requested.', 2)]
        self.assertEqual(verdict(rows, [], HEAD), 'clean')
        self.assertEqual(verdict(list(reversed(rows)), [], HEAD), 'clean')

    def test_later_block_dismissal_or_ambiguity_fails_closed(self):
        clean = review('COMMENTED', 'No changes are requested.')
        for state, body, expected in [('CHANGES_REQUESTED', '', 'blocked'),
                                     ('DISMISSED', 'No changes are requested.', 'unknown'),
                                     ('COMMENTED', 'Perhaps fine.', 'unknown'),
                                     ('COMMENTED', 'No changes are requested.\nChanges requested.', 'unknown')]:
            self.assertEqual(verdict([clean, review(state, body, 2)], [], HEAD), expected)

    def test_old_head_and_spoofed_user_cannot_clear(self):
        old = review('COMMENTED', 'No changes are requested.', head='b' * 40)
        fake = review('APPROVED', '')
        fake['user'] = {'login': 'claude[bot]', 'type': 'User'}
        self.assertEqual(verdict([old, fake], [], HEAD), 'unknown')

    def test_fallback_comment_requires_unique_matching_head(self):
        comment = {'id': 9, 'user': BOT, 'body': f'Reviewed commit: {HEAD}\nNo changes are requested.',
                   'created_at': '2026-12-03T20:01:00Z'}
        self.assertEqual(verdict([], [comment], HEAD), 'clean')
        comment['body'] += f'\nReviewed commit: {HEAD}'
        self.assertEqual(verdict([], [comment], HEAD), 'unknown')

    def test_formal_block_never_cleared_by_clean_text(self):
        self.assertEqual(verdict([review('CHANGES_REQUESTED', 'No changes are requested.')], [], HEAD), 'blocked')


class DependencyTests(unittest.TestCase):
    def setUp(self):
        self.pr = {'head': {'sha': HEAD, 'ref': 'dependabot/npm_and_yarn/x-1.2.3'},
                   'user': {'login': 'dependabot[bot]'}, 'changed_files': 2, 'commits': 1}
        self.files = [{'filename': 'package.json'}, {'filename': 'package-lock.json'}]
        self.commits = [{'author': {'login': 'dependabot[bot]'}, 'committer': {'login': 'web-flow'},
                         'commit': {'verification': {'verified': True},
                                    'message': 'update-type: version-update:semver-patch'}}]
        self.checks = [{'id': 1, 'name': 'ci', 'head_sha': HEAD, 'app': {'slug': 'github-actions'},
                        'status': 'completed', 'conclusion': 'success'}]

    def eligible(self):
        return dependency_fast_path(self.pr, self.files, self.commits, self.checks)

    def test_patch_minor_only_after_green_exact_head_ci(self):
        self.assertTrue(self.eligible())
        self.commits[0]['commit']['message'] = 'update-type: version-update:semver-minor'
        self.assertTrue(self.eligible())

    def test_major_unknown_unsigned_extra_commit_and_source_block(self):
        for key, value in [('message', 'update-type: version-update:semver-major'), ('message', '')]:
            saved = deepcopy(self.commits)
            self.commits[0]['commit'][key] = value
            self.assertFalse(self.eligible())
            self.commits = saved
        self.commits[0]['commit']['verification']['verified'] = False
        self.assertFalse(self.eligible())
        self.commits[0]['commit']['verification']['verified'] = True
        self.pr['commits'] = 2
        self.assertFalse(self.eligible())
        self.pr['commits'] = 1
        self.files[0]['filename'] = 'src/index.js'
        self.assertFalse(self.eligible())

    def test_pending_wrong_head_or_failing_newer_ci_blocks(self):
        for key, value in [('conclusion', None), ('head_sha', 'b' * 40), ('app', {'slug': 'other'})]:
            saved = deepcopy(self.checks)
            self.checks[0][key] = value
            self.assertFalse(self.eligible())
            self.checks = saved
        self.checks.append(dict(self.checks[0], id=2, conclusion='failure'))
        self.assertFalse(self.eligible())

    def test_existing_ambiguous_or_blocking_review_never_fast_paths(self):
        for r in [review('COMMENTED', 'Maybe.'), review('CHANGES_REQUESTED', '')]:
            with patch('run_policy.snapshot', return_value=(self.pr, [r], [])):
                self.assertFalse(dependency_clearance(2, HEAD))


class WiringTests(unittest.TestCase):
    def test_duplicate_guard_precedes_credentials_and_model(self):
        steps = load(ROOT / '.github/workflows/pr-gates.yml')['jobs']['review']['steps']
        guard = next(i for i, s in enumerate(steps) if s.get('id') == 'review_policy')
        for step in steps[guard + 1:]:
            self.assertIn("steps.review_policy.outputs.run == 'true'", step['if'])
        self.assertIn('bubblewrap socat', str(steps))

    def test_fix_round_is_one_and_tooling_limit_two(self):
        jobs = load(ROOT / '.github/workflows/codex-build.yml')['jobs']
        caps = [s['env']['CODEX_MAX_FIX_ROUNDS'] for s in jobs['fix']['steps']
                if 'CODEX_MAX_FIX_ROUNDS' in s.get('env', {})]
        self.assertEqual(caps, ['1', '1'])
        cap = next(s for s in jobs['build']['steps'] if 'Cap repeated tooling' in s.get('name', ''))
        self.assertEqual(cap['env']['CODEX_TOOLING_FAILURE_LIMIT'], '2')

    def test_no_duplicate_check_suite_trigger(self):
        for file in (ROOT / 'templates/callers').glob('*.yml'):
            self.assertNotIn('check_suite', load(file)['on'])

    def test_shared_policy_is_release_pinned(self):
        manifest = json.loads((ROOT / 'policy-source.json').read_text())
        for name, digest in manifest['sha256'].items():
            self.assertEqual(hashlib.sha256((ROOT / 'scripts' / name).read_bytes()).hexdigest(), digest)
        for name in ('pr-gates', 'auto-merge', 'self-review'):
            data = load(ROOT / f'.github/workflows/{name}.yml')
            policies = [s for j in data['jobs'].values() for s in j.get('steps', [])
                        if s.get('with', {}).get('repository') == 'agallardo55/cmig-workflows']
            self.assertTrue(policies)
            for step in policies:
                self.assertRegex(step['with']['ref'], r'^[a-f0-9]{40}$')
                self.assertEqual(step['with']['ref'], manifest['commit'])
                self.assertFalse(step['with']['persist-credentials'])
            self.assertEqual(len({s['with']['ref'] for s in policies}), 1)

    def test_own_pr_review_uses_only_base_and_pinned_policy(self):
        workflow = load(ROOT / '.github/workflows/self-review.yml')
        self.assertNotIn('pull_request_target', workflow['on'])
        self.assertIn('ready_for_review', workflow['on']['pull_request']['types'])
        self.assertIn('workflow_dispatch', workflow['on'])
        job = workflow['jobs']['claude-review']
        self.assertNotIn('write', (job['permissions'].get('contents'), job['permissions'].get('issues')))
        for step in job['steps']:
            if step.get('uses', '').startswith('actions/checkout@'):
                self.assertNotIn('pull_request.head', step['with']['ref'])
        self.assertIn('No final clean Claude verdict', str(job['steps'][-1]))


class AdapterTests(unittest.TestCase):
    def test_gate_uses_final_review_but_retains_owner_stop(self):
        class Block(RuntimeError):
            pass
        caller = SimpleNamespace(check_claude=lambda *args: None, check_labels=lambda *args: None, GateBlock=Block)
        reviews = [review('CHANGES_REQUESTED', ''),
                   review('COMMENTED', 'No changes are requested.', 2)]
        def gate():
            caller.check_claude(reviews, [], HEAD)
            raise Block('Owner stop remains')
        caller.run_gate = gate
        with patch('run_policy.load', return_value=caller), \
             patch.object(sys, 'argv', ['policy', 'gate', 'trusted.py']):
            with self.assertRaisesRegex(Block, 'Owner stop remains'):
                run_policy.main()

    def test_merge_keeps_controller_and_lane_restrictions(self):
        caller = SimpleNamespace(verdict=lambda *args: 'blocked')
        seen = []
        def merge():
            seen.append(caller.verdict([review('COMMENTED', 'No changes are requested.')], [], HEAD))
            seen.append('existing controller checks lane and CI')
        caller.main = merge
        with patch('run_policy.load', return_value=caller), \
             patch.object(sys, 'argv', ['policy', 'merge', 'trusted.py']):
            run_policy.main()
        self.assertEqual(seen, ['clean', 'existing controller checks lane and CI'])

    def test_label_reconcile_does_not_dispatch_another_fix(self):
        seen = []
        caller = SimpleNamespace(reconcile=lambda number: seen.append(number))
        with patch('run_policy.load', return_value=caller), \
             patch.object(sys, 'argv', ['policy', 'labels', 'trusted.py']), \
             patch.dict('os.environ', {'PR': '2'}):
            run_policy.main()
        self.assertEqual(seen, [2])

    def test_unsupported_helper_fails_closed(self):
        with patch('run_policy.load', return_value=SimpleNamespace()), \
             patch.object(sys, 'argv', ['policy', 'gate', 'trusted.py']):
            with self.assertRaisesRegex(ValueError, 'Unsupported'):
                run_policy.main()

    def test_owner_stop_checker_is_not_overridden(self):
        def stop(pr):
            raise RuntimeError('owner stop')
        caller = SimpleNamespace(check_claude=lambda *args: None, check_labels=stop)
        caller.run_gate = lambda: caller.check_labels({'labels': [{'name': 'needs:adam'}]})
        with patch('run_policy.load', return_value=caller), \
             patch.object(sys, 'argv', ['policy', 'gate', 'trusted.py']):
            with self.assertRaisesRegex(RuntimeError, 'owner stop'):
                run_policy.main()
        self.assertIs(caller.check_labels, stop)

    def test_blocked_labels_route_through_trusted_one_round_planner(self):
        pr = {'head': {'sha': HEAD, 'ref': 'codex/issue-2', 'repo': {'full_name': 'o/r'}}}
        blocked = [review('CHANGES_REQUESTED', '')]
        planner = SimpleNamespace(gather=lambda *args: (pr, [], blocked, [], []),
                                  fix_plan=lambda *args, cap: {'action': 'fix' if cap == 1 else 'skip'})
        with patch.dict('os.environ', {'REPO': 'o/r'}), \
             patch('run_policy.snapshot', return_value=(pr, blocked, [])), \
             patch('run_policy.load', return_value=planner), \
             patch('run_policy.read', return_value=[{'default_branch': 'main'}]), \
             patch('run_policy.subprocess.run') as dispatch:
            self.assertTrue(run_policy.dispatch_fix('scripts/claude_verdict.py', 2))
            dispatch.assert_called_once()
            self.assertIn('fix_pr=2', dispatch.call_args.args[0])
            planner.fix_plan = lambda *args, cap: {'action': 'cap'}
            self.assertFalse(run_policy.dispatch_fix('scripts/claude_verdict.py', 2))
            self.assertEqual(dispatch.call_count, 1)


class OvernightCapsAndFastPathTests(unittest.TestCase):
    def test_round_cap_stops_after_two_distinct_blocked_heads(self):
        head1 = '1' * 40
        head2 = '2' * 40
        head3 = '3' * 40
        reviews = [
            review('COMMENTED', 'Changes requested.', seq=1, head=head1),
            review('COMMENTED', 'Changes requested.', seq=2, head=head2),
        ]
        with tempfile.TemporaryDirectory() as tmp, \
             patch.dict('os.environ', {'PR': '7', 'WANT_SHA': head3, 'RESOLVE_PR': '0',
                                       'CLAUDE_MAX_REVIEW_ROUNDS': '2',
                                       'GITHUB_OUTPUT': str(Path(tmp) / 'out')}), \
             patch('review_policy.snapshot', return_value=({'head': {'sha': head3}}, reviews, [])):
            review_policy.main()
            out = (Path(tmp) / 'out').read_text()
            self.assertIn('run=false\n', out)
            self.assertIn('round_cap_reached=true\n', out)

    def test_dependency_fast_path_respects_codex_required_ci_env(self):
        pr = {'head': {'sha': HEAD, 'ref': 'dependabot/npm_and_yarn/x-1.2.3'},
              'user': {'login': 'dependabot[bot]'}, 'changed_files': 2, 'commits': 1}
        files = [{'filename': 'package.json'}, {'filename': 'package-lock.json'}]
        commits = [{'author': {'login': 'dependabot[bot]'}, 'committer': {'login': 'web-flow'},
                    'commit': {'verification': {'verified': True},
                               'message': 'update-type: version-update:semver-patch'}}]
        checks = [{'id': 1, 'name': 'build', 'head_sha': HEAD, 'app': {'slug': 'github-actions'},
                   'status': 'completed', 'conclusion': 'success'}]
        with patch.dict('os.environ', {'CODEX_REQUIRED_CI': 'build'}):
            self.assertTrue(dependency_fast_path(pr, files, commits, checks))
        with patch.dict('os.environ', {'CODEX_REQUIRED_CI': 'build,lint'}):
            self.assertFalse(dependency_fast_path(pr, files, commits, checks))

    def test_zero_risk_fast_path_allows_docs_tests_archive_and_blocks_sensitive(self):
        pr = {'head': {'sha': HEAD}, 'draft': False, 'changed_files': 2}
        checks = [{'id': 1, 'name': 'ci', 'head_sha': HEAD, 'app': {'slug': 'github-actions'},
                   'status': 'completed', 'conclusion': 'success'}]
        safe = [{'filename': 'docs/guide.md'}, {'filename': 'tests/test_app.py'}]
        self.assertTrue(run_policy.zero_risk_fast_path(pr, safe, checks))
        archive = [{'filename': '_archive/old.js'}, {'filename': 'README.md'}]
        self.assertTrue(run_policy.zero_risk_fast_path(pr, archive, checks))
        for bad in (
            [{'filename': 'INVARIANTS.md'}, {'filename': 'README.md'}],
            [{'filename': 'AGENTS.md'}, {'filename': 'README.md'}],
            [{'filename': '.github/workflows/ci.yml'}, {'filename': 'README.md'}],
            [{'filename': 'docs/legal/terms.md'}, {'filename': 'README.md'}],
            [{'filename': 'docs/pricing.md'}, {'filename': 'README.md'}],
            [{'filename': 'src/app.ts'}, {'filename': 'tests/app.test.ts'}],
            [{'filename': 'tests/schema.sql'}, {'filename': 'README.md'}],
        ):
            self.assertFalse(run_policy.zero_risk_fast_path(pr, bad, checks), bad)

    def test_trusted_reviewer_bots_allows_configured_bot_and_blocks_user_spoof(self):
        gemini_bot = {'id': 1, 'user': {'login': 'gemini-reviewer[bot]', 'type': 'Bot'},
                      'state': 'COMMENTED', 'body': 'No changes are requested.',
                      'commit_id': HEAD, 'submitted_at': '2026-12-18T20:00:00Z'}
        spoof_user = dict(gemini_bot, user={'login': 'gemini-reviewer[bot]', 'type': 'User'})
        self.assertEqual(verdict([gemini_bot], [], HEAD), 'unknown')
        with patch.dict('os.environ', {'TRUSTED_REVIEWER_BOTS': 'claude[bot],gemini-reviewer[bot]'}):
            self.assertEqual(verdict([gemini_bot], [], HEAD), 'clean')
            self.assertEqual(verdict([spoof_user], [], HEAD), 'unknown')

    def test_workflows_enforce_turn_budget_timeout_and_lean_gate_defaults(self):
        pr_gates = load(ROOT / '.github/workflows/pr-gates.yml')
        self.assertEqual(pr_gates['env']['CLAUDE_REVIEW_MODEL'], "${{ vars.REVIEWER_MODEL || 'claude-sonnet-5-5' }}")
        self.assertEqual(pr_gates['env']['REVIEW_MAX_TURNS'], "${{ vars.REVIEW_MAX_TURNS || '8' }}")
        self.assertEqual(pr_gates['env']['REVIEW_MAX_BUDGET_USD'], "${{ vars.REVIEW_MAX_BUDGET_USD || '0.75' }}")
        self.assertEqual(pr_gates['env']['TRUSTED_REVIEWER_BOTS'], "${{ vars.TRUSTED_REVIEWER_BOTS || 'claude[bot]' }}")
        for job_name in ('review', 'claude-review-dispatch'):
            steps = pr_gates['jobs'][job_name]['steps']
            claude = next(s for s in steps if s.get('id') == 'claude')
            args = claude['with']['claude_args']
            self.assertIn('--max-turns ${{ env.REVIEW_MAX_TURNS }}', args)
            self.assertIn('--max-budget-usd ${{ env.REVIEW_MAX_BUDGET_USD }}', args)
            self.assertIn('do not read bot comment threads', claude['with']['prompt'])
        gate_steps = pr_gates['jobs']['gate-codex']['steps']
        self.assertNotIn("needs.readiness-check.result == 'failure'", gate_steps[0]['if'])
        self.assertEqual(gate_steps[-1]['env']['GATE_WAIT_SECONDS'], "${{ vars.PR_GATES_WAIT_SECONDS || '15' }}")
        self.assertEqual(gate_steps[-1]['env']['REQUIRED_CI'], "${{ vars.CODEX_REQUIRED_CI || 'ci' }}")
        self.assertIn("dependabot[bot]", pr_gates['jobs']['jev-pr-risk']['if'])

        self_review = load(ROOT / '.github/workflows/self-review.yml')
        sr_claude = next(s for s in self_review['jobs']['claude-review']['steps']
                         if 'claude-code-action' in s.get('uses', ''))
        self.assertIn("--model ${{ vars.REVIEWER_MODEL || 'claude-sonnet-5-5' }}", sr_claude['with']['claude_args'])
        self.assertIn("--max-turns ${{ vars.REVIEW_MAX_TURNS || '8' }}", sr_claude['with']['claude_args'])
        self.assertIn("--max-budget-usd ${{ vars.REVIEW_MAX_BUDGET_USD || '0.75' }}", sr_claude['with']['claude_args'])

        codex_build = load(ROOT / '.github/workflows/codex-build.yml')
        self.assertEqual(codex_build['jobs']['build']['timeout-minutes'], 20)
        self.assertEqual(codex_build['jobs']['fix']['timeout-minutes'], 15)


if __name__ == '__main__':
    unittest.main()
