"""Tests that pull_request base-branch edits re-run readiness-check, full CI, and downstream gates."""
import pathlib
import unittest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
PR_GATES = ROOT / ".github" / "workflows" / "pr-gates.yml"


class BaseBranchChangeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = PR_GATES.read_text(encoding="utf-8")
        cls.workflow = yaml.safe_load(cls.raw)
        cls.jobs = cls.workflow["jobs"]

    def test_concurrency_treats_base_branch_edit_as_code_event(self):
        conc = self.workflow["concurrency"]
        self.assertIn("github.event.action == 'edited' && github.event.changes.base != null", conc["group"])
        self.assertIn("github.event.action == 'edited' && github.event.changes.base != null", conc["cancel-in-progress"])

    def test_readiness_check_reruns_on_base_branch_edit(self):
        job = self.jobs["readiness-check"]
        self.assertIn("github.event.action == 'edited' && github.event.changes.base != null", job["name"])
        self.assertIn("github.event.action == 'edited' && github.event.changes.base != null", job["if"])
        # Body edits still trigger readiness-check too.
        self.assertIn("github.event.changes.body != null", job["if"])

    def test_ci_sets_ci_mode_run_on_base_branch_edit_not_confirm(self):
        job = self.jobs["ci"]
        self.assertIn("github.event.action == 'edited' && github.event.changes.base != null", job["name"])
        self.assertIn("github.event.action == 'edited' && github.event.changes.base != null", job["if"])
        ci_mode = job["env"]["CI_MODE"]
        # Critical: base branch change must really run CI (CI_MODE='run'), never reuse confirm mode.
        self.assertIn("github.event.action == 'edited' && github.event.changes.base != null", ci_mode)
        self.assertIn("&& 'run' || 'confirm'", ci_mode)
        # Body-only edits stay in confirm mode.
        self.assertNotIn("changes.body", ci_mode)

    def test_downstream_code_jobs_rerun_on_base_branch_edit(self):
        for job_name in ("ci-regate", "codex-sandbox", "review", "jev-pr-risk", "gate-codex", "gate-fix-route"):
            with self.subTest(job=job_name):
                job = self.jobs[job_name]
                self.assertIn("github.event.changes.base != null", job["if"])
                if "name" in job:
                    self.assertIn("github.event.changes.base != null", job["name"])

    def test_caller_template_listens_for_edited(self):
        caller = yaml.safe_load((ROOT / "templates" / "callers" / "pr-gates.yml").read_text(encoding="utf-8"))
        on_cfg = caller.get("on", caller.get(True))
        self.assertIn("edited", on_cfg["pull_request"]["types"])


if __name__ == "__main__":
    unittest.main()
