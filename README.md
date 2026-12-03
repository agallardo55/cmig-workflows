# CMIG reusable workflows

Public, zero-secrets workflow source. Runtime credentials belong to the caller's
Infisical identity or inherited Actions secrets, never to this repository.

Source plan: https://github.com/agallardo55/cmig-engineering/issues/174

## Entry points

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
