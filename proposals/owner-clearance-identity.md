# DRAFT — owner clearance is disabled; do not merge

Split from https://github.com/agallardo55/cmig-workflows/pull/5 after Claude's
review of a240d8f35afef3013c03642ab97e3ac9185d4e3c. That PR keeps all owner-stop
labels blocking and contains no owner-clearance adapter.

The previous proposal trusted an approved-sensitive event by agallardo55 type
User. An agent using an owner-owned PAT produces exactly that identity, so it
does not prove Adam clicked anything. Author/committer timestamps are also not
trusted push timestamps. A filename allowlist and a warning cannot solve either.

## Proposed prerequisite: separate agent identity

1. Adam provisions a dedicated GitHub App installation for agents (preferred),
   or a separate machine-user identity. Agents must never receive an Adam-owned
   PAT/OAuth token, including through CLI login, publisher tokens, runtime OIDC
   secret loading or credential helpers. App actions must appear as type Bot;
   a machine user must have a login distinct from agallardo55.
2. Adam audits every agent credential path and removes owner-account access from
   those paths. Token issuance, revocation and secret configuration are owner
   work. This draft performs none of those actions and reads no credentials.
3. Add negative tests from real event-shaped fixtures for the App/machine actor,
   spoofed login/type and all agent credential routes. A config flag claiming
   separation is insufficient evidence. Keep clearance disabled until separation
   is independently proven and Adam explicitly authorizes activation.

## Proposed prerequisite: trusted exact-head approval receipt

Bind the approval to repository, PR number and full head SHA using an owner-only
approval receipt and trusted server-side observation of the current push/check.
Do not infer push time from git commit metadata. Reusing, backdating or pushing an
already-existing commit must invalidate earlier approval for a different head.
Design/review that receipt before enabling any label-only path; a naked label
event contains no full head SHA and cannot supply this guarantee by itself.

## Scope once prerequisites are proven

- Only instruction docs, archived instruction Markdown and the exact doc-sync
  tests listed in the split prototype qualify. Check every rename source and
  complete pagination. Mixed workflow, source, SQL, pricing, legal, messages,
  secrets, auth or billing files keep owner stops blocking.
- claude:changes, blocked and needs-decision always block. Required CI and the
  final current-head Claude verdict remain required. Owner approval never
  substitutes for code review.
- Never remove live owner labels or allow instruction-file auto-merge. Adam
  still performs the merge under native branch protection.
- The public prototype below is preserved only to review the old failure mode.
  No reusable workflow or gate adapter imports it. Its public entry point always
  returns False. It must not become release policy as part of the efficiency PR.

## Backup and rollback

The main efficiency PR contains no owner-clearance path. This draft changes no
live gate, identity, settings, secrets, approvals or data. Close/delete the draft
branch or revert these proposal files to abandon it; never rewrite release tags.

Adam action: decide whether to provision a separate agent GitHub App/machine
identity and a head-bound approval receipt. Do not merge this draft.
