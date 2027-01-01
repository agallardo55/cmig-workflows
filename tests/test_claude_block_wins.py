"""Regression tests ensuring a primary Claude block cannot be cleared by a backup comment."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import fallback_review as fr  # noqa: E402
import review_policy as rp  # noqa: E402
import run_policy  # noqa: E402

REPO = "agallardo55/example-repo"
HEAD = "a" * 40
OLD_HEAD = "b" * 40
CLAUDE_BOT = {"login": "claude[bot]", "type": "Bot"}
ACTIONS_BOT = {"login": "github-actions[bot]", "type": "Bot"}
RANK = {"clean": 0, "unknown": 1, "blocked": 2}
CLEAN_MODEL_RESPONSE = json.dumps({
    "plain_english": "Small clean update.",
    "blocking_issues": [],
    "follow_ups": [],
    "verdict": "clean",
})


def claude_review(state, body, ts, seq=1, head=HEAD):
    return {
        "id": seq,
        "user": CLAUDE_BOT,
        "state": state,
        "body": body,
        "commit_id": head,
        "submitted_at": ts,
    }


def claude_comment(body, ts, seq=10, head=HEAD):
    return {
        "id": seq,
        "user": CLAUDE_BOT,
        "created_at": ts,
        "body": f"Reviewed commit: {head}\n{body}",
    }


def backup_comment(verdict_line, ts, seq=20, head=HEAD):
    return {
        "id": seq,
        "user": ACTIONS_BOT,
        "created_at": ts,
        "body": (
            f"<!-- cmig-fallback-review provider=openai-codex head={head} -->\n"
            f"Reviewed commit: {head}\n"
            f"{verdict_line}"
        ),
    }


T1 = "2027-01-01T10:00:01Z"
T2 = "2027-01-01T10:00:02Z"
T3 = "2027-01-01T10:00:03Z"


# (case_name, reviews, comments, old_expected_at_16bd8347, new_expected)
VERDICT_MATRIX = [
    ("no_verdicts", [], [], "unknown", "unknown"),
    ("backup_clean_only", [], [backup_comment("No changes are requested.", T1)], "clean", "clean"),
    ("backup_blocked_only", [], [backup_comment("Changes requested.", T1)], "blocked", "blocked"),
    ("claude_clean_only", [claude_review("COMMENTED", "No changes are requested.", T1)], [], "clean", "clean"),
    ("claude_blocked_only", [claude_review("CHANGES_REQUESTED", "Changes requested.", T1)], [], "blocked", "blocked"),
    (
        "claude_block_then_backup_clean",
        [claude_review("CHANGES_REQUESTED", "Changes requested.", T1, seq=1)],
        [backup_comment("No changes are requested.", T2, seq=2)],
        "clean",
        "blocked",
    ),
    (
        "claude_comment_block_then_backup_clean",
        [],
        [
            claude_comment("Changes requested.", T1, seq=1),
            backup_comment("No changes are requested.", T2, seq=2),
        ],
        "clean",
        "blocked",
    ),
    (
        "backup_clean_then_claude_block",
        [claude_review("CHANGES_REQUESTED", "Changes requested.", T2, seq=2)],
        [backup_comment("No changes are requested.", T1, seq=1)],
        "blocked",
        "blocked",
    ),
    (
        "claude_block_then_claude_clean",
        [
            claude_review("CHANGES_REQUESTED", "Changes requested.", T1, seq=1),
            claude_review("COMMENTED", "No changes are requested.", T2, seq=2),
        ],
        [],
        "clean",
        "clean",
    ),
    (
        "claude_block_then_backup_clean_then_claude_clean",
        [
            claude_review("CHANGES_REQUESTED", "Changes requested.", T1, seq=1),
            claude_review("COMMENTED", "No changes are requested.", T3, seq=3),
        ],
        [backup_comment("No changes are requested.", T2, seq=2)],
        "clean",
        "clean",
    ),
    (
        "claude_clean_then_backup_blocked",
        [claude_review("COMMENTED", "No changes are requested.", T1, seq=1)],
        [backup_comment("Changes requested.", T2, seq=2)],
        "blocked",
        "blocked",
    ),
    (
        "same_ts_claude_block_and_backup_clean_review_first",
        [claude_review("CHANGES_REQUESTED", "Changes requested.", T1, seq=1)],
        [backup_comment("No changes are requested.", T1, seq=99)],
        "blocked",
        "blocked",
    ),
    (
        "same_ts_claude_block_and_backup_clean_comment_first",
        [],
        [
            backup_comment("No changes are requested.", T1, seq=99),
            claude_comment("Changes requested.", T1, seq=1),
        ],
        "blocked",
        "blocked",
    ),
    (
        "same_ts_claude_clean_and_backup_block_review_first",
        [claude_review("COMMENTED", "No changes are requested.", T1, seq=99)],
        [backup_comment("Changes requested.", T1, seq=1)],
        "blocked",
        "blocked",
    ),
    (
        "same_ts_claude_clean_and_backup_block_comment_first",
        [],
        [
            backup_comment("Changes requested.", T1, seq=1),
            claude_comment("No changes are requested.", T1, seq=99),
        ],
        "blocked",
        "blocked",
    ),
    (
        "same_ts_claude_block_and_claude_clean_then_backup_clean",
        [
            claude_review("COMMENTED", "No changes are requested.", T1, seq=99),
            claude_review("CHANGES_REQUESTED", "Changes requested.", T1, seq=1),
        ],
        [backup_comment("No changes are requested.", T2, seq=100)],
        "clean",
        "blocked",
    ),
    (
        "old_commit_claude_block_then_current_head_backup_clean",
        [claude_review("CHANGES_REQUESTED", "Changes requested.", T1, seq=1, head=OLD_HEAD)],
        [backup_comment("No changes are requested.", T2, seq=2, head=HEAD)],
        "clean",
        "clean",
    ),
    (
        "claude_block_then_claude_dismissed_no_backup",
        [
            claude_review("CHANGES_REQUESTED", "Changes requested.", T1, seq=1),
            claude_review("DISMISSED", "Dismissed.", T2, seq=2),
        ],
        [],
        "unknown",
        "unknown",
    ),
    (
        "claude_block_then_claude_dismissed_then_backup_clean",
        [
            claude_review("CHANGES_REQUESTED", "Changes requested.", T1, seq=1),
            claude_review("DISMISSED", "Dismissed.", T2, seq=2),
        ],
        [backup_comment("No changes are requested.", T3, seq=3)],
        "clean",
        "unknown",
    ),
    (
        "claude_dismissed_then_backup_clean",
        [claude_review("DISMISSED", "Dismissed.", T1, seq=1)],
        [backup_comment("No changes are requested.", T2, seq=2)],
        "clean",
        "unknown",
    ),
    (
        "backup_clean_then_claude_dismissed",
        [claude_review("DISMISSED", "Dismissed.", T2, seq=2)],
        [backup_comment("No changes are requested.", T1, seq=1)],
        "unknown",
        "unknown",
    ),
    (
        "claude_block_then_claude_unclear_no_backup",
        [
            claude_review("CHANGES_REQUESTED", "Changes requested.", T1, seq=1),
            claude_review("COMMENTED", "Needs a closer look.", T2, seq=2),
        ],
        [],
        "unknown",
        "unknown",
    ),
    (
        "claude_block_then_claude_unclear_then_backup_clean",
        [
            claude_review("CHANGES_REQUESTED", "Changes requested.", T1, seq=1),
            claude_review("COMMENTED", "Needs a closer look.", T2, seq=2),
        ],
        [backup_comment("No changes are requested.", T3, seq=3)],
        "clean",
        "unknown",
    ),
    (
        "claude_unclear_then_backup_clean",
        [claude_review("COMMENTED", "Needs a closer look.", T1, seq=1)],
        [backup_comment("No changes are requested.", T2, seq=2)],
        "clean",
        "unknown",
    ),
    (
        "backup_clean_then_claude_unclear",
        [claude_review("COMMENTED", "Needs a closer look.", T2, seq=2)],
        [backup_comment("No changes are requested.", T1, seq=1)],
        "unknown",
        "unknown",
    ),
    (
        "claude_clean_then_claude_dismissed_then_backup_clean",
        [
            claude_review("COMMENTED", "No changes are requested.", T1, seq=1),
            claude_review("DISMISSED", "Dismissed.", T2, seq=2),
        ],
        [backup_comment("No changes are requested.", T3, seq=3)],
        "clean",
        "unknown",
    ),
    (
        "claude_clean_then_claude_unclear_then_backup_clean",
        [
            claude_review("COMMENTED", "No changes are requested.", T1, seq=1),
            claude_review("COMMENTED", "Still unsure.", T2, seq=2),
        ],
        [backup_comment("No changes are requested.", T3, seq=3)],
        "clean",
        "unknown",
    ),
]


class ClaudeBlockWinsVerdictTests(unittest.TestCase):
    def test_verdict_matrix_and_no_case_became_easier(self):
        for name, reviews, comments, old_expected, new_expected in VERDICT_MATRIX:
            with self.subTest(case=name):
                self.assertGreaterEqual(
                    RANK[new_expected],
                    RANK[old_expected],
                    f"Case {name} became easier: old={old_expected}, new={new_expected}",
                )
                actual = rp.verdict(reviews, comments, HEAD)
                self.assertEqual(actual, new_expected)

    def test_blocked_heads_retains_claude_block_despite_backup_clean(self):
        reviews = [claude_review("CHANGES_REQUESTED", "Changes requested.", T1, seq=1)]
        comments = [backup_comment("No changes are requested.", T2, seq=2)]
        self.assertIn(HEAD, rp.blocked_heads(reviews, comments))


class VerdictCallersTests(unittest.TestCase):
    """Test every caller of verdict(): gate, label script path, and merge controller."""

    def test_gate_caller_blocks_on_claude_block_then_backup_clean(self):
        class GateBlock(RuntimeError):
            def __init__(self, msg, outcome="failed", reason=""):
                super().__init__(msg)
                self.outcome = outcome
                self.reason = reason

        reviews = [claude_review("CHANGES_REQUESTED", "Changes requested.", T1, seq=1)]
        comments = [backup_comment("No changes are requested.", T2, seq=2)]

        caller = SimpleNamespace(
            GateBlock=GateBlock,
            check_claude=lambda *args: None,
            run_gate=None,
        )
        caller.run_gate = lambda: caller.check_claude(reviews, comments, HEAD)

        with patch("run_policy.load", return_value=caller), \
             patch.dict(os.environ, {"PR_NUMBER": "42"}), \
             patch.object(sys, "argv", ["run_policy.py", "gate", "scripts/codex_gate.py"]):
            with self.assertRaises(GateBlock) as ctx:
                run_policy.main()
        self.assertEqual(ctx.exception.outcome, "failed")
        self.assertEqual(ctx.exception.reason, "claude_changes")

        # Dismissed newer Claude review + backup clean must wait (never clear).
        dismissed_reviews = [
            claude_review("CHANGES_REQUESTED", "Changes requested.", T1, seq=1),
            claude_review("DISMISSED", "Dismissed.", T2, seq=2),
        ]
        later_backup = [backup_comment("No changes are requested.", T3, seq=3)]
        caller.run_gate = lambda: caller.check_claude(dismissed_reviews, later_backup, HEAD)
        with patch("run_policy.load", return_value=caller), \
             patch("run_policy.fast_path_clearance", return_value=False), \
             patch.dict(os.environ, {"PR_NUMBER": "42"}), \
             patch.object(sys, "argv", ["run_policy.py", "gate", "scripts/codex_gate.py"]):
            with self.assertRaises(GateBlock) as ctx2:
                run_policy.main()
        self.assertEqual(ctx2.exception.outcome, "waiting")

        # Backup clean alone (no Claude verdict) still clears gate.
        caller.run_gate = lambda: caller.check_claude([], [backup_comment("No changes are requested.", T1)], HEAD)
        with patch("run_policy.load", return_value=caller), \
             patch.dict(os.environ, {"PR_NUMBER": "42"}), \
             patch.object(sys, "argv", ["run_policy.py", "gate", "scripts/codex_gate.py"]):
            run_policy.main()

    def test_labels_caller_keeps_blocked_and_does_not_clear_claude_changes(self):
        reviews = [claude_review("CHANGES_REQUESTED", "Changes requested.", T1, seq=1)]
        comments = [backup_comment("No changes are requested.", T2, seq=2)]
        label_actions = []

        def reconcile(pr_number):
            state = caller.verdict(reviews, comments, HEAD)
            if state == "clean":
                label_actions.append(("remove", "claude:changes"))
            elif state == "blocked":
                label_actions.append(("keep_or_add", "claude:changes"))
            return state

        caller = SimpleNamespace(verdict=lambda *args: "clean", reconcile=reconcile)
        with patch("run_policy.load", return_value=caller), \
             patch("run_policy.dispatch_fix", return_value=False) as mock_dispatch, \
             patch.dict(os.environ, {"PR": "42"}), \
             patch.object(sys, "argv", ["run_policy.py", "labels", "scripts/claude_verdict.py"]):
            run_policy.main()
        self.assertEqual(label_actions, [("keep_or_add", "claude:changes")])
        mock_dispatch.assert_called_once_with("scripts/claude_verdict.py", 42)

        # Backup clean alone (no Claude verdict) still clears label.
        label_actions.clear()
        reviews_empty = []
        comments_only_backup = [backup_comment("No changes are requested.", T1)]
        caller2 = SimpleNamespace(
            verdict=lambda *args: "blocked",
            reconcile=lambda n: label_actions.append(("state", caller2.verdict(reviews_empty, comments_only_backup, HEAD))) or "clean",
        )
        with patch("run_policy.load", return_value=caller2), \
             patch("run_policy.dispatch_fix", return_value=False), \
             patch.dict(os.environ, {"PR": "42"}), \
             patch.object(sys, "argv", ["run_policy.py", "labels", "scripts/claude_verdict.py"]):
            run_policy.main()
        self.assertEqual(label_actions, [("state", "clean")])

    def test_merge_controller_caller_sees_blocked_on_claude_block_then_backup_clean(self):
        reviews = [claude_review("CHANGES_REQUESTED", "Changes requested.", T1, seq=1)]
        comments = [backup_comment("No changes are requested.", T2, seq=2)]
        observed = []

        caller = SimpleNamespace(verdict=lambda *args: "clean", main=None)

        def merge_main():
            observed.append(("block_then_backup", caller.verdict(reviews, comments, HEAD)))
            observed.append(("backup_only", caller.verdict([], comments, HEAD)))
            observed.append((
                "block_then_claude_clean",
                caller.verdict(
                    reviews + [claude_review("COMMENTED", "No changes are requested.", T3, seq=3)],
                    comments,
                    HEAD,
                ),
            ))

        caller.main = merge_main
        with patch("run_policy.load", return_value=caller), \
             patch.dict(os.environ, {"PR": "42"}), \
             patch.object(sys, "argv", ["run_policy.py", "merge", "scripts/full_speed_merge.py"]):
            run_policy.main()
        self.assertEqual(
            observed,
            [
                ("block_then_backup", "blocked"),
                ("backup_only", "clean"),
                ("block_then_claude_clean", "clean"),
            ],
        )

    def test_fast_path_callers_never_clear_claude_block_then_backup_clean(self):
        pr = {
            "head": {"sha": HEAD, "ref": "dependabot/npm_and_yarn/x-1.2.3", "repo": {"full_name": REPO}},
            "user": {"login": "dependabot[bot]"},
            "draft": False,
            "changed_files": 1,
            "commits": 1,
        }
        reviews = [claude_review("CHANGES_REQUESTED", "Changes requested.", T1, seq=1)]
        comments = [backup_comment("No changes are requested.", T2, seq=2)]
        with patch.dict(os.environ, {"REPO": REPO}), \
             patch("run_policy.snapshot", return_value=(pr, reviews, comments)):
            self.assertFalse(run_policy.dependency_clearance(42, HEAD))
            self.assertFalse(run_policy.zero_risk_clearance(42, HEAD))


class FallbackReviewPrePostRecheckTests(unittest.TestCase):
    def _small_diff(self):
        return (
            "diff --git a/src/app.py b/src/app.py\n"
            "index 1111111..2222222 100644\n"
            "--- a/src/app.py\n"
            "+++ b/src/app.py\n"
            "@@ -1 +1 @@\n"
            "-old\n"
            "+new\n"
        )

    def _env(self):
        return {
            "REPO": REPO,
            "PR_NUMBER": "42",
            "HEAD_SHA": HEAD,
            "OPENAI_API_KEY": "test-openai-placeholder",
            "GH_TOKEN": "test-gh-placeholder",
            "TRUSTED_REVIEWER_BOTS": "claude[bot]",
        }

    def _mock_gh(self, reviews_at_post, comments_at_post, head_at_post=HEAD, state_at_post="open", snapshot_error=None):
        diff_bytes = self._small_diff().encode("utf-8")

        def _fake_check_output(cmd, *args, **kwargs):
            if cmd[:3] == ["gh", "pr", "diff"]:
                return diff_bytes.decode("utf-8") if kwargs.get("text") else diff_bytes
            if cmd[:2] == ["gh", "api"]:
                if "--slurp" in cmd:
                    if snapshot_error is not None:
                        raise snapshot_error
                    path = cmd[-1]
                    if "/reviews" in path:
                        return json.dumps([reviews_at_post])
                    if "/comments" in path:
                        return json.dumps([comments_at_post])
                    return json.dumps([{"head": {"sha": head_at_post}, "state": state_at_post, "changed_files": 1}])
                payload = {"changed_files": 1, "head": {"sha": HEAD}, "state": "open"}
                encoded = json.dumps(payload)
                return encoded if kwargs.get("text") else encoded.encode("utf-8")
            raise AssertionError(f"Unexpected subprocess command: {cmd}")

        return _fake_check_output

    def test_fallback_posts_no_clean_verdict_and_exits_1_when_claude_blocked(self):
        posted = []
        reviews = [claude_review("CHANGES_REQUESTED", "Changes requested.", T1, seq=1)]
        with patch.dict(os.environ, self._env(), clear=True), \
             patch.object(fr.subprocess, "check_output", side_effect=self._mock_gh(reviews, [])), \
             patch.object(fr, "call_openai", return_value=CLEAN_MODEL_RESPONSE), \
             patch.object(fr, "post_comment", side_effect=lambda r, n, b: posted.append(b)):
            rc = fr.main([])
        self.assertEqual(rc, 1)
        self.assertEqual(posted, [])

    def test_fallback_posts_no_clean_verdict_and_exits_1_when_claude_comment_blocked(self):
        posted = []
        comments = [claude_comment("Changes requested.", T1, seq=1)]
        with patch.dict(os.environ, self._env(), clear=True), \
             patch.object(fr.subprocess, "check_output", side_effect=self._mock_gh([], comments)), \
             patch.object(fr, "call_openai", return_value=CLEAN_MODEL_RESPONSE), \
             patch.object(fr, "post_comment", side_effect=lambda r, n, b: posted.append(b)):
            rc = fr.main([])
        self.assertEqual(rc, 1)
        self.assertEqual(posted, [])

    def test_fallback_exits_1_when_pre_post_verdict_recheck_fails_or_head_moves(self):
        for label, kw in (
            ("head_moved", dict(head_at_post=OLD_HEAD)),
            ("api_error", dict(snapshot_error=subprocess.CalledProcessError(1, ["gh", "api"]))),
        ):
            with self.subTest(case=label):
                posted = []
                with patch.dict(os.environ, self._env(), clear=True), \
                     patch.object(fr.subprocess, "check_output", side_effect=self._mock_gh([], [], **kw)), \
                     patch.object(fr, "call_openai", return_value=CLEAN_MODEL_RESPONSE), \
                     patch.object(fr, "post_comment", side_effect=lambda r, n, b: posted.append(b)):
                    rc = fr.main([])
                self.assertEqual(rc, 1)
                self.assertEqual(posted, [])

    def test_fallback_still_posts_clean_when_claude_gave_no_verdict(self):
        posted = []
        with patch.dict(os.environ, self._env(), clear=True), \
             patch.object(fr.subprocess, "check_output", side_effect=self._mock_gh([], [])), \
             patch.object(fr, "call_openai", return_value=CLEAN_MODEL_RESPONSE), \
             patch.object(fr, "post_comment", side_effect=lambda r, n, b: posted.append(b)):
            rc = fr.main([])
        self.assertEqual(rc, 0)
        self.assertEqual(len(posted), 1)
        self.assertIn(fr.CLEAN_LINE, posted[0])

    def test_isolated_python_loads_sibling_review_policy_not_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            policy_dir = ws / ".cmig-policy" / "scripts"
            shutil.copytree(ROOT / "scripts", policy_dir)
            (ws / "review_policy.py").write_text('raise RuntimeError("PR cwd review_policy hijack")\n')
            (ws / "json.py").write_text('raise RuntimeError("PR cwd json hijack")\n')
            snippet = (
                "import importlib.util, pathlib\n"
                "p = pathlib.Path('.cmig-policy/scripts/fallback_review.py').resolve()\n"
                "spec = importlib.util.spec_from_file_location('fallback_review', p)\n"
                "mod = importlib.util.module_from_spec(spec)\n"
                "spec.loader.exec_module(mod)\n"
                "rp = mod._load_sibling_review_policy()\n"
                "print(pathlib.Path(rp.__file__).resolve() == p.with_name('review_policy.py'))\n"
            )
            res = subprocess.run(
                [sys.executable, "-I", "-"],
                input=snippet,
                cwd=ws,
                env=dict(os.environ, PYTHONPATH=str(ws)),
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(res.stdout.strip(), "True")
            self.assertEqual(res.stderr, "")


if __name__ == "__main__":
    unittest.main()
