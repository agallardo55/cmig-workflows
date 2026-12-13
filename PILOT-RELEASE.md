# cmig-os pilot release candidate

Tracks https://github.com/agallardo55/cmig-engineering/issues/163.
Prepare a fresh immutable `v1.2` only after this candidate passes cross-review;
never move `v1`, `v1.1`, or `standards-v1`. Until then the companion pilot pins
this PR's full commit SHA. No release/tag or caller cutover is claimed here.

## Entry points

- `cmig-os-build.yml`: the app's split select/build/publish implementation from
  `52dda04bd81ba35fb11c772ae40c74e40da1c6ec`, with immutable Actions/CLI pins,
  core-rule context injection and a publisher-only tooling-failure cap. Credentialed
  inference now fails closed before prepare/agent execution until a separately
  reviewed credential broker exists; no model credentials are loaded by this job.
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
modes retain the split CLI/artifact interfaces. The former CODEX_AUTH_JSON/API-key
handoff is removed: no auth.json enters the agent home and raw model keys are
explicitly stripped from the sandbox launch. Only the isolated publish job may
load CODEX_PR_TOKEN, and it is now blocked unless the credential-boundary gate
emits explicit readiness (the current fail-closed gate never does).

Every job stages all four trusted helpers immediately after checkout into a
root-owned, non-writable RUNNER_TEMP/trusted directory. Later privileged steps
execute these copies using isolated Python; the agent driver is fed from the
trusted copy on stdin, not executed from its writable workspace. The staged
sandbox checker also uses Python -I. Git hooks are disabled through each job's
GIT_CONFIG environment. Core rules pass inline sha256sum verification before
being installed read-only beside the helpers and consumed by the injector.

## Credential-boundary limitation (security review of PR 7)

The pinned app helper invokes codex exec as codex-agent, then allows commands
under that same Unix UID. Its native plan-auth path reads auth.json from that
UID's home; its API fallback reads OPENAI_API_KEY/CODEX_API_KEY from that process's
environment. Making the native auth file unreadable to codex-agent also makes it
unreadable to Codex; a separate file owner or chmod alone cannot separate these
processes. An ordinary refreshable ChatGPT login/API key is not a scoped per-run
credential, and no issuer for such limited credentials is provided by this runner.

The supplied sandbox uses unshare --mount only: it has no network namespace,
egress proxy, endpoint allowlist or network-policy interface. It therefore cannot
restrict model egress with an existing configuration flag. This PR does not claim
that network confinement is implemented. A credential broker outside the agent
UID, plus an enforced egress boundary, needs a separate reviewed implementation
and authentication/protocol tests before inference can resume. Do not bypass the
setup error or restore the native credential handoff to make a pilot run green.

This candidate intentionally fails as a setup error rather than exposing model
credentials, starting an unauthenticated agent, publishing artifacts from a skipped
build, or misreporting a successful inference run. Existing app and shared builder
entry points are unchanged; this remains an inactive pilot candidate.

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
