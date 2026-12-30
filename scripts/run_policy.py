"""Adapt trusted caller helpers to the shared release policy, never PR code.

The caller's full controller, lane classifier, CI and stop checks still run.
Unsupported helper interfaces fail closed. No GitHub protection is bypassed.
"""
import importlib.util
import os
from pathlib import Path
import re
import sys
import subprocess

from review_policy import read, rows, snapshot, verdict
from dependabot_eligibility import decide

GOVERNANCE_OR_GATE_DOCS = {
    'INVARIANTS.md',
    'AGENTS.md',
    'CLAUDE.md',
    'docs/bot-delegation-standard.md',
    'docs/auto-merge-standard.md',
}
ZERO_RISK_PATH = re.compile(
    r'^(?:docs?/|[^/]+\.mdx?$|_archive/|(?:tests?|e2e|fixtures?|seeds?|mocks?)/|'
    r'.*(?:^|/)(?:__tests__|__mocks__)/|.*\.(?:test|spec)\.[a-z0-9]+$)',
    re.I,
)
SENSITIVE_ZERO_RISK_BLOCK = re.compile(
    r'(?:^|/)(?:\.github|workflows|scripts|migrations|supabase/migrations|legal|terms|privacy|'
    r'tos|consent|opt-?in|cookie|disclaimer|tcpa|pricing|prices|subscription[-_]?plans?|'
    r'checkout|refunds?|payments?|billing|stripe|\.env)'
    r'|\.(?:sql|ya?ml)$',
    re.I,
)


def required_ci_names(raw=None):
    src = os.environ.get('CODEX_REQUIRED_CI', 'ci') if raw is None else raw
    names = [n.strip() for n in (src or '').split(',') if n.strip()]
    return names or ['ci']


def required_ci_runs(checks, head, names=None):
    """Return latest passing GitHub Actions check-run per required name, or None if any fail/missing."""
    matched = []
    for name in (names or required_ci_names()):
        runs = [c for c in checks if c.get('head_sha') == head
                and (c.get('app') or {}).get('slug') == 'github-actions'
                and c.get('name') == name]
        if not runs:
            return None
        latest = max(runs, key=lambda c: c['id'])
        if latest.get('conclusion') != 'success' or latest.get('status') != 'completed':
            return None
        matched.append(latest)
    return matched


def dependency_fast_path(pr, files, commits, checks):
    head = pr['head']['sha']
    # Only exact-head GitHub Actions evidence; missing or pending CI blocks.
    ci_runs = required_ci_runs(checks, head)
    if not ci_runs:
        return False
    if len(files) != pr.get('changed_files') or len(commits) != pr.get('commits'):
        return False
    if any(f.get('previous_filename') or f['filename'].startswith(('.github/', 'workflows/')) for f in files):
        return False
    # dependabot_eligibility expects a 'ci' check run entry when checks pass.
    normalized_checks = [dict(ci_runs[0], name='ci')]
    evidence = {
        'author': (pr.get('user') or {}).get('login'),
        'head_ref': pr['head']['ref'],
        'changed_files': [f['filename'] for f in files],
        'commit_message': '\n'.join(c['commit']['message'] for c in commits),
        'commits': [{'author': (c.get('author') or {}).get('login'),
                     'committer': (c.get('committer') or {}).get('login'),
                     'verified': c['commit']['verification']['verified']} for c in commits],
        'check_runs': normalized_checks,
    }
    return decide(evidence)['eligible']


def zero_risk_fast_path(pr, files, checks):
    """Allow pure docs, _archive, or test-only PRs to skip Claude review after green CI."""
    if pr.get('draft') or not files:
        return False
    if pr.get('changed_files') is not None and len(files) != pr.get('changed_files'):
        return False
    head = pr['head']['sha']
    if not required_ci_runs(checks, head):
        return False
    for f in files:
        names = [f.get('filename') or '']
        if f.get('previous_filename'):
            names.append(f['previous_filename'])
        for name in names:
            if not name or name in GOVERNANCE_OR_GATE_DOCS:
                return False
            if SENSITIVE_ZERO_RISK_BLOCK.search(name):
                return False
            if not ZERO_RISK_PATH.search(name):
                return False
    return True


def dependency_clearance(number, head):
    pr, reviews, comments = snapshot(number)
    if pr['head']['sha'] != head or (pr.get('user') or {}).get('login') != 'dependabot[bot]':
        return False
    # Existing negative/ambiguous review never gets hidden by the fast path.
    if reviews or comments:
        from review_policy import events
        if events(reviews, comments, head):
            return verdict(reviews, comments, head) == 'clean'
    path = f"repos/{os.environ['REPO']}/pulls/{int(number)}"
    files = rows(path + '/files?per_page=100')
    commits = rows(path + '/commits?per_page=100')
    checks = [c for page in read(f"repos/{os.environ['REPO']}/commits/{head}/check-runs?per_page=100")
              for c in page['check_runs']]
    current, = read(path)
    return current['head']['sha'] == head and dependency_fast_path(pr, files, commits, checks)


def zero_risk_clearance(number, head):
    repo = os.environ.get('REPO')
    if not repo:
        return False
    pr, reviews, comments = snapshot(number)
    if pr['head']['sha'] != head or pr.get('draft'):
        return False
    head_repo = (pr.get('head', {}).get('repo') or {}).get('full_name')
    if head_repo and head_repo != repo:
        return False
    # Existing negative/ambiguous review never gets hidden by the fast path.
    if reviews or comments:
        from review_policy import events
        if events(reviews, comments, head):
            return verdict(reviews, comments, head) == 'clean'
    path = f"repos/{os.environ['REPO']}/pulls/{int(number)}"
    files = rows(path + '/files?per_page=100')
    checks = [c for page in read(f"repos/{os.environ['REPO']}/commits/{head}/check-runs?per_page=100")
              for c in page['check_runs']]
    current, = read(path)
    return current['head']['sha'] == head and zero_risk_fast_path(pr, files, checks)


def fast_path_clearance(number, head):
    return dependency_clearance(number, head) or zero_risk_clearance(number, head)


def load(path):
    path = Path(path).resolve(strict=True)
    sys.path.insert(0, str(path.parent))
    spec = importlib.util.spec_from_file_location('caller_policy', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def dispatch_fix(path, number):
    """Restore the review-to-fix route through the caller's trusted planner.

    Only same-repo Codex issue branches with a fresh blocked verdict qualify.
    The planner checks owner scope, existing round evidence and a hard cap of 1;
    builder prepare/publish recheck that evidence under their concurrency lock.
    """
    pr, reviews, comments = snapshot(number)
    head = pr['head']['sha']
    from review_policy import verdict as latest_verdict
    repo = os.environ['REPO']
    if (latest_verdict(reviews, comments, head) != 'blocked'
            or not re.fullmatch(r'codex/issue-[0-9]+', pr['head']['ref'])
            or (pr['head'].get('repo') or {}).get('full_name') != repo):
        return False
    planner = load(Path(path).with_name('codex_build.py'))
    evidence = planner.gather(repo, number)
    if evidence[0]['head']['sha'] != head or planner.fix_plan(*evidence, cap=1)['action'] != 'fix':
        return False
    current, reviews, comments = snapshot(number)
    if current['head']['sha'] != head or latest_verdict(reviews, comments, head) != 'blocked':
        return False
    repository, = read(f'repos/{repo}')
    subprocess.run(['gh', 'workflow', 'run', 'codex-build.yml', '--repo', repo,
                    '--ref', repository['default_branch'], '-f', f'fix_pr={number}', '-f', 'batch=false'],
                   check=True, timeout=60)
    return True


def main():
    mode, path, *args = sys.argv[1:]
    caller = load(path)
    if mode == 'gate':
        if not callable(getattr(caller, 'check_claude', None)):
            raise ValueError('Unsupported caller gate interface')
        def check(reviews, comments, head):
            state = verdict(reviews, comments, head)
            if state == 'clean' or (state == 'unknown' and fast_path_clearance(os.environ['PR_NUMBER'], head)):
                return
            if state == 'blocked':
                raise caller.GateBlock('Final current-head Claude verdict is blocked',
                                       'failed', 'claude_changes')
            raise caller.GateBlock('Final current-head Claude verdict is ' + state,
                                   'waiting', 'review_missing')
        caller.check_claude = check
        caller.run_gate()
    elif mode == 'merge':
        if not callable(getattr(caller, 'verdict', None)):
            raise ValueError('Unsupported caller merge interface')
        def merge_verdict(reviews, comments, head):
            state = verdict(reviews, comments, head)
            number = os.environ.get('PR')
            # A sweep without a PR number retains normal review requirements.
            if state == 'unknown' and number and fast_path_clearance(number, head):
                return 'clean'
            return state
        caller.verdict = merge_verdict
        caller.main()
    elif mode == 'labels':
        if not callable(getattr(caller, 'reconcile', None)):
            raise ValueError('Unsupported caller label interface')
        caller.verdict = verdict
        number = int(os.environ['PR'])
        state = caller.reconcile(number)
        print(state)
        if state == 'blocked':
            dispatch_fix(path, number)
    else:
        raise ValueError('Unsupported policy mode')


if __name__ == '__main__':
    main()
