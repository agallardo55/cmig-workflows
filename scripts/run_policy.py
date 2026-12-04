"""Adapt trusted caller helpers to the shared release policy, never PR code.

The caller's full controller, lane classifier, CI and stop checks still run.
Unsupported helper interfaces fail closed. No GitHub protection is bypassed.
"""
import importlib.util
import os
from pathlib import Path
import sys
from datetime import datetime

from review_policy import read, rows, snapshot, verdict
from dependabot_eligibility import decide

INSTRUCTION_PATHS = {
    'AGENTS.md', 'CLAUDE.md', 'AGENT-LOCAL-NOTES.md', 'CLAUDE-LOCAL-NOTES.md',
    'DECISIONS-LOG.md', 'scripts/test_agent_docs_sync.py',
    'scripts/test_claude_builder.py', 'test/agent-docs-sync.test.js',
}
OWNER_STOPS = {'needs:adam', 'adam:needed'}
HARD_STOPS = {'claude:changes', 'blocked', 'needs-decision'}


def instruction_only(files):
    if not files:
        return False
    for item in files:
        if not item.get('filename'):
            return False
        for path in (item['filename'], item.get('previous_filename')):
            if path is None:
                continue
            if (not isinstance(path, str) or path.startswith('/')
                    or any(p in ('', '.', '..') for p in path.split('/'))):
                return False
            if path not in INSTRUCTION_PATHS and not (
                    path.startswith('_archive/agent-instructions/') and path.endswith('.md')):
                return False
    return True


def owner_approved_instruction(pr, files, commit, events):
    """Narrow label-stop clearance, not code review or merge authorization."""
    labels = {l['name'] for l in pr.get('labels', [])}
    if (not OWNER_STOPS & labels or HARD_STOPS & labels
            or 'approved-sensitive' not in labels
            or len(files) != pr.get('changed_files') or not instruction_only(files)
            or commit.get('sha') != pr['head']['sha']):
        return False
    dates = [(commit.get('commit', {}).get(kind) or {}).get('date')
             for kind in ('author', 'committer')]
    if not all(dates):
        return False
    stamp = lambda value: datetime.fromisoformat(value.replace('Z', '+00:00'))
    head_time = max(map(stamp, dates))
    changes = [e for e in events if e.get('event') in ('labeled', 'unlabeled')
               and (e.get('label') or {}).get('name') == 'approved-sensitive']
    if not changes:
        return False
    latest = max(changes, key=lambda e: (stamp(e['created_at']), int(e['id'])))
    actor = latest.get('actor') or {}
    return (latest['event'] == 'labeled' and actor.get('login') == 'agallardo55'
            and actor.get('type') == 'User' and stamp(latest['created_at']) >= head_time)


def owner_clearance(pr):
    repo = os.environ['REPO']
    number = int(pr['number'])
    path = f'repos/{repo}/pulls/{number}'
    head = pr['head']['sha']
    files = rows(path + '/files?per_page=100')
    commit, = read(f'repos/{repo}/commits/{head}')
    events = rows(f'repos/{repo}/issues/{number}/events?per_page=100')
    current, = read(path)
    if (current['state'] != 'open' or current['head']['sha'] != head
            or current.get('labels') != pr.get('labels')):
        return False
    return owner_approved_instruction(current, files, commit, events)


def dependency_fast_path(pr, files, commits, checks):
    head = pr['head']['sha']
    # Only exact-head GitHub Actions evidence; missing or pending CI blocks.
    ci = [c for c in checks if c.get('head_sha') == head
          and (c.get('app') or {}).get('slug') == 'github-actions'
          and c.get('name') == 'ci']
    if (not ci or max(ci, key=lambda c: c['id']).get('conclusion') != 'success'
            or max(ci, key=lambda c: c['id']).get('status') != 'completed'):
        return False
    if len(files) != pr.get('changed_files') or len(commits) != pr.get('commits'):
        return False
    if any(f.get('previous_filename') or f['filename'].startswith(('.github/', 'workflows/')) for f in files):
        return False
    evidence = {
        'author': (pr.get('user') or {}).get('login'),
        'head_ref': pr['head']['ref'],
        'changed_files': [f['filename'] for f in files],
        'commit_message': '\n'.join(c['commit']['message'] for c in commits),
        'commits': [{'author': (c.get('author') or {}).get('login'),
                     'committer': (c.get('committer') or {}).get('login'),
                     'verified': c['commit']['verification']['verified']} for c in commits],
        'check_runs': [max(ci, key=lambda c: c['id'])],
    }
    return decide(evidence)['eligible']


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


def load(path):
    path = Path(path).resolve(strict=True)
    sys.path.insert(0, str(path.parent))
    spec = importlib.util.spec_from_file_location('caller_policy', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main():
    mode, path, *args = sys.argv[1:]
    caller = load(path)
    if mode == 'gate':
        if not callable(getattr(caller, 'check_claude', None)):
            raise ValueError('Unsupported caller gate interface')
        def check(reviews, comments, head):
            state = verdict(reviews, comments, head)
            if state == 'clean' or (state == 'unknown' and dependency_clearance(os.environ['PR_NUMBER'], head)):
                return
            raise caller.GateBlock('Final current-head Claude verdict is ' + state,
                                   'failed', 'claude_changes' if state == 'blocked' else 'review_missing')
        caller.check_claude = check
        original_labels = caller.check_labels
        def check_labels(pr, *args, **kwargs):
            names = {label['name'] for label in pr.get('labels', [])}
            if OWNER_STOPS & names and not HARD_STOPS & names and owner_clearance(pr):
                # Never remove live labels. Only this gate invocation recognizes
                # the owner's exact-head authorization for the allowlisted diff.
                pr = dict(pr, labels=[l for l in pr['labels'] if l['name'] not in OWNER_STOPS])
            return original_labels(pr, *args, **kwargs)
        caller.check_labels = check_labels
        caller.run_gate()
    elif mode == 'merge':
        if not callable(getattr(caller, 'verdict', None)):
            raise ValueError('Unsupported caller merge interface')
        def merge_verdict(reviews, comments, head):
            state = verdict(reviews, comments, head)
            number = os.environ.get('PR')
            # A sweep without a PR number retains normal review requirements.
            if state == 'unknown' and number and dependency_clearance(number, head):
                return 'clean'
            return state
        caller.verdict = merge_verdict
        caller.main()
    elif mode == 'labels':
        if not callable(getattr(caller, 'reconcile', None)):
            raise ValueError('Unsupported caller label interface')
        caller.verdict = verdict
        # Reconcile only. Fix dispatch belongs to the existing gated planner;
        # repeated review/approval events must not start another model round.
        print(caller.reconcile(int(os.environ['PR'])))
    else:
        raise ValueError('Unsupported policy mode')


if __name__ == '__main__':
    main()
