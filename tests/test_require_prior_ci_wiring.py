"""Verify require_prior_ci.py is wired to CODEX_REQUIRED_CI in pr-gates.yml.

The script must read the repo variable so repos with prefixed CI check names
(e.g. 'gates / ci' from reusable workflows) can set CODEX_REQUIRED_CI and
have decision re-runs pass.  Without this wiring the script hardcodes 'ci'
and false-fails on repos whose GitHub Actions check is named differently.
"""
import importlib.util
import os
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "pr-gates.yml"

spec = importlib.util.spec_from_file_location(
    "require_prior_ci", ROOT / "scripts" / "require_prior_ci.py"
)
rpc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rpc)

SHA = "a" * 40
ENV = {
    "GITHUB_REPOSITORY": "o/r",
    "HEAD_SHA": SHA,
    "RUN_ID": "2",
    "GH_TOKEN": "placeholder",
}


def _ci_confirm_step():
    data = yaml.safe_load(WORKFLOW.read_text())
    ci_job = data["jobs"]["ci"]
    for step in ci_job["steps"]:
        if step.get("name", "").startswith("Confirm a successful ci check"):
            return step
    raise AssertionError("confirm step not found in ci job")


def _good_check(name="ci"):
    return {
        "name": name,
        "app": {"id": 15368},
        "status": "completed",
        "conclusion": "success",
        "head_sha": SHA,
        "html_url": "https://github.com/o/r/actions/runs/1/job/2",
        "details_url": "https://github.com/o/r/actions/runs/1/job/2",
    }


class WorkflowWiringTest(unittest.TestCase):
    """The pr-gates.yml workflow must pass CODEX_REQUIRED_CI to require_prior_ci."""

    def test_confirm_step_has_codex_required_ci_env(self):
        step = _ci_confirm_step()
        env = step.get("env", {})
        self.assertIn("CODEX_REQUIRED_CI", env,
                       "require_prior_ci step must set CODEX_REQUIRED_CI env var")

    def test_confirm_step_defaults_to_ci(self):
        step = _ci_confirm_step()
        val = step["env"]["CODEX_REQUIRED_CI"]
        self.assertIn("'ci'", val, "CODEX_REQUIRED_CI must default to 'ci'")


class ScriptWiringTest(unittest.TestCase):
    """The script must read CODEX_REQUIRED_CI and use it for check matching."""

    def test_codex_required_ci_propagates_to_check_matching(self):
        """A prefixed check passes when CODEX_REQUIRED_CI is set."""
        c = _good_check(name="gates / ci")
        env = {**ENV, "CODEX_REQUIRED_CI": "gates / ci"}
        with patch.dict(os.environ, env, clear=True), \
             patch.object(rpc, "fetch_checks", return_value=[c]):
            self.assertEqual(rpc.main(), 0)

    def test_prefixed_check_fails_without_variable(self):
        """Without CODEX_REQUIRED_CI, a 'gates / ci' check must NOT pass."""
        c = _good_check(name="gates / ci")
        with patch.dict(os.environ, ENV, clear=True), \
             patch.object(rpc, "fetch_checks", return_value=[c]):
            self.assertEqual(rpc.main(), 1)

    def test_exact_match_only(self):
        """Substring or prefix names must not match."""
        for bad_name in ["ci-lint", "pr-gates / ci", "xci"]:
            c = _good_check(name=bad_name)
            with patch.dict(os.environ, ENV, clear=True), \
                 patch.object(rpc, "fetch_checks", return_value=[c]):
                self.assertEqual(rpc.main(), 1, f"{bad_name!r} should not match 'ci'")

    def test_foreign_app_rejected(self):
        c = _good_check()
        c["app"]["id"] = 99999
        with patch.dict(os.environ, ENV, clear=True), \
             patch.object(rpc, "fetch_checks", return_value=[c]):
            self.assertEqual(rpc.main(), 1)

    def test_missing_check_rejected(self):
        with patch.dict(os.environ, ENV, clear=True), \
             patch.object(rpc, "fetch_checks", return_value=[]):
            self.assertEqual(rpc.main(), 1)

    def test_failed_check_rejected(self):
        c = _good_check()
        c["conclusion"] = "failure"
        with patch.dict(os.environ, ENV, clear=True), \
             patch.object(rpc, "fetch_checks", return_value=[c]):
            self.assertEqual(rpc.main(), 1)


if __name__ == "__main__":
    unittest.main()
