# cmig-os pilot release candidate

Tracks https://github.com/agallardo55/cmig-engineering/issues/163.
Prepare a fresh immutable `v1.2` only after this candidate passes cross-review;
never move `v1`, `v1.1`, or `standards-v1`. Until then the companion pilot pins
this PR's full commit SHA. No release/tag or caller cutover is claimed here.

## Entry points

- `cmig-os-build.yml`: the app's split select/build/publish implementation from
  `52dda04bd81ba35fb11c772ae40c74e40da1c6ec`, with immutable Actions/CLI pins,
  core-rule context injection and a publisher-only tooling-failure cap.
- `cmig-os-deploy.yml`: cmig-os-only proposal, with a literal `false` job guard.
  The companion app controller also has `POLICY_ADOPTED = False`. Setting
  `AUTO_DEPLOY_ENABLED=true` cannot activate this release candidate.

Existing shared pr-gates, auto-merge and codex-build semantics stay intact.
The new builder is a separate entry point; no existing consumer switches to it.

## Required caller helpers

The app retains its `codex_build.py`, sandbox, Infisical loader, gate helpers and
package scripts. The companion PR adds `codex_tooling_cap.py`,
`pilot_invariants.py`, `auto_deploy.py` and `deploy_report.py`. The new builder
uses the existing split-builder CLI and artifact layout. Both issue and fix
modes retain CODEX_AUTH_JSON authentication; only the isolated publish job
loads CODEX_PR_TOKEN. The cap runs there on issue tooling failures, never fixes.
Pinned core rules are verified by SHA-256 before entering JSON agent context.

## Activation is separate

1. Cross-review this PR and the companion app PR against current heads.
2. Compare all caller helper interfaces and actual prefixed check names before
   switching builders. The app's existing exact-name checks remain authoritative;
   unknown names fail closed. Do not change required contexts to make a pilot pass.
3. Merge through the existing gate, then publish a fresh immutable release tag.
4. An owner-reviewed caller-cutover PR may install the reviewed artifacts.
   No builder switch is part of these candidate PRs.
5. Deploy remains off until Adam explicitly adopts the DRAFT deployment rule,
   approves removing both code latches, and enables the repository variable.
   Before enabling, rehearse a real staging smoke/rollback, verify Cloudflare
   credentials through the existing Infisical identity, and enroll production
   with a verified commit-tagged version. The runtime secrets never live here.

The first deployment supports no migration changes, split traffic, unknown
production tag, or backlog of unshipped commits. Each stops before deployment;
there is no SQL apply or database restore step. The Worker-only rollback cannot
restore data or bindings. Deployment failures remain failures after rollback.

## Evidence still required

Offline tests prove interface shape, isolation, guard decisions and rollback
control flow with fake commands. They do not prove hosted check-name compatibility,
Cloudflare permissions, actual asset rollback, a live zero-click run or feed
delivery. Sanitized records are retained as Actions artifacts and posted in the
caller PR; forwarding them to engineering run log #24 and feed #124 needs a
separate existing feed consumer or a reviewed cross-repository reporter. The
caller GITHUB_TOKEN cannot write to cmig-engineering, so this proposal does not
pretend it can. No live acceptance criterion is marked complete.

## Backup

Original reusable entry points remain available on the immutable existing tags.
The new files are unused until a reviewed caller cutover. cmig-os originals
remain in place at the source commit recorded above.

## Rollback

Revert the candidate/caller PRs through the normal gate; do not move release tags.
After future activation, restore the original app workflows and exact required
contexts. On deployment smoke failure the controller restores its recorded
Worker version and rechecks smoke, retaining failure status and a regression issue.
