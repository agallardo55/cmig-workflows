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
from test_contracts import load, ROOT

HEAD = 'a' * 40
BOT = {'login': 'claude[bot]', 'type': 'Bot'}


def review(state, body, seq=1, head=HEAD):
    return {'id': seq, 'user': BOT, 'state': state, 'body': body,
            'commit_id': head, 'submitted_at': f'2026-12-03T20:00:{seq:02d}Z'}


class VerdictTests(unittest.TestCase):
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
        for name in ('pr-gates', 'auto-merge'):
            data = load(ROOT / f'.github/workflows/{name}.yml')
            policies = [s for j in data['jobs'].values() for s in j.get('steps', [])
                        if s.get('with', {}).get('repository') == 'agallardo55/cmig-workflows']
            self.assertTrue(policies)
            self.assertTrue(all(s['with']['ref'] == 'v1.1' and s['with']['persist-credentials'] is False for s in policies))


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


class OwnerInstructionTests(unittest.TestCase):
    def setUp(self):
        self.pr = {'number': 2, 'head': {'sha': HEAD}, 'changed_files': 2,
                   'labels': [{'name': n} for n in ('needs:adam', 'approved-sensitive')]}
        self.files = [{'filename': 'AGENTS.md'}, {'filename': 'CLAUDE.md'}]
        self.commit = {'sha': HEAD, 'commit': {
            'author': {'date': '2026-12-03T20:00:00Z'},
            'committer': {'date': '2026-12-03T20:01:00Z'}}}
        self.events = [{'id': 1, 'event': 'labeled', 'label': {'name': 'approved-sensitive'},
                        'actor': {'login': 'agallardo55', 'type': 'User'},
                        'created_at': '2026-12-03T20:02:00Z'}]

    def clearance(self):
        return run_policy.owner_approved_instruction(self.pr, self.files, self.commit, self.events)

    def test_1_owner_after_head_instruction_sync_green_ci_clean_review(self):
        self.assertTrue(self.clearance())
        class Block(RuntimeError):
            pass
        def labels(pr):
            if {l['name'] for l in pr['labels']} & run_policy.OWNER_STOPS:
                raise Block('gate_label')
        caller = SimpleNamespace(check_labels=labels, check_claude=lambda *args: None, GateBlock=Block)
        ci = {'conclusion': 'success'}
        def gate():
            caller.check_labels(self.pr)
            caller.check_claude([review('COMMENTED', 'No changes are requested.')], [], HEAD)
            if ci['conclusion'] != 'success':
                raise Block('ci_failure')
        caller.run_gate = gate
        with patch('run_policy.load', return_value=caller), \
             patch('run_policy.owner_clearance', side_effect=lambda pr: self.clearance()), \
             patch.object(sys, 'argv', ['policy', 'gate', 'trusted.py']):
            run_policy.main()
            ci['conclusion'] = 'failure'
            with self.assertRaisesRegex(Block, 'ci_failure'):
                run_policy.main()
        self.assertIn({'name': 'needs:adam'}, self.pr['labels'])

    def test_2_bot_applied_approval_blocks(self):
        for login, kind in [('github-actions[bot]', 'Bot'), ('claude[bot]', 'Bot'),
                            ('agallardo55', 'Bot'), ('other', 'User')]:
            self.events[0]['actor'] = {'login': login, 'type': kind}
            self.assertFalse(self.clearance())

    def test_3_stale_approval_before_new_head_blocks(self):
        self.commit['commit']['committer']['date'] = '2026-12-03T20:03:00Z'
        self.assertFalse(self.clearance())
        self.commit['commit']['author']['date'] = '2026-12-03T20:04:00Z'
        self.commit['commit']['committer']['date'] = '2026-12-03T20:00:00Z'
        self.assertFalse(self.clearance())

    def test_4_any_non_allowlisted_or_renamed_file_blocks(self):
        for name in ('.github/workflows/pr-gates.yml', 'supabase/migrations/01.sql',
                     'src/billing/stripe.ts', 'scripts/codex_gate.py', 'scripts/lane_check.py'):
            self.files[1] = {'filename': name}
            self.assertFalse(self.clearance())
            self.files[1] = {'filename': 'CLAUDE.md', 'previous_filename': name}
            self.assertFalse(self.clearance())
        self.files[1] = {'filename': '_archive/agent-instructions/../../source.md'}
        self.assertFalse(self.clearance())

    def test_5_hard_stop_never_cleared(self):
        for stop in ('claude:changes', 'blocked', 'needs-decision'):
            self.pr['labels'].append({'name': stop})
            self.assertFalse(self.clearance())
            self.pr['labels'].pop()

    def test_6_final_clean_comment_supersedes_old_same_head_request(self):
        self.assertTrue(self.clearance())
        self.assertEqual(verdict([review('CHANGES_REQUESTED', '', 1),
                                  review('COMMENTED', 'No changes are requested.', 2)], [], HEAD), 'clean')

    def test_removed_label_incomplete_diff_or_later_bot_relabel_blocks(self):
        self.events.append(dict(self.events[0], id=2, event='unlabeled', created_at='2026-12-03T20:03:00Z'))
        self.assertFalse(self.clearance())
        self.events.pop()
        self.pr['changed_files'] = 3
        self.assertFalse(self.clearance())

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


if __name__ == '__main__':
    unittest.main()
