# INVARIANTS.md — pinned core rules

Canonical source: cmig-engineering. Release plan: `invariants-v1`.
The tag is immutable. App notes may add narrower safeguards; this file does not
erase them or install gate/migration wiring.

1. **Secrets:** never commit or expose secrets in output, logs, artifacts, PR bodies,
   comments or screenshots. Load via Infisical; a missing key is a stub plus a
   logged blocker. Never read production keys; they stay in the deploy pipeline.
2. **Owner-only five:** pricing, legal and consent text, live payments, customer
   messaging, and deleting production data remain Adam's decisions.
3. **History:** never force-push any branch or rewrite an adopted release tag.
   Use a new version for changed standards; never merge security/nov-2026-pass drafts.
4. **Merge policy:** current-head Claude review clearance ("No changes are requested."),
   green `lane-check` (`lane_check`) and green required CI are the adopted gate.
   Jev is advisory, not a `jev:go` merge requirement. Follow the standing standard's
   wiring checklist: this file alone changes no checks, rulesets or merge code.
5. **Gate integrity:** standards/docs/workflow PRs use the same gates. Bots never
   loosen the merge gate or hand-add build/approval labels, including `jev:go`,
   `approved-sensitive`, `codex:ready` or `claude:ready`. Workflow-only changes stay
   on the reviewed Mac path until the approved fail-closed allowlist exists.
6. **Dispatch:** apps are built inside Herdr. GitHub issues and labels are the
   comms/dispatch channel. `herdr:ready` is issues-only and starts no Actions build;
   nobody runs builds on the side. Do not put a dispatch label on a PR.
7. **Least privilege:** keep workflow tokens scoped and trusted publishing/gate
   code separate from untrusted PR/agent code. No write credentials reach the agent.
   The public workflow repository stores zero secrets or key files.
8. **Scope and auth:** change auth, sessions, permissions, Stripe or migrations
   only when the issue says "Touches money/auth/data: YES". Consumer/B2B users use
   Clerk dev instances only; production Clerk, Clerk Pro and secrets issuance or
   rotation retain their existing Adam-only boundaries.
9. **Migrations:** schema changes use migration files, never dashboard edits.
   Additive-only prod migrations may apply on merge only after all gates pass,
   a verified backup is taken and a written, tested rollback exists. D1 requires
   both a `wrangler d1 time-travel` bookmark and a `wrangler d1 export` artifact
   before apply; if either fails, do not apply. This rule installs no apply job.
10. **Fail closed on SQL:** drops, deletes, data overwrites, reader-breaking renames
    and other destructive migrations still go to Adam. Unrecognized SQL is
    destructive. Archive with a restore path instead of deleting production data.
11. **Tests and QA:** use synthetic data; no real customer sends or live charges.
    Never skip/delete failing tests or disable TypeScript strict mode to pass CI.
12. **Stack:** React + Tailwind + shadcn/ui; React Native for mobile; Cloudflare
    hosting/storage by default. Keep app-specific reviewed stack choices and
    database access controls; Supabase tables have RLS. No new Vercel/Netlify projects.
13. **Apply and release:** staging first. No deployment, prod migration, live
    activation or permission widening follows merely from a docs sync. Preserve
    app-specific backup/restore and narrower execution safeguards.
14. **Pinned injection and communication:** builders read this file from an immutable
    release pin, never floating main. Keep app stack notes plus a pointer to the
    pin. Anything needing Adam uses a full clickable https URL and one plain
    action line in both the agent status and PR/issue comment; merge-first items first.
