"""Offline checks for workflow YAML parsing, caller/self-caller permissions, and self-review startup safety."""
from __future__ import annotations

from pathlib import Path
import re
import shutil
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]

PERMISSION_RANK = {
    'none': 0,
    'read': 1,
    'write': 2,
}

KNOWN_SCOPES = frozenset({
    'actions',
    'artifact-metadata',
    'attestations',
    'checks',
    'contents',
    'deployments',
    'discussions',
    'id-token',
    'issues',
    'models',
    'packages',
    'pages',
    'pull-requests',
    'repository-projects',
    'security-events',
    'statuses',
})

REUSABLE_USES_RE = re.compile(
    r'^(?:\./|agallardo55/cmig-workflows/)(\.github/workflows/[^@\s]+\.ya?ml)(?:@[^\s]+)?$'
)


def workflow_files(repo_root: Path) -> list[Path]:
    """Return every workflow and caller-template YAML file in deterministic order."""
    paths: list[Path] = []
    for base in (repo_root / '.github' / 'workflows', repo_root / 'templates'):
        if not base.exists():
            continue
        for ext in ('*.yml', '*.yaml'):
            paths.extend(base.rglob(ext))
    return sorted(set(paths))


def normalize_permissions(raw, context: str):
    """Validate and normalize a GitHub Actions permissions block."""
    if raw is None:
        return None
    if isinstance(raw, str):
        if raw in ('read-all', 'write-all'):
            return raw
        raise ValueError(f'{context}: unsupported permissions shorthand {raw!r}')
    if not isinstance(raw, dict):
        raise ValueError(f'{context}: permissions must be a mapping or read-all/write-all, got {type(raw).__name__}')
    normalized: dict[str, str] = {}
    for scope, level in raw.items():
        if scope not in KNOWN_SCOPES:
            raise ValueError(f'{context}: unknown permission scope {scope!r}')
        if level not in PERMISSION_RANK:
            raise ValueError(f'{context}: invalid permission level {level!r} for {scope!r}')
        normalized[scope] = level
    return normalized


def parse_workflow_yaml(path: Path) -> dict:
    """Parse a workflow or caller template YAML file and validate basic structure."""
    try:
        data = yaml.safe_load(path.read_text(encoding='utf-8'))
    except yaml.YAMLError as exc:
        raise ValueError(f'{path}: invalid YAML: {exc}') from exc
    if not isinstance(data, dict):
        raise ValueError(f'{path}: workflow root must be a YAML mapping')
    if True in data:
        data['on'] = data.pop(True)
    if 'on' not in data or data['on'] is None:
        raise ValueError(f'{path}: missing trigger "on:"')
    jobs = data.get('jobs')
    if not isinstance(jobs, dict) or not jobs:
        raise ValueError(f'{path}: missing non-empty "jobs:" mapping')
    normalize_permissions(data.get('permissions'), str(path))
    for job_id, job in jobs.items():
        if not isinstance(job, dict):
            raise ValueError(f'{path} (job {job_id}): job definition must be a mapping')
        normalize_permissions(job.get('permissions'), f'{path} (job {job_id})')
    return data


def _level_for_scope(perms, scope: str) -> str:
    if perms == 'write-all':
        return 'write'
    if perms == 'read-all':
        return 'read'
    if perms is None:
        return 'none'
    return perms.get(scope, 'none')


def _merge_required(acc: dict[str, str], perms) -> None:
    if perms is None:
        return
    if perms == 'write-all':
        for scope in KNOWN_SCOPES:
            acc[scope] = 'write'
        return
    if perms == 'read-all':
        for scope in KNOWN_SCOPES:
            if PERMISSION_RANK['read'] > PERMISSION_RANK[acc.get(scope, 'none')]:
                acc[scope] = 'read'
        return
    for scope, level in perms.items():
        if PERMISSION_RANK[level] > PERMISSION_RANK[acc.get(scope, 'none')]:
            acc[scope] = level


def required_permissions(workflow_path: Path, repo_root: Path, seen: frozenset[Path] = frozenset()) -> dict[str, str]:
    """Compute the minimum permission envelope required by a reusable workflow."""
    resolved = workflow_path.resolve()
    if resolved in seen:
        raise ValueError(f'Cycle detected in reusable workflow calls at {workflow_path}')
    next_seen = seen | {resolved}

    doc = parse_workflow_yaml(workflow_path)
    triggers = doc['on']
    has_workflow_call = (
        triggers == 'workflow_call'
        or (isinstance(triggers, list) and 'workflow_call' in triggers)
        or (isinstance(triggers, dict) and 'workflow_call' in triggers)
    )
    if not has_workflow_call:
        raise ValueError(f'{workflow_path}: called target does not declare on.workflow_call')

    top_perms = normalize_permissions(doc.get('permissions'), str(workflow_path))
    required: dict[str, str] = {}
    _merge_required(required, top_perms)

    for job_id, job in doc['jobs'].items():
        job_perms = normalize_permissions(job.get('permissions'), f'{workflow_path} (job {job_id})')
        effective = job_perms if job_perms is not None else top_perms
        _merge_required(required, effective)

        uses = job.get('uses')
        if isinstance(uses, str):
            match = REUSABLE_USES_RE.fullmatch(uses.strip())
            if match:
                nested_target = repo_root / match.group(1)
                _merge_required(required, required_permissions(nested_target, repo_root, next_seen))

    return {scope: level for scope, level in required.items() if PERMISSION_RANK[level] > 0}


def find_permission_shortfalls(repo_root: Path) -> tuple[list[str], list[tuple[Path, str, Path]]]:
    """Check every caller template and self-caller against its reusable target's required permissions."""
    errors: list[str] = []
    checked_edges: list[tuple[Path, str, Path]] = []

    for wf_path in workflow_files(repo_root):
        doc = parse_workflow_yaml(wf_path)
        top_perms = normalize_permissions(doc.get('permissions'), str(wf_path))
        rel_caller = wf_path.relative_to(repo_root)

        for job_id, job in doc['jobs'].items():
            uses = job.get('uses')
            if not isinstance(uses, str) or not uses.strip():
                continue
            match = REUSABLE_USES_RE.fullmatch(uses.strip())
            if not match:
                continue

            target_rel = Path(match.group(1))
            target_path = repo_root / target_rel
            if not target_path.exists():
                errors.append(f'{rel_caller} (job {job_id}): reusable target {target_rel} does not exist')
                continue

            checked_edges.append((rel_caller, job_id, target_rel))
            req = required_permissions(target_path, repo_root)

            # In GitHub Actions, job-level permissions on a reusable-workflow caller replace
            # workflow-level permissions; omitting job-level inherits workflow-level permissions.
            job_perms = normalize_permissions(job.get('permissions'), f'{rel_caller} (job {job_id})')
            granted = job_perms if job_perms is not None else (top_perms if top_perms is not None else {})

            for scope, req_level in sorted(req.items()):
                granted_level = _level_for_scope(granted, scope)
                if PERMISSION_RANK[granted_level] < PERMISSION_RANK[req_level]:
                    errors.append(
                        f'{rel_caller} (job {job_id}) -> {target_rel}: '
                        f'permission {scope!r} granted {granted_level!r} < required {req_level!r}'
                    )

    return errors, checked_edges


def check_self_review_startup_safety(workflow_path: Path) -> list[str]:
    """Ensure self-review.yml avoids public-repo pull_request_target startup_failure."""
    errors: list[str] = []
    doc = parse_workflow_yaml(workflow_path)
    triggers = doc['on']
    if not isinstance(triggers, dict):
        return [f'{workflow_path}: expected mapping trigger']
    if 'pull_request_target' in triggers:
        errors.append(
            f'{workflow_path}: uses pull_request_target, which GitHub blocks by default on '
            'public repositories with startup_failure'
        )
    pr_trigger = triggers.get('pull_request')
    if not isinstance(pr_trigger, dict):
        errors.append(f'{workflow_path}: must trigger on pull_request')
    else:
        types = set(pr_trigger.get('types') or [])
        missing_types = {'opened', 'synchronize', 'reopened', 'ready_for_review'} - types
        if missing_types:
            errors.append(f'{workflow_path}: pull_request missing event types {sorted(missing_types)}')
    if 'workflow_dispatch' not in triggers:
        errors.append(f'{workflow_path}: must retain workflow_dispatch fallback')
    job = doc['jobs'].get('claude-review')
    if not isinstance(job, dict):
        errors.append(f'{workflow_path}: missing claude-review job')
    else:
        job_if = str(job.get('if', ''))
        if '!github.event.pull_request.draft' not in job_if:
            errors.append(f'{workflow_path}: claude-review must skip draft PRs')
        if 'github.event.pull_request.head.repo.full_name == github.repository' not in job_if:
            errors.append(f'{workflow_path}: claude-review must restrict automatic runs to same-repo PRs')
    return errors


class WorkflowYamlAndPermissionEnvelopeTests(unittest.TestCase):
    def test_all_workflows_and_templates_parse_as_valid_yaml(self):
        files = workflow_files(ROOT)
        self.assertTrue(files, 'Expected workflow and caller template files to exist')
        for path in files:
            with self.subTest(path=str(path.relative_to(ROOT))):
                doc = parse_workflow_yaml(path)
                self.assertIn('on', doc)
                self.assertTrue(doc['jobs'])

    def test_all_caller_templates_and_self_callers_cover_required_permissions(self):
        errors, edges = find_permission_shortfalls(ROOT)
        self.assertEqual(errors, [], '\n'.join(errors))
        callers = {caller for caller, _, _ in edges}
        # Confirm both self-callers (.github/workflows/*) and caller templates (templates/*) were checked.
        self.assertIn(Path('.github/workflows/pr-gates.yml'), callers)
        self.assertIn(Path('templates/callers/pr-gates.yml'), callers)
        self.assertIn(Path('templates/callers/auto-merge.yml'), callers)
        self.assertIn(Path('templates/callers/codex-build.yml'), callers)
        self.assertIn(Path('templates/callers/db-migrations-d1.yml'), callers)
        self.assertIn(Path('templates/callers/db-migrations-supabase.yml'), callers)
        self.assertIn(Path('templates/vision-callers/vision-draft-pr-notice.yml'), callers)
        self.assertIn(Path('templates/vision-callers/vision-pr-outcome-notice.yml'), callers)
        self.assertIn(Path('templates/vision-callers/vision-pr-watchdog-notice.yml'), callers)

    def test_self_review_avoids_public_repo_pull_request_target_startup_failure(self):
        errors = check_self_review_startup_safety(ROOT / '.github/workflows/self-review.yml')
        self.assertEqual(errors, [], '\n'.join(errors))


class PermissionAndYamlFailureDetectionTests(unittest.TestCase):
    """Prove offline checks fail on broken caller/self-caller permissions, invalid YAML, and broken self-review."""

    def _copy_repo_workflows(self, tmpdir: Path) -> Path:
        shutil.copytree(ROOT / '.github' / 'workflows', tmpdir / '.github' / 'workflows')
        shutil.copytree(ROOT / 'templates', tmpdir / 'templates')
        return tmpdir

    def test_fails_when_caller_template_grants_statuses_read_where_write_required(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._copy_repo_workflows(Path(tmp))
            caller = repo / 'templates' / 'callers' / 'pr-gates.yml'
            original = caller.read_text(encoding='utf-8')
            self.assertIn('statuses: write', original)
            caller.write_text(original.replace('statuses: write', 'statuses: read', 1), encoding='utf-8')

            errors, _ = find_permission_shortfalls(repo)
            self.assertTrue(errors, 'Expected permission shortfall for statuses: read vs write')
            joined = '\n'.join(errors)
            self.assertIn('templates/callers/pr-gates.yml', joined)
            self.assertIn("'statuses'", joined)
            self.assertIn("granted 'read' < required 'write'", joined)

    def test_fails_when_caller_template_omits_required_permission_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._copy_repo_workflows(Path(tmp))
            caller = repo / 'templates' / 'callers' / 'codex-build.yml'
            data = parse_workflow_yaml(caller)
            del data['permissions']['id-token']
            caller.write_text(yaml.safe_dump(data, sort_keys=False), encoding='utf-8')

            errors, _ = find_permission_shortfalls(repo)
            joined = '\n'.join(errors)
            self.assertIn('templates/callers/codex-build.yml', joined)
            self.assertIn("'id-token'", joined)
            self.assertIn("granted 'none' < required 'write'", joined)

    def test_fails_when_caller_template_omits_permissions_block_entirely(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._copy_repo_workflows(Path(tmp))
            caller = repo / 'templates' / 'callers' / 'db-migrations-d1.yml'
            data = parse_workflow_yaml(caller)
            del data['permissions']
            caller.write_text(yaml.safe_dump(data, sort_keys=False), encoding='utf-8')

            errors, _ = find_permission_shortfalls(repo)
            joined = '\n'.join(errors)
            self.assertIn('templates/callers/db-migrations-d1.yml', joined)
            self.assertIn("'contents'", joined)
            self.assertIn("granted 'none' < required 'read'", joined)

    def test_fails_when_self_caller_grants_fewer_permissions_than_nested_reusable(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._copy_repo_workflows(Path(tmp))
            pr_gates = repo / '.github' / 'workflows' / 'pr-gates.yml'
            data = parse_workflow_yaml(pr_gates)
            data['jobs']['auto-merge']['permissions']['contents'] = 'read'
            pr_gates.write_text(yaml.safe_dump(data, sort_keys=False), encoding='utf-8')

            errors, _ = find_permission_shortfalls(repo)
            joined = '\n'.join(errors)
            self.assertIn('.github/workflows/pr-gates.yml (job auto-merge) -> .github/workflows/auto-merge.yml', joined)
            self.assertIn("'contents'", joined)
            self.assertIn("granted 'read' < required 'write'", joined)

    def test_fails_when_workflow_yaml_does_not_parse(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / 'broken.yml'
            bad.write_text('name: broken\non: [pull_request\njobs:\n  ci: {runs-on: ubuntu-latest}\n', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'invalid YAML'):
                parse_workflow_yaml(bad)

    def test_fails_when_self_review_uses_pull_request_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            broken = Path(tmp) / 'self-review.yml'
            broken.write_text(
                'name: broken\n'
                'on:\n'
                '  pull_request_target:\n'
                '    types: [opened, synchronize, reopened, ready_for_review]\n'
                '  workflow_dispatch:\n'
                'jobs:\n'
                '  claude-review:\n'
                "    if: \"!github.event.pull_request.draft && github.event.pull_request.head.repo.full_name == github.repository\"\n"
                '    runs-on: ubuntu-latest\n'
                '    steps: []\n',
                encoding='utf-8',
            )
            errors = check_self_review_startup_safety(broken)
            self.assertTrue(errors)
            self.assertIn('pull_request_target', '\n'.join(errors))


if __name__ == '__main__':
    unittest.main()
