#!/usr/bin/env python3
"""Decide whether a Dependabot PR may have GitHub auto-merge switched on (issue #118).

Stdlib only, no network. Reads one JSON object on stdin:
  {"author": "dependabot[bot]", "commits": [{"author": "dependabot[bot]", "committer": "web-flow", "verified": true}],
   "head_ref": "dependabot/npm_and_yarn/loops/x-1.2.3",
   "commit_message": "...updated-dependencies:\\n- dependency-name: x\\n  update-type: version-update:semver-patch",
   "changed_files": ["loops/package.json", "loops/package-lock.json"],
   "check_runs": [{"name": "ci", "status": "completed", "conclusion": "success"}]}
and prints {"eligible": bool, "reasons": [...]}.

Eligible only when ALL hold: author is dependabot[bot]; EVERY commit on the PR is authored by
dependabot[bot], committed by GitHub (web-flow) and signature-verified (so nobody pushed an
extra commit); every update is patch or minor; ecosystem is npm or pip (never github_actions);
a lockfile is in the diff; EVERY changed file is a package manifest or lockfile (no source,
no .github/); and the `ci` check is not failing. A pending `ci` is fine because the merge only
happens once the required `ci` check passes (GitHub auto-merge waits for required checks).
Major bumps never auto-merge: they go to the batched review.
"""
import json
import re
import sys

OK_TYPES = {"version-update:semver-patch", "version-update:semver-minor"}
ECOSYSTEMS = {"npm_and_yarn": "npm", "npm": "npm", "pip": "pip"}
LOCKFILES = {
    "npm": re.compile(r"(^|/)(package-lock\.json|npm-shrinkwrap\.json|yarn\.lock|pnpm-lock\.yaml)$"),
    "pip": re.compile(r"(^|/)(requirements[^/]*\.txt|poetry\.lock|uv\.lock|Pipfile\.lock)$"),
}
MANIFEST = re.compile(
    r"(^|/)(package\.json|package-lock\.json|npm-shrinkwrap\.json|yarn\.lock|pnpm-lock\.yaml|"
    r"requirements[^/]*\.txt|pyproject\.toml|poetry\.lock|uv\.lock|Pipfile|Pipfile\.lock)$")
BAD_CONCLUSIONS = {"failure", "cancelled", "timed_out", "action_required", "startup_failure", "stale"}


def update_types(message):
    return re.findall(r"update-type:\s*(\S+)", message or "")


def ecosystem(head_ref):
    m = re.match(r"dependabot/([^/]+)/", head_ref or "")
    return m.group(1) if m else ""


def ci_state(check_runs):
    """'success' | 'failure' | 'pending' for the check named `ci`. None found = pending."""
    runs = [r for r in check_runs or [] if r.get("name") == "ci"]
    if any(r.get("conclusion") in BAD_CONCLUSIONS for r in runs):
        return "failure"
    if runs and all(r.get("conclusion") == "success" for r in runs):
        return "success"
    return "pending"


def decide(pr):
    reasons = []
    if pr.get("author") != "dependabot[bot]":
        reasons.append("author is not dependabot[bot]")
    commits = pr.get("commits")
    if not commits or not all(c.get("author") == "dependabot[bot]" and c.get("committer") == "web-flow"
                              and c.get("verified") is True for c in commits):
        reasons.append("a commit is not a verified Dependabot commit (extra push?)")
    others = [f for f in pr.get("changed_files") or [] if not MANIFEST.search(f)]
    if others:
        reasons.append("changes files that are not manifests or lockfiles: " + ", ".join(others[:3]))
    types = update_types(pr.get("commit_message"))
    if not types:
        reasons.append("no update-type found in the commit message")
    elif not all(t in OK_TYPES for t in types):
        reasons.append("includes a major (or unknown) update: goes to the batched review")
    raw_eco = ecosystem(pr.get("head_ref"))
    eco = ECOSYSTEMS.get(raw_eco)
    if raw_eco == "github_actions":
        reasons.append("github_actions updates edit workflow files: not auto-merged")
    elif eco is None:
        reasons.append(f"ecosystem '{raw_eco or 'unknown'}' is not npm or pip")
    elif not any(LOCKFILES[eco].search(f) for f in pr.get("changed_files") or []):
        reasons.append("no lockfile in the diff")
    if ci_state(pr.get("check_runs")) == "failure":
        reasons.append("ci is failing")
    return {"eligible": not reasons, "reasons": reasons}


def main():
    try:
        result = decide(json.load(sys.stdin))
    except Exception as e:  # unreadable input: do not merge
        result = {"eligible": False, "reasons": [f"input unreadable: {type(e).__name__}"]}
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
