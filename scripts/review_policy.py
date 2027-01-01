"""Read-only, exact-head Claude evidence. Never grants owner approval."""
import json
import os
import re
import subprocess
from datetime import datetime


FALLBACK_BOT = 'github-actions[bot]'
FALLBACK_MARKER = re.compile(
    r'<!--\s*cmig-fallback-review\s+provider=(?:anthropic-api|openai-codex|gemini)\s+head=([a-f0-9]{40})\s*-->'
)
FALLBACK_MARKER_LEADING = re.compile(
    r'\A<!--\s*cmig-fallback-review\s+provider=(?:anthropic-api|openai-codex|gemini)\s+head=([a-f0-9]{40})\s*-->(?:\r?\n|\Z)'
)


def trusted_reviewer_logins():
    raw = os.environ.get('TRUSTED_REVIEWER_BOTS', 'claude[bot]')
    logins = {s.strip() for s in raw.split(',') if s.strip()}
    return logins or {'claude[bot]'}


def is_primary_trusted(item):
    user = item.get('user') or {}
    login = user.get('login')
    return user.get('type') == 'Bot' and login != FALLBACK_BOT and login in trusted_reviewer_logins()


def is_fallback_trusted(item, head=None):
    user = item.get('user') or {}
    if user.get('type') != 'Bot' or user.get('login') != FALLBACK_BOT:
        return False
    body = item.get('body') or ''
    matches = FALLBACK_MARKER.findall(body)
    leading = FALLBACK_MARKER_LEADING.match(body)
    return bool(len(matches) == 1 and leading and (head is None or leading.group(1) == head))


def trusted(item, head=None):
    return is_primary_trusted(item) or is_fallback_trusted(item, head)


def _collect_events(reviews, comments, head, *, primary_only=False):
    result = []
    for item in reviews + comments:
        if primary_only:
            if not is_primary_trusted(item):
                continue
        elif not trusted(item, head):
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


def events(reviews, comments, head):
    return _collect_events(reviews, comments, head, primary_only=False)


def primary_verdict(reviews, comments, head):
    """Newest exact-head verdict from primary trusted reviewers (e.g. claude[bot]), or None."""
    rows = _collect_events(reviews, comments, head, primary_only=True)
    if not rows:
        return None
    rank = {'clean': 0, 'unknown': 1, 'blocked': 2}
    return max(rows, key=lambda row: (row[0], rank[row[2]]))[2]


def verdict(reviews, comments, head):
    """The final trusted head-bound verdict wins, except a backup comment can never
    weaken a primary reviewer's newest exact-head blocked or dismissed/unclear verdict."""
    rows = events(reviews, comments, head)
    # Review and issue-comment IDs are unrelated sequences. At equal timestamps
    # choose the stricter verdict, never the larger ID's potentially clean one.
    rank = {'clean': 0, 'unknown': 1, 'blocked': 2}
    combined = max(rows, key=lambda row: (row[0], rank[row[2]]))[2] if rows else 'unknown'
    primary = primary_verdict(reviews, comments, head)
    if primary is not None and rank[primary] > rank[combined]:
        return primary
    return combined


def blocked_heads(reviews, comments):
    """Distinct commit SHAs whose final trusted verdict is blocked."""
    heads = set()
    for item in reviews + comments:
        if not trusted(item):
            continue
        if item.get('commit_id'):
            heads.add(item['commit_id'])
        else:
            markers = re.findall(r'^Reviewed commit: ([a-f0-9]{40})\s*$', item.get('body') or '', re.M)
            if len(markers) == 1 and trusted(item, markers[0]):
                heads.add(markers[0])
    return {h for h in heads if verdict(reviews, comments, h) == 'blocked'}


def max_review_rounds():
    raw = (os.environ.get('MAX_REVIEW_ROUNDS') or os.environ.get('CLAUDE_MAX_REVIEW_ROUNDS') or '2').strip()
    try:
        val = int(raw)
    except ValueError:
        return 2
    return max(1, min(3, val))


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
    # must allow an explicitly dispatched re-review on the unchanged head, up to
    # CLAUDE_MAX_REVIEW_ROUNDS distinct blocked heads.
    current_verdict = verdict(reviews, comments, head)
    reviewed = current_verdict == 'clean'
    cap_reached = False
    fast_path = False
    if not reviewed:
        prior_blocked = blocked_heads(reviews, comments)
        if len(prior_blocked) >= max_review_rounds():
            cap_reached = True
        else:
            from run_policy import dependency_clearance, zero_risk_clearance
            fast_path = dependency_clearance(os.environ['PR'], head) or zero_risk_clearance(os.environ['PR'], head)
            reviewed = fast_path
    should_run = (not reviewed) and (not cap_reached)
    with open(os.environ['GITHUB_OUTPUT'], 'a') as out:
        out.write(f"run={'true' if should_run else 'false'}\n")
        out.write(f"head_sha={head}\n")
        out.write(f"number={int(os.environ['PR'])}\n")
        out.write(f"verdict={current_verdict}\n")
        out.write(f"round_cap_reached={'true' if cap_reached else 'false'}\n")
        out.write(f"fast_path={'true' if fast_path else 'false'}\n")


if __name__ == '__main__':
    main()
