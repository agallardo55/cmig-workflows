"""Offline contract and mocked runtime tests for reusable Vision Phases 1-3 workflows."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import sys
import textwrap
import types
import unittest
from unittest import mock

import yaml


ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
CALLERS = ROOT / "templates" / "vision-callers"

TEST_REPO = "agallardo55/cmig-os"
SYNTHETIC_HOST = "api2.cursor.sh"
SYNTHETIC_URL = f"https://{SYNTHETIC_HOST}/v1/synthetic-vision-hook-0000"
SYNTHETIC_SHA256 = hashlib.sha256(SYNTHETIC_URL.encode("ascii")).hexdigest()
SYNTHETIC_KEY = "test-bearer-placeholder-value"
SYNTHETIC_GH_TOKEN = "test-github-token-placeholder"
SHA40 = "a" * 40
NOW = datetime(2026, 12, 25, 22, 0, 0, tzinfo=timezone.utc)


def _load_yaml(path: Path) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if True in data:
        data["on"] = data.pop(True)
    return data


def _extract_inline_module(workflow_name: str, marker: str, end_marker: str) -> types.ModuleType:
    path = WORKFLOWS / workflow_name
    text = path.read_text(encoding="utf-8")
    start = text.index(marker) + len(marker)
    end = text.rindex(end_marker)
    source = textwrap.dedent(text[start:end])
    mod_name = workflow_name.replace("-", "_").replace(".yml", "_inline")
    mod = types.ModuleType(mod_name)
    sys.modules[mod_name] = mod
    exec(compile(source, str(path), "exec"), mod.__dict__)
    return mod


class _FakeHTTPResponse:
    def __init__(self, status: int = 200) -> None:
        self.status = status

    def close(self) -> None:
        pass


class VisionReusableContractsTest(unittest.TestCase):
    def test_reusable_workflows_are_workflow_call_only_zero_checkout_and_no_hardcoded_repo(self) -> None:
        for name in (
            "vision-draft-pr-notice.yml",
            "vision-pr-outcome-notice.yml",
            "vision-pr-watchdog-notice.yml",
        ):
            path = WORKFLOWS / name
            text = path.read_text(encoding="utf-8")
            doc = _load_yaml(path)
            self.assertEqual(set(doc["on"]), {"workflow_call"}, name)
            self.assertNotIn("actions/checkout", text, name)
            self.assertNotIn("agallardo55/agentic-cms", text, name)
            self.assertNotIn("contents: write", text, name)
            self.assertNotIn("pull-requests: write", text, name)
            self.assertIn("Infisical/secrets-action@d2e351f16c6ca20d17c85e6c992e04bdeb64e87d", text, name)
            self.assertIn("id-token: write", text, name)
            self.assertNotIn("secrets", doc["on"]["workflow_call"], name)

    def test_vision_caller_templates_are_short_kill_switched_and_version_pinned(self) -> None:
        for name in (
            "vision-draft-pr-notice.yml",
            "vision-pr-outcome-notice.yml",
            "vision-pr-watchdog-notice.yml",
        ):
            path = CALLERS / name
            lines = path.read_text(encoding="utf-8").splitlines()
            self.assertLessEqual(len(lines), 15, f"{name} exceeds 15 lines ({len(lines)})")
            doc = _load_yaml(path)
            (job,) = doc["jobs"].values()
            self.assertEqual(
                job["uses"],
                f"agallardo55/cmig-workflows/.github/workflows/{name}@v1.3.0",
            )
            self.assertEqual(doc["permissions"].get("id-token"), "write", name)
            self.assertIn("vars.", job["if"])


class VisionReusableRuntimeTests(unittest.TestCase):
    def test_phase1_draft_pr_parameterized_repo_and_codex_branch(self) -> None:
        mod = _extract_inline_module(
            "vision-draft-pr-notice.yml", "python3 -B - <<'PY'\n", "\n          PY"
        )
        captured: list[dict] = []

        class _Opener:
            def open(self, req, timeout=10.0):
                captured.append(json.loads(req.data.decode("utf-8")))
                return _FakeHTTPResponse(200)

        event = {
            "action": "opened",
            "repository": {"full_name": TEST_REPO},
            "pull_request": {
                "number": 55,
                "draft": True,
                "base": {"repo": {"full_name": TEST_REPO}},
                "head": {"ref": "codex/issue-77", "repo": {"full_name": TEST_REPO}},
            },
        }
        env = {
            "TARGET_REPO": TEST_REPO,
            "PINNED_EXACT_HOSTNAME": SYNTHETIC_HOST,
            "GROK_WEBHOOK_URL": SYNTHETIC_URL,
            "GROK_WEBHOOK_URL_SHA256": SYNTHETIC_SHA256,
            "GROK_WEBHOOK_BEARER_KEY": SYNTHETIC_KEY,
        }
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(mod, "_build_opener", return_value=_Opener()):
            rc = mod.main(env=env, event_override=event, stdout_stream=out, stderr_stream=err)
        self.assertEqual(rc, 0, err.getvalue())
        self.assertEqual(captured[0]["repo"], TEST_REPO)
        self.assertEqual(captured[0]["branch_issue_number"], 77)
        self.assertEqual(captured[0]["pr_url"], f"https://github.com/{TEST_REPO}/pull/55")

    def test_phase2_pr_outcome_parameterized_repo_needs_owner_gate(self) -> None:
        mod = _extract_inline_module(
            "vision-pr-outcome-notice.yml",
            'cat <<\'PY\' > "$RUNNER_TEMP/pr_outcome_notifier.py"\n',
            "\n          PY\n",
        )
        captured: list[dict] = []

        class _Opener:
            def open(self, req, timeout=10.0):
                captured.append(json.loads(req.data.decode("utf-8")))
                return _FakeHTTPResponse(200)

        event = {
            "action": "completed",
            "repository": {"full_name": TEST_REPO},
            "workflow_run": {
                "id": 51_900_000_001,
                "path": ".github/workflows/pr-gates.yml",
                "event": "pull_request",
                "conclusion": "failure",
                "head_sha": SHA40,
                "head_repository": {"full_name": TEST_REPO},
                "pull_requests": [{"number": 91}],
            },
        }

        def fake_gh(path: str):
            if path.endswith("/pulls/91"):
                return {
                    "state": "open",
                    "draft": False,
                    "labels": [],
                    "base": {"ref": "main", "repo": {"full_name": TEST_REPO}},
                    "head": {"ref": "claude/issue-12", "sha": SHA40, "repo": {"full_name": TEST_REPO}},
                }
            if "/actions/runs/51900000001/jobs" in path:
                return {"jobs": [{"name": "jev-pr-risk", "conclusion": "failure"}]}
            return {"workflow_runs": []}

        env = {
            "TARGET_REPO": TEST_REPO,
            "TARGET_BASE_BRANCH": "main",
            "CALLER_WORKFLOW_FILE": "vision-pr-outcome-notice.yml",
            "PINNED_EXACT_HOSTNAME": SYNTHETIC_HOST,
            "GITHUB_EVENT_NAME": "workflow_run",
            "GITHUB_RUN_ID": "51900000099",
            "GITHUB_TOKEN": SYNTHETIC_GH_TOKEN,
            "GROK_WEBHOOK_URL": SYNTHETIC_URL,
            "GROK_WEBHOOK_URL_SHA256": SYNTHETIC_SHA256,
            "GROK_WEBHOOK_BEARER_KEY": SYNTHETIC_KEY,
        }
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(mod, "_build_opener", return_value=_Opener()):
            rc = mod.main(
                env=env, event_override=event, gh_get_override=fake_gh, stdout_stream=out, stderr_stream=err
            )
        self.assertEqual(rc, 0, err.getvalue())
        self.assertEqual(captured[0]["repo"], TEST_REPO)
        self.assertEqual(captured[0]["outcome"], "needs_owner_gate")
        self.assertEqual(captured[0]["branch_issue_number"], 12)

    def test_phase3_watchdog_parameterized_repo_stalled_pr(self) -> None:
        mod = _extract_inline_module(
            "vision-pr-watchdog-notice.yml",
            'cat <<\'PY\' > "$RUNNER_TEMP/pr_watchdog_notifier.py"\n',
            "\n          PY\n",
        )
        captured: list[dict] = []

        class _Opener:
            def open(self, req, timeout=10.0):
                captured.append(json.loads(req.data.decode("utf-8")))
                return _FakeHTTPResponse(200)

        def fake_gh(path: str):
            if "/pulls?" in path:
                return [
                    {
                        "number": 203,
                        "draft": False,
                        "user": {"login": "agallardo55"},
                        "updated_at": "2026-12-25T21:10:00Z",
                        "head": {"sha": SHA40, "repo": {"full_name": TEST_REPO}},
                        "labels": [],
                    }
                ]
            if "/check-runs" in path:
                return {"check_runs": []}
            if "/issues?" in path:
                return []
            return {"workflow_runs": []}

        env = {
            "TARGET_REPO": TEST_REPO,
            "TARGET_BASE_BRANCH": "main",
            "CALLER_WORKFLOW_FILE": "vision-pr-watchdog-notice.yml",
            "PINNED_EXACT_HOSTNAME": SYNTHETIC_HOST,
            "GITHUB_RUN_ID": "51900000100",
            "GITHUB_TOKEN": SYNTHETIC_GH_TOKEN,
            "WATCHDOG_PR_STALL_MINUTES": "30",
            "WATCHDOG_ISSUE_STALL_MINUTES": "45",
            "GROK_WEBHOOK_URL": SYNTHETIC_URL,
            "GROK_WEBHOOK_URL_SHA256": SYNTHETIC_SHA256,
            "GROK_WEBHOOK_BEARER_KEY": SYNTHETIC_KEY,
        }
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(mod, "_build_opener", return_value=_Opener()):
            rc = mod.main(
                env=env, now_override=NOW, gh_get_override=fake_gh, stdout_stream=out, stderr_stream=err
            )
        self.assertEqual(rc, 0, err.getvalue())
        self.assertEqual(captured[0]["repo"], TEST_REPO)
        self.assertEqual(captured[0]["alert_kind"], "stalled_pr")
        self.assertEqual(captured[0]["item_url"], f"https://github.com/{TEST_REPO}/pull/203")


if __name__ == "__main__":
    unittest.main()
