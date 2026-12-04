# CMIG reusable workflows

Public, zero-secrets workflow source. Runtime credentials belong to the caller's
Infisical identity or inherited Actions secrets, never to this repository.

Source plan: https://github.com/agallardo55/cmig-engineering/issues/174

## Entry points

## Actions efficiency candidate — release as v1.1 after owner merge

This change reduces repeated AI work and makes the latest Claude verdict count.
It is not live in apps until a reviewed caller bump. Existing `v1` stays at
`2500d3239abb9a43344635b8eaccea2e537b7c39`; never move it. After Adam merges this
PR and checks pass, tag that exact merged commit `v1.1`, publish its release, then
review app caller bumps separately. The new policy checkouts deliberately use
`v1.1` and will fail closed until that release exists. Do not invoke these candidate
workflows before releasing them. The existing caller examples stay on `v1`.

- A read-only guard runs before any Claude credential load/model step, and skips
  another round when the trusted Claude app already reviewed the exact head.
  Unknown/blocking reviews still count as a completed round, not as clearance.
  Manual re-review can rerun the existing review job outside that guard; do not
  push empty commits or buy rounds just to obtain a different answer.
- Only the final trusted, head-bound verdict counts. A clean COMMENTED review
  must contain the standalone `No changes are requested.` line; a fallback PR
  comment also needs exactly one `Reviewed commit: <40-character head SHA>` line.
  Formal change requests, later ambiguity, dismissals and contradictory markers
  fail closed. Human posts or a plain `claude` username do not impersonate the app.
- Fix preparation and publication both set `CODEX_MAX_FIX_ROUNDS=1`. The existing
  trusted tooling-cap helper retains its two-failure threshold and issue transition
  to `codex:failed`; callers must retain that reviewed helper. No build/approval
  labels are hand-added by this rollout.
- Caller templates already omit `check_suite`. Keep one auto-merge controller:
  pr-gates calls it internally; do not also install the standalone caller for
  the same events. Controller runs reconcile/disarm on changes, not only once
  forever per SHA: later labels, CI failures and reviews must still revoke eligibility.
- Verified Dependabot npm/pip patch/minor changes may avoid the model round only
  after exact-head GitHub Actions `ci` success, complete verified bot-only commits,
  manifest/lockfile-only diffs and a lockfile. Major/unknown/ecosystem-workflow,
  renamed/source files, incomplete evidence, pending CI and negative/ambiguous
  Claude verdicts do not qualify. Existing lane classification, stop labels,
  owner-only scope, required checks, repository limits and native protection still
  apply. The shared helper grants no approval or merge authority.

`scripts/run_policy.py` adapts only the caller default branch's reviewed gate,
label reconciler and merge controller. It replaces their Claude-evidence predicate,
not the controller or its other gates. Unsupported helper interfaces fail closed.
The existing controller may be stricter (for example repository-specific); this
does not silently enable merges in a new app. A sweep without a PR number retains
normal Claude requirements for Dependabot. No secrets are stored here.

### High-tier instruction-only approvals without extra model rounds

For the strictly allowlisted instruction-sync diff, the gate can recognize Adam's
`approved-sensitive` label event without removing `needs:adam` / `adam:needed`.
It requires the current label, its latest event to be `labeled` by exactly
`agallardo55` with type `User`, and that event at or after both head author and
committer timestamps. It fetches the complete files/events and rechecks the head
and labels. Only the exact paths in `INSTRUCTION_PATHS` and Markdown beneath
`_archive/agent-instructions/` qualify, including rename sources. Any mixed file
keeps the owner stop. `claude:changes`, `blocked`, and `needs-decision` always block.
CI and clean current-head Claude evidence still run; the controller still refuses
instruction files and `lane:adam-approves`. This is gate clearance, never auto-merge.

Only Adam applies that label; this code never writes it. GitHub records an
owner-owned PAT as the same User actor, so event provenance cannot distinguish a
human click from that PAT. Existing bot prohibitions on applying approval labels
remain mandatory; this PR neither reads credentials nor changes token setup.
Likewise, author/committer timestamps are commit metadata, not cryptographic push
time: re-apply approval after a changed head; do not backdate commits to reuse it.

1. Before implementation, link the scoped local issue and Adam's exact
   `APPROVED — PROCEED` comment in the PR body; record High risk independently
   from the runtime money/auth/data declaration. A bot cannot author that approval.
2. Claude reviews the exact head and posts its explicit final COMMENTED verdict.
   Adam's owner comment supplies owner authorization; the bot supplies code review.
   Adding the owner's evidence alone does not require another model round or push.
3. Adam merges only after normal CI/lane/owner gates pass. If a human-only approval
   label is required by the existing rules, Adam adds it; the helper does not.
   GitHub may keep aggregate `reviewDecision=CHANGES_REQUESTED` after a later clean
   COMMENTED verdict. We do not use that aggregate as the content verdict or dismiss
   reviews automatically. If native protection still blocks, an authorized owner
   must dismiss the superseded request with the final-review link, or follow the
   repository's normal approval process. Never use an admin merge to bypass it.

## Plan 2 candidate (not released)

The proposed builder update reads `INVARIANTS.md` from immutable public
`standards-v1`, verifies its fixed SHA-256 before loading any model/publishing
credential, and passes only the verified file and digest into the sandbox.
Older caller builders without `invariants_prompt()` fail preflight rather than
silently omit the rules. No private-repo read token is introduced.

Release is blocked until the canonical engineering PR is reviewed/merged and
tagged `invariants-v1`; fill `standards-source.json` with its actual commit, compare
the canonical tagged file byte-for-byte with this distributable artifact, then
publish `standards-v1` and a new workflow version (for example `v1.1.0`). Never
move the existing `v1`. The candidate's public artifact is not another editable
rule authority. It contains no credentials or app configuration.

Roll apps only after their builder helper supports this contract. Shared workflow
CI here tests the candidate shape offline; it does not claim either future tag
exists or that an app has adopted it. Source plan:
https://github.com/agallardo55/cmig-engineering/issues/175 .

## Existing entry points

| Workflow | Source | Caller contract |
|---|---|---|
| `pr-gates.yml` | Working cmig-os consolidation of the engineering template | Keeps cmig-os `ci`, `codex-sandbox`, review, advisory checks and gate jobs |
| `codex-build.yml` | Engineering hardened template | Issue selection, isolated builder/fix, trusted publisher and tooling cap |
| `auto-merge.yml` | Engineering merge-controller wiring | Executes the caller default branch's existing `scripts/full_speed_merge.py` |

Exact source commits and file hashes are recorded in `provenance.json`. No merge
eligibility algorithm was copied or changed: each app's reviewed default-branch
controller remains authoritative. In particular, adding a shared workflow does not
make an engineering-only controller accept another repository or another lane.

## Callers

Copy the matching file from `templates/callers/` (each at most 15 lines). For example:

```yaml
name: pr-gates
on:
  pull_request:
    types: [opened, synchronize, ready_for_review, edited, labeled, unlabeled]
  pull_request_review:
    types: [dismissed]
  workflow_dispatch:
    inputs: {pr_number: {type: number, required: true}, head_sha: {type: string, required: false}}
permissions: {contents: write, pull-requests: write, issues: write, checks: read, statuses: read, actions: write, id-token: write}
jobs:
  gates:
    uses: agallardo55/cmig-workflows/.github/workflows/pr-gates.yml@v1
    with: {pr_number: "${{ inputs.pr_number || 0 }}", head_sha: "${{ inputs.head_sha || '' }}"}
    secrets: inherit
```

The permission envelope includes the existing nested merge job's contents write.
Permissions cannot be elevated by a called workflow beyond what the caller grants.
Review that envelope before adoption; this is not the narrow workflow allowlist.
The build caller only listens to issues/dispatch, never PR labels. PR-gates already
calls auto-merge internally: do not install a second controller for the same events.

The caller retains the `workflow_dispatch` review fallback with `pr_number` and
`head_sha` inputs. A production cmig-os cutover must prove its caller check names;
the pilot is a handoff, not authorization to drop existing required checks.

## Secrets and trust boundary

This public repo stores **zero Actions secrets, credentials, customer data or key
files**. `secrets: inherit` forwards only the caller's available secrets at runtime;
named `secrets:` mappings can restrict that set. `GITHUB_TOKEN` is always the caller
repository's scoped token. Never copy or print a secret to configure this repo.

The extracted jobs keep the caller's current Infisical prod `/CI` OIDC loading and
trusted local actions. The optional secret declarations do not replace that loader
or add a repository-secret fallback. The caller supplies its existing Infisical
variables and trusted loader; inherited secrets are not stored in this repo.

Checkout in a reusable workflow is the **caller** repository. Apps must retain the
helper scripts and trusted local actions referenced by their existing jobs until a
separate reviewed extraction moves them. Builder code comes from trusted issue/
dispatch runs; merge and gate helpers come from the caller's default branch.
Do not route untrusted PR events into the builder or give publishing credentials
to an untrusted app checkout. Keep the sandbox and trusted publish staging intact.

## Pin and release

Published `v1` resolves to merged, CI-green commit
`2500d3239abb9a43344635b8eaccea2e537b7c39`:
https://github.com/agallardo55/cmig-workflows/releases/tag/v1 .
The later caller-fallback documentation improvement does not move that tag.

`v1` is an immutable release pin, never a moving major-version alias. After the
bootstrap PR passes validation and Claude review, merge it through the written
rules, then tag that reviewed commit with `git tag v1 <full-reviewed-sha>` and
`git push origin refs/tags/v1`. Confirm with `git ls-remote origin refs/tags/v1`.
Publish a GitHub release for that same tag. Never force-push or rewrite it.
Future changes use a fresh version and a reviewed caller bump. Full commit SHA
pins are also supported. There is no v1 claim until the tag resolves remotely.

The README-only initial branch is `bootstrap`: direct initialization of `main`
was blocked by local command policy. The bootstrap PR is the review boundary;
no workflow implementation was pushed directly to a default branch.

## Verify cross-repo use without paid work

1. Run `python3 -m unittest discover -s tests -v` (PyYAML 6.0.2) and
   `actionlint .github/workflows/*.yml templates/callers/*.yml` locally. Contract
   tests verify caller lengths, immutable action pins, reusable-only entry points,
   nested merge binding, provenance and absence of credential-shaped values.
2. After the reviewed v1 release, confirm its remote SHA and read each workflow
   at that tag. In a throwaway repo or unmerged app branch, add the caller and let
   GitHub parse it. Do not run Codex, Claude, Jev, publishing or merge jobs merely
   to prove resolution: those may cost money or write state.
3. Dry-run preflight: parse all three callers, map each `@v1` path to the local
   candidate, validate its `workflow_call` schema and permission envelope with
   actionlint, then compare that candidate SHA to the eventual remote tag. This
   proves the proposed interface offline; it is not a claim of live v1 resolution.
4. In cmig-os, preserve the existing consolidated pipeline, fallback inputs,
   required checks/ruleset and stop labels. GitHub reusable job names can be
   prefixed by the caller job. Do not switch protection contexts on assumptions.
   Keep the old workflows available for rollback until one exact-head pilot has
   demonstrated the same checks and current-head Claude clearance.

Public repositories can reuse these workflows without private Actions access
settings or storing keys here. No private-access permission was enabled.

## cmig-os pilot handoff

The workflow-only allowlist classifier is not installed. Accordingly the pilot
PR contains docs and caller artifacts only; installation remains the reviewed Mac
handoff described in issue 174. Start with pr-gates only, keep codex-build and the
existing controller unchanged, and avoid duplicate live pipelines. Do not merge
the caller until v1 and its dependency/check-name preflight are verified.

Rollback: restore the original app workflow files and their original check
contexts from the pre-pilot commit; revert the caller PR. No secret rotation,
production data migration, live activation or deployment is part of this change.
