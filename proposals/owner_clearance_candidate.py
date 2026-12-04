"""Quarantined old proposal for review only. NEVER imported by a workflow."""
from datetime import datetime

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


def unsafe_pat_candidate(pr, files, commit, events):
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



def owner_approved_instruction(*args, **kwargs):
    # No runtime flag can enable this; secure identity/head binding must be designed first.
    return False
