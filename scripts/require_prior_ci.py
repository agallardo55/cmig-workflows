#!/usr/bin/env python3
"""Confirm that this PR head has a successful GitHub Actions CI check.

The pr-gates decision run uses this result instead of repeating code-change CI.
Exit 0 only with verified prior evidence; exit 1 for misses or API errors.

The expected check name(s) come from REQUIRED_CI_NAME (comma-separated,
default ``ci``).  Repos using reusable workflows should set this to the
prefixed name GitHub reports (e.g. ``gates / ci``).

When duplicate runs race on the same commit (e.g. Dependabot grouped updates),
polls for a sibling success before failing — bounded by POLL_TIMEOUT_S.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ACTIONS_APP_ID = 15368
RUN_URL = re.compile(r"/actions/runs/([0-9]+)(?:/|$)")
REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
SHA = re.compile(r"[0-9a-fA-F]{40}\Z")
NEXT = re.compile(r'<([^>]+)>;\s*rel="next"')

POLL_INTERVAL_S = 15
POLL_TIMEOUT_S = 90


def _required_names() -> frozenset[str]:
    """CI check names to look for (default 'ci').

    Reads REQUIRED_CI_NAME first, then CODEX_REQUIRED_CI, then 'ci'.
    Accepts comma-separated names for repos with multiple CI jobs.
    """
    raw = os.environ.get("REQUIRED_CI_NAME") or os.environ.get("CODEX_REQUIRED_CI") or "ci"
    names = frozenset(n.strip() for n in raw.split(",") if n.strip())
    return names or frozenset({"ci"})


def _extract_run_id(check: dict) -> str | None:
    for key in ("html_url", "details_url"):
        url = check.get(key)
        if isinstance(url, str):
            match = RUN_URL.search(url)
            if match:
                return match.group(1)
    return None


def valid_check(check: object, sha: str, run_id: str, names: frozenset[str] | None = None) -> bool:
    if not isinstance(check, dict):
        return False
    app = check.get("app")
    if not isinstance(app, dict) or type(app.get("id")) is not int:
        return False
    allowed = names if names is not None else _required_names()
    if check.get("name") not in allowed:
        return False
    if (app["id"], check.get("status"),
            check.get("conclusion"), check.get("head_sha")) != (
            ACTIONS_APP_ID, "completed", "success", sha):
        return False
    ids = []
    for key in ("html_url", "details_url"):
        url = check.get(key)
        if url is not None and not isinstance(url, str):
            return False
        if url:
            match = RUN_URL.search(url)
            if not match:
                return False
            ids.append(match.group(1))
    return bool(ids) and len(set(ids)) == 1 and ids[0] != run_id


def sibling_ci_in_progress(checks: list[object], sha: str, run_id: str, names: frozenset[str] | None = None) -> bool:
    """True if another ci check on this SHA is still queued or in_progress."""
    allowed = names if names is not None else _required_names()
    for check in checks:
        if not isinstance(check, dict):
            continue
        app = check.get("app")
        if not isinstance(app, dict) or type(app.get("id")) is not int:
            continue
        if check.get("name") not in allowed or app["id"] != ACTIONS_APP_ID:
            continue
        if check.get("head_sha") != sha:
            continue
        crid = _extract_run_id(check)
        if crid == run_id:
            continue
        if check.get("status") in ("queued", "in_progress"):
            return True
    return False


def sibling_ci_failed(checks: list[object], sha: str, run_id: str, names: frozenset[str] | None = None) -> bool:
    """True if every other ci check on this SHA completed and all failed."""
    allowed = names if names is not None else _required_names()
    siblings = []
    for check in checks:
        if not isinstance(check, dict):
            continue
        app = check.get("app")
        if not isinstance(app, dict) or type(app.get("id")) is not int:
            continue
        if check.get("name") not in allowed or app["id"] != ACTIONS_APP_ID:
            continue
        if check.get("head_sha") != sha:
            continue
        crid = _extract_run_id(check)
        if crid == run_id:
            continue
        siblings.append(check)
    if not siblings:
        return False
    return all(
        s.get("status") == "completed" and s.get("conclusion") != "success"
        for s in siblings
    )


def fetch_checks(repo: str, sha: str, token: str) -> list[object]:
    url = f"https://api.github.com/repos/{repo}/commits/{sha}/check-runs?per_page=100"
    seen: set[str] = set()
    checks: list[object] = []
    while url:
        if url in seen or not url.startswith(f"https://api.github.com/repos/{repo}/"):
            raise ValueError("invalid check-run pagination")
        seen.add(url)
        request = Request(url, headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        })
        with urlopen(request, timeout=15) as response:
            payload = json.load(response)
            link = response.headers.get("Link", "")
        if not isinstance(payload, dict) or not isinstance(payload.get("check_runs"), list):
            raise ValueError("invalid check-run response")
        checks.extend(payload["check_runs"])
        match = NEXT.search(link)
        url = match.group(1) if match else ""
    return checks


def main(*, _sleep=time.sleep) -> int:
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    sha = os.environ.get("HEAD_SHA", "")
    run_id = os.environ.get("RUN_ID", "")
    token = os.environ.get("GH_TOKEN", "")
    if not (REPO.fullmatch(repo) and SHA.fullmatch(sha) and run_id.isdecimal() and token):
        print("require_prior_ci: missing or invalid workflow inputs", file=sys.stderr)
        return 1

    names = _required_names()
    deadline = time.monotonic() + POLL_TIMEOUT_S
    attempt = 0
    while True:
        attempt += 1
        try:
            checks = fetch_checks(repo, sha, token)
        except (HTTPError, URLError, TimeoutError, OSError, ValueError, TypeError, json.JSONDecodeError):
            print("require_prior_ci: could not verify prior ci", file=sys.stderr)
            return 1

        if any(valid_check(check, sha, run_id, names) for check in checks):
            print("require_prior_ci: successful prior Actions ci confirmed")
            return 0

        if sibling_ci_failed(checks, sha, run_id, names):
            print("require_prior_ci: all sibling ci runs failed", file=sys.stderr)
            return 1

        if not sibling_ci_in_progress(checks, sha, run_id, names):
            print("require_prior_ci: no successful prior Actions ci on this head", file=sys.stderr)
            return 1

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            print(
                f"require_prior_ci: timed out after {POLL_TIMEOUT_S}s waiting for sibling ci",
                file=sys.stderr,
            )
            return 1

        wait = min(POLL_INTERVAL_S, remaining)
        print(f"require_prior_ci: sibling ci in progress, polling (attempt {attempt}, {remaining:.0f}s left)")
        _sleep(wait)


if __name__ == "__main__":
    sys.exit(main())
