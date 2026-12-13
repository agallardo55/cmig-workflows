"""Candidate-only pilot contracts; no workflow is dispatched by these tests."""
import unittest
from test_contracts import load, ROOT


class Pilot(unittest.TestCase):
    def test_builder_is_reusable_and_write_token_is_publish_only(self):
        data = load(ROOT / '.github/workflows/cmig-os-build.yml')
        self.assertEqual(set(data['on']), {'workflow_call'})
        self.assertEqual(set(data['jobs']), {'select', 'build', 'publish'})
        build = data['jobs']['build']
        self.assertNotIn('CODEX_PR_TOKEN', str(build))
        self.assertNotIn('write', build['permissions'].get('contents', ''))
        self.assertNotIn('install-auth --dest', str(build))
        self.assertFalse(any(s.get('uses') == './.github/actions/infisical-secrets' for s in build['steps']))
        publisher = data['jobs']['publish']
        self.assertIn('CODEX_PR_TOKEN', str(publisher))
        self.assertNotIn('codex_agent_sandbox.sh exec', str(publisher))
        caps = [s for s in publisher['steps'] if s.get('name','').startswith('Cap repeated')]
        self.assertEqual(len(caps), 1)
        self.assertEqual(caps[0]['env']['CODEX_TOOLING_FAILURE_LIMIT'], '2')
        self.assertIn("mode != 'fix'", caps[0]['if'])

    def test_both_fix_and_issue_use_same_sandbox_and_pinned_rules(self):
        data = load(ROOT / '.github/workflows/cmig-os-build.yml')
        self.assertIn('fix_pr', data['on']['workflow_call']['inputs'])
        steps = data['jobs']['build']['steps']
        self.assertIn('prepare-fix', str(steps))
        self.assertIn('publish-fix', str(data['jobs']['publish']['steps']))
        core = next(s for s in steps if s.get('name') == 'Read immutable core rules')
        self.assertEqual(core['with']['ref'], '776715bdbb0ce31e7da3d935552603f871226cbd')
        inject = next(s for s in steps if s.get('name','').startswith('Inject verified'))
        agent = next(s for s in steps if s.get('name','').startswith('Run Codex as'))
        self.assertLess(steps.index(inject), steps.index(agent))
        self.assertIn('$RUNNER_TEMP/trusted/pilot_invariants.py', inject['run'])
        self.assertEqual(len(inject['env']['CMIG_INVARIANTS_SHA256']), 64)

    def test_deploy_has_immutable_draft_latch_and_caller_kill_switch(self):
        data = load(ROOT / '.github/workflows/cmig-os-deploy.yml')
        self.assertEqual(set(data['on']), {'workflow_call'})
        job = data['jobs']['deploy']
        self.assertIn('false &&', job['if'])
        self.assertIn("vars.AUTO_DEPLOY_ENABLED == 'true'", job['if'])
        self.assertIn('github.event.pull_request.merged == true', job['if'])
        steps = job['steps']
        load_keys = next(i for i,s in enumerate(steps) if s.get('uses') == './.github/actions/infisical-secrets')
        build = next(i for i,s in enumerate(steps) if s.get('run') == 'npm run build')
        self.assertLess(build, load_keys)
        self.assertIn('CLOUDFLARE_API_TOKEN', str(steps[load_keys]))
        self.assertNotIn('CODEX_PR_TOKEN', str(data))
        self.assertFalse(data['concurrency']['cancel-in-progress'])


if __name__ == '__main__':
    unittest.main()
