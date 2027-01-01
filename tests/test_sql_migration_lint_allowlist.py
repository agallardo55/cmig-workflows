"""Security and behavior tests for base-branch SQL allowlist support in sql_migration_lint.py."""
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_contracts import load, ROOT

sys.path.insert(0, str(ROOT / "scripts"))
import sql_migration_lint as sml  # noqa: E402

DESTRUCTIVE_SQL = b"DELETE FROM public.demo_items WHERE id = 1;\n"
DESTRUCTIVE_SHA = hashlib.sha256(DESTRUCTIVE_SQL).hexdigest()
GRANT_EXECUTE_SQL = b"GRANT EXECUTE ON FUNCTION public.demo_fn() TO authenticated;\n"
GRANT_EXECUTE_SHA = hashlib.sha256(GRANT_EXECUTE_SQL).hexdigest()
ADDITIVE_SQL = b"CREATE TABLE public.demo_items (id int);\nALTER TABLE public.demo_items ENABLE ROW LEVEL SECURITY;\n"


def make_allowlist(entries, version=1):
    return (json.dumps({"version": version, "entries": entries}, indent=2) + "\n").encode("utf-8")


def make_entry(
    path="supabase/migrations/20261231_reviewed.sql",
    sha256=DESTRUCTIVE_SHA,
    repo="agallardo55/salesboard-hq",
    release_pr=245,
    author_model="gpt-5.4",
    reviewed_by="claude-opus-4-6",
    review_url=None,
    backup_note="Supabase PITR and pre-release pg_dump verified.",
    undo_note="Apply companion down-SQL; git revert only reverts code.",
):
    if review_url is None:
        review_url = f"https://github.com/{repo}/pull/{release_pr}#pullrequestreview-123"
    return {
        "path": path,
        "sha256": sha256,
        "repo": repo,
        "release_pr": release_pr,
        "author_model": author_model,
        "reviewed_by": reviewed_by,
        "review_url": review_url,
        "backup_note": backup_note,
        "undo_note": undo_note,
    }


class _GitRepoMixin:
    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = Path(self._tmp.name) / "repo"
        self.repo.mkdir()
        self._orig_cwd = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, self._orig_cwd)
        self._git("init", "-b", "main")
        self._git("config", "user.name", "Test User")
        self._git("config", "user.email", "test@example.com")

    def _git(self, *args):
        res = subprocess.run(["git", *args], cwd=self.repo, text=True, capture_output=True)
        if res.returncode != 0:
            raise AssertionError(f"git {args} failed: {res.stderr}")
        return res.stdout.strip()

    def _commit(self, files, message="commit"):
        for rel, content in files.items():
            target = self.repo / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, bytes):
                target.write_bytes(content)
            else:
                target.write_text(content, encoding="utf-8")
        self._git("add", "-A")
        self._git("commit", "-m", message)
        return self._git("rev-parse", "HEAD")


class SqlMigrationLintAllowlistTests(_GitRepoMixin, unittest.TestCase):
    def test_unlisted_strict_rules_unchanged(self):
        """Strict lint_sql rules remain unchanged for all unlisted files (including GRANT EXECUTE)."""
        res_del = sml.lint_sql(DESTRUCTIVE_SQL.decode(), engine="supabase", filename="a.sql")
        self.assertFalse(res_del["ok"])
        self.assertEqual([e["code"] for e in res_del["errors"]], ["delete_from"])

        res_grant = sml.lint_sql(GRANT_EXECUTE_SQL.decode(), engine="supabase", filename="b.sql")
        self.assertFalse(res_grant["ok"])
        self.assertEqual([e["code"] for e in res_grant["errors"]], ["dynamic_execute"])

        res_ok = sml.lint_sql(ADDITIVE_SQL.decode(), engine="supabase", filename="c.sql")
        self.assertTrue(res_ok["ok"])

    def test_base_branch_allowlist_passes_matching_hash_and_writes_summary(self):
        path = "supabase/migrations/20261231_reviewed.sql"
        entry = make_entry(path=path, sha256=DESTRUCTIVE_SHA)
        base = self._commit({
            "README.md": "base\n",
            sml.SQL_ALLOWLIST_PATH: make_allowlist([entry]),
        }, "base with allowlist")
        self._git("checkout", "-b", "release-pr")
        self._commit({path: DESTRUCTIVE_SQL}, "add reviewed sql")

        summary_file = Path(self._tmp.name) / "summary.md"
        out = io.StringIO()
        with patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(summary_file)}), patch("sys.stdout", out):
            rc = sml.main([
                "--engine", "supabase",
                "--allowlist-base", base,
                "--repo", "agallardo55/salesboard-hq",
                "--pr", "245",
                path,
            ])
        self.assertEqual(rc, 0, out.getvalue())
        printed = out.getvalue()
        summary = summary_file.read_text(encoding="utf-8")
        self.assertIn("::warning title=SQL allowlist override (treated as destructive)::", printed)
        self.assertIn("SQL allowlist summary: 1 file(s) passed", printed)
        self.assertIn(entry["backup_note"], summary)
        self.assertIn(entry["undo_note"], summary)
        self.assertIn(entry["review_url"], summary)
        self.assertIn(DESTRUCTIVE_SHA, summary)

    def test_pr_cannot_approve_its_own_sql_file(self):
        path = "supabase/migrations/20261231_self.sql"
        base = self._commit({
            "README.md": "base\n",
            sml.SQL_ALLOWLIST_PATH: make_allowlist([]),
        }, "base with empty allowlist")
        self._git("checkout", "-b", "self-approve")
        self._commit({
            sml.SQL_ALLOWLIST_PATH: make_allowlist([make_entry(path=path, sha256=DESTRUCTIVE_SHA)]),
            path: DESTRUCTIVE_SQL,
        }, "self approve attempt")

        out = io.StringIO()
        with patch("sys.stdout", out):
            rc = sml.main([
                "--engine", "supabase",
                "--allowlist-base", base,
                "--repo", "agallardo55/salesboard-hq",
                "--pr", "245",
                path,
            ])
        self.assertEqual(rc, 1)
        self.assertIn("[delete_from]", out.getvalue())

    def test_one_changed_byte_blocks_file_again(self):
        path = "supabase/migrations/20261231_reviewed.sql"
        base = self._commit({
            "README.md": "base\n",
            sml.SQL_ALLOWLIST_PATH: make_allowlist([make_entry(path=path, sha256=DESTRUCTIVE_SHA)]),
        }, "base")
        self._git("checkout", "-b", "tampered")
        self._commit({path: DESTRUCTIVE_SQL + b" "}, "one extra byte")

        out = io.StringIO()
        with patch("sys.stdout", out):
            rc = sml.main([
                "--engine", "supabase",
                "--allowlist-base", base,
                "--repo", "agallardo55/salesboard-hq",
                "--pr", "245",
                path,
            ])
        self.assertEqual(rc, 1)

    def test_wrong_pr_or_wrong_repo_fails_closed(self):
        path = "supabase/migrations/20261231_reviewed.sql"
        base = self._commit({
            "README.md": "base\n",
            sml.SQL_ALLOWLIST_PATH: make_allowlist([make_entry(path=path, sha256=DESTRUCTIVE_SHA, release_pr=245)]),
        }, "base")
        self._git("checkout", "-b", "pr-branch")
        self._commit({path: DESTRUCTIVE_SQL}, "sql")

        out = io.StringIO()
        with patch("sys.stdout", out):
            rc_wrong_pr = sml.main([
                "--engine", "supabase", "--allowlist-base", base,
                "--repo", "agallardo55/salesboard-hq", "--pr", "999", path,
            ])
        self.assertEqual(rc_wrong_pr, 1)

        out2 = io.StringIO()
        with patch("sys.stdout", out2):
            rc_wrong_repo = sml.main([
                "--engine", "supabase", "--allowlist-base", base,
                "--repo", "agallardo55/buybid-hq", "--pr", "245", path,
            ])
        self.assertEqual(rc_wrong_repo, 1)
        self.assertIn("does not match expected repo", out2.getvalue())

    def test_unreadable_or_corrupt_allowlist_fails_closed(self):
        path = "supabase/migrations/20261231_additive.sql"
        # Bad git ref fails closed even for clean additive SQL
        base = self._commit({"README.md": "base\n"}, "base")
        self._git("checkout", "-b", "clean-pr")
        self._commit({path: ADDITIVE_SQL}, "clean sql")

        out = io.StringIO()
        with patch("sys.stdout", out):
            rc_bad_ref = sml.main([
                "--engine", "supabase", "--allowlist-base", "nonexistent-ref-deadbeef", path,
            ])
        self.assertEqual(rc_bad_ref, 1)
        self.assertIn("::error::", out.getvalue())

        # Corrupt JSON on base fails closed even for clean additive SQL
        self._git("checkout", "-B", "bad-base", base)
        bad_base = self._commit({sml.SQL_ALLOWLIST_PATH: b"{corrupt json"}, "bad allowlist")
        self._git("checkout", "-B", "clean-pr-2", bad_base)
        self._commit({path: ADDITIVE_SQL}, "clean sql")

        out2 = io.StringIO()
        with patch("sys.stdout", out2):
            rc_bad_json = sml.main(["--engine", "supabase", "--allowlist-base", bad_base, path])
        self.assertEqual(rc_bad_json, 1)
        self.assertIn("Invalid SQL allowlist", out2.getvalue())

    def test_require_rollback_is_never_overridden_by_sql_allowlist(self):
        path = "supabase/migrations/20261231_reviewed.sql"
        base = self._commit({
            "README.md": "base\n",
            sml.SQL_ALLOWLIST_PATH: make_allowlist([make_entry(path=path, sha256=DESTRUCTIVE_SHA)]),
        }, "base")
        self._git("checkout", "-b", "no-down-file")
        self._commit({path: DESTRUCTIVE_SQL}, "sql without down file")

        out = io.StringIO()
        with patch("sys.stdout", out):
            rc = sml.main([
                "--engine", "supabase", "--require-rollback",
                "--allowlist-base", base,
                "--repo", "agallardo55/salesboard-hq", "--pr", "245",
                path,
            ])
        self.assertEqual(rc, 1)
        self.assertIn("[missing_rollback_file]", out.getvalue())

    def test_known_model_and_same_pr_url_validation(self):
        for bad in (
            make_entry(reviewed_by="self"),
            make_entry(reviewed_by="claude[bot]"),
            make_entry(author_model="Claude 5.6 Opus", reviewed_by="claude-opus-5-6"),
            make_entry(author_model="anthropic/claude-opus-5-6", reviewed_by="claude-opus-5-6[1m]"),
            make_entry(release_pr=245, review_url="https://github.com/agallardo55/salesboard-hq/pull/246#pullrequestreview-1"),
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                sml.parse_sql_allowlist(make_allowlist([bad]))


class DbMigrationsWorkflowAllowlistWiringTests(unittest.TestCase):
    def test_supabase_and_d1_workflows_pass_base_allowlist_and_pr_context(self):
        for wf_name in ("db-migrations-supabase.yml", "db-migrations-d1.yml"):
            wf = load(ROOT / ".github/workflows" / wf_name)
            job = next(iter(wf["jobs"].values()))
            text = "\n".join(str(s.get("run", "")) for s in job["steps"])
            self.assertIn("--allowlist-base", text, wf_name)
            self.assertIn("$BASE_SHA", text, wf_name)
            self.assertIn("--repo", text, wf_name)
            self.assertIn("--pr", text, wf_name)


if __name__ == "__main__":
    unittest.main()
