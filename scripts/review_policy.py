"""Read-only, exact-head Claude evidence. Never grants owner approval."""
import json
import os
import re
import subprocess
from datetime import datetime


def trusted(item):
    user = item.get('user') or {}
    return user.get('login') == 'claude[bot]' and user.get('type') == 'Bot'


def events(reviews, comments, head):
    result = []
    for item in reviews + comments:
        if not trusted(item):
            continue
        body = item.get('body') or ''
        markers = re.findall(r'^Reviewed commit: ([a-f0-9]{40})\s*$', body, re.M)
        if item.get('commit_id'):
            if item['commit_id'] != head:
                continue
        elif markers != [head]:
            continue
        state = item.get('state', 'COMMENTED')
        clean = bool(re.search(r'^No changes are requested\.(?: This is fine to merge\.)?\s*$', body, re.M))
        block = bool(re.search(r'^Changes requested\.\s*$', body, re.M))
        verdict = 'unknown'
        if state == 'CHANGES_REQUESTED' or block:
            verdict = 'blocked'
        elif state == 'APPROVED' or (state == 'COMMENTED' and clean):
            verdict = 'clean'
        if state == 'DISMISSED' or (markers and markers != [head]) or (clean and block):
            verdict = 'unknown'
        stamp = item.get('submitted_at') or item.get('created_at')
        if stamp:
            result.append((datetime.fromisoformat(stamp.replace('Z', '+00:00')), int(item.get('id', 0)), verdict))
    return result


def verdict(reviews, comments, head):
    """The final trusted head-bound verdict wins, including unknown/dismissal."""
    rows = events(reviews, comments, head)
    # Review and issue-comment IDs are unrelated sequences. At equal timestamps
    # choose the stricter verdict, never the larger ID's potentially clean one.
    rank = {'clean': 0, 'unknown': 1, 'blocked': 2}
    return max(rows, key=lambda row: (row[0], rank[row[2]]))[2] if rows else 'unknown'


def read(path):
    return json.loads(subprocess.check_output(
        ['gh', 'api', '--paginate', '--slurp', path], text=True, timeout=60))


def rows(path):
    pages = read(path)
    if not all(isinstance(page, list) for page in pages):
        raise ValueError('Incomplete list evidence')
    return [row for page in pages for row in page]


def snapshot(number):
    repo = os.environ['REPO']
    if not re.fullmatch(r'[\w.-]+/[\w.-]+', repo):
        raise ValueError('Invalid repository')
    path = f'repos/{repo}/pulls/{int(number)}'
    pr, = read(path)
    reviews = rows(path + '/reviews?per_page=100')
    comments = rows(f'repos/{repo}/issues/{int(number)}/comments?per_page=100')
    current, = read(path)
    if current['head']['sha'] != pr['head']['sha'] or current['state'] != 'open':
        raise ValueError('Head moved or PR closed')
    return current, reviews, comments


def main():
    pr, reviews, comments = snapshot(os.environ['PR'])
    head = pr['head']['sha']
    expected = os.environ.get('WANT_SHA')
    if expected and expected != head:
        raise ValueError('Event head moved; rerun against the new head')
    if os.environ.get('RESOLVE_PR') == '1' and (pr.get('draft')
            or pr.get('base', {}).get('ref') != 'main'
            or (pr.get('head', {}).get('repo') or {}).get('full_name') != os.environ['REPO']):
        raise ValueError('Dispatch requires a non-draft same-repository PR to main')
    # Only a final clean verdict dedups. Blocked, dismissed or ambiguous evidence
    # must allow an explicitly dispatched re-review on the unchanged head.
    reviewed = verdict(reviews, comments, head) == 'clean'
    if not reviewed:
        from run_policy import dependency_clearance
        reviewed = dependency_clearance(os.environ['PR'], head)
    with open(os.environ['GITHUB_OUTPUT'], 'a') as out:
        out.write(f"run={'false' if reviewed else 'true'}\n")
        out.write(f"head_sha={head}\n")
        out.write(f"number={int(os.environ['PR'])}\n")
        out.write(f"verdict={verdict(reviews, comments, head)}\n")


if __name__ == '__main__':
    main()
