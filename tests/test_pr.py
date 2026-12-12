"""Tests for healer.pr — no network, subprocess helper always mocked."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from healer import pr

RUN_URL = "https://github.com/GeltraxGT/ci-healer/actions/runs/123456"

DIAGNOSIS = {
    "failure_class": "missing-dependency",
    "confidence": 0.95,
    "evidence": [
        "ModuleNotFoundError: No module named 'requests'",
        "##[error]Process completed with exit code 1.",
    ],
    "summary": "ModuleNotFoundError: No module named 'requests'",
    "proposed_fix": "Add requests to requirements.txt",
}

FIX_PLAN = {
    "summary": "Add the missing requests dependency to requirements.txt",
    "files": [
        {"path": "requirements.txt", "new_content": "requests==2.32.3\n"},
    ],
    "diff_lines": 1,
}


class FormatPrBodyTests(unittest.TestCase):
    def setUp(self):
        self.body = pr.format_pr_body(DIAGNOSIS, FIX_PLAN, RUN_URL)

    def test_contains_diagnosis_class_confidence_summary(self):
        self.assertIn("missing-dependency", self.body)
        self.assertIn("95%", self.body)
        self.assertIn("0.95", self.body)
        self.assertIn("ModuleNotFoundError: No module named 'requests'", self.body)

    def test_evidence_in_fenced_block(self):
        self.assertIn("```text", self.body)
        fence_start = self.body.index("```text")
        fence_end = self.body.index("```", fence_start + 7)
        fenced = self.body[fence_start:fence_end]
        self.assertIn("ModuleNotFoundError", fenced)
        self.assertIn("##[error]Process completed with exit code 1.", fenced)

    def test_what_changed_lists_files_and_summary(self):
        self.assertIn("requirements.txt", self.body)
        self.assertIn("Add the missing requests dependency", self.body)

    def test_how_to_verify_and_run_link(self):
        self.assertIn("How to verify", self.body)
        self.assertIn("CI on this branch", self.body)
        self.assertIn(RUN_URL, self.body)

    def test_plain_statements_rule_based_human_review_never_merges(self):
        self.assertIn("rule-based", self.body)
        self.assertIn("Human review is required", self.body)
        self.assertIn("never auto-merges", self.body)

    def test_llm_sourced_diagnosis_is_labelled(self):
        diagnosis = dict(DIAGNOSIS, source="llm")
        body = pr.format_pr_body(diagnosis, FIX_PLAN, RUN_URL)
        self.assertIn("LLM-sourced", body)
        self.assertNotIn("This diagnosis is **rule-based**", body)

    def test_evidence_containing_fence_stays_fenced(self):
        diagnosis = dict(DIAGNOSIS, evidence=["before", "```", "after"])
        body = pr.format_pr_body(diagnosis, FIX_PLAN, RUN_URL)
        self.assertIn("````text", body)


class FormatRefusalReportTests(unittest.TestCase):
    def setUp(self):
        self.report = pr.format_refusal_report(
            DIAGNOSIS,
            {
                "reason": "permission-scope fixes are never automated",
                "failure_class": "permission-scope",
            },
            RUN_URL,
        )

    def test_refusal_reason_and_class(self):
        self.assertIn("permission-scope fixes are never automated", self.report)
        self.assertIn("permission-scope", self.report)
        self.assertIn("refused to open a fix PR", self.report)

    def test_no_changes_made_and_run_link(self):
        self.assertIn("No files were changed", self.report)
        self.assertIn(RUN_URL, self.report)

    def test_evidence_and_human_statements(self):
        self.assertIn("```text", self.report)
        self.assertIn("Human review is required", self.report)
        self.assertIn("never auto-merges", self.report)


class BranchNameTests(unittest.TestCase):
    def test_branch_name_from_run_url(self):
        self.assertEqual(
            pr.branch_name(RUN_URL, "missing-dependency"),
            "ci-healer/fix-123456-missing-dependency",
        )

    def test_branch_name_from_bare_run_id(self):
        self.assertEqual(
            pr.branch_name(42, "workflow-config"),
            "ci-healer/fix-42-workflow-config",
        )

    def test_branch_name_sanitises_class(self):
        self.assertEqual(
            pr.branch_name(RUN_URL, "Weird Class!"),
            "ci-healer/fix-123456-weird-class",
        )

    def test_branch_name_without_run_id_raises(self):
        with self.assertRaises(ValueError):
            pr.branch_name("https://github.com/GeltraxGT/ci-healer", "unknown")

    def test_extract_run_id(self):
        self.assertEqual(pr.extract_run_id(RUN_URL), 123456)
        self.assertIsNone(pr.extract_run_id("https://example.com/nope"))
        self.assertIsNone(pr.extract_run_id(None))


class SecretPathTests(unittest.TestCase):
    def test_secretish_paths_detected(self):
        for path in (
            ".env",
            ".env.production",
            "config/secrets.yml",
            "aws-credentials.json",
            "deploy/private.key",
            "certs/server.pem",
            ".ssh/id_rsa",
            ".aws/config",
        ):
            self.assertTrue(pr.is_secret_path(path), path)

    def test_ordinary_paths_not_flagged(self):
        for path in (
            "requirements.txt",
            "src/app.py",
            ".github/workflows/ci.yml",
            "environment.py",
        ):
            self.assertFalse(pr.is_secret_path(path), path)


class OpenFixPrTests(unittest.TestCase):
    def _open(self, fix_plan=FIX_PLAN, diagnosis=DIAGNOSIS):
        """Run open_fix_pr in a temp dir with _run mocked; return (url, calls, dir)."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        calls = []

        def fake_run(cmd, cwd):
            calls.append(cmd)
            if cmd[:3] == ["gh", "pr", "create"]:
                return "https://github.com/GeltraxGT/ci-healer/pull/7"
            return ""

        with mock.patch.object(pr, "_run", side_effect=fake_run):
            url = pr.open_fix_pr(
                "GeltraxGT/ci-healer", fix_plan, diagnosis, RUN_URL, tmp.name
            )
        return url, calls, Path(tmp.name)

    def test_returns_pr_url_from_gh(self):
        url, _, _ = self._open()
        self.assertEqual(url, "https://github.com/GeltraxGT/ci-healer/pull/7")

    def test_branch_commit_push_create_sequence_and_never_merges(self):
        _, calls, _ = self._open()
        flat = [" ".join(cmd) for cmd in calls]
        self.assertIn(
            "git checkout -b ci-healer/fix-123456-missing-dependency", flat
        )
        self.assertTrue(any(c.startswith("git add -- requirements.txt") for c in flat))
        self.assertTrue(any(c.startswith("git commit") for c in flat))
        self.assertIn(
            "git push -u origin ci-healer/fix-123456-missing-dependency", flat
        )
        create = [cmd for cmd in calls if cmd[:3] == ["gh", "pr", "create"]]
        self.assertEqual(len(create), 1)
        self.assertIn("--repo", create[0])
        self.assertIn("GeltraxGT/ci-healer", create[0])
        body = create[0][create[0].index("--body") + 1]
        self.assertIn("Human review is required", body)
        # Never merge / approve / auto-merge, in any call.
        for cmd in calls:
            self.assertNotIn("merge", cmd)
            self.assertNotIn("--auto", cmd)

    def test_fix_files_written_to_workdir(self):
        _, _, workdir = self._open()
        self.assertEqual(
            (workdir / "requirements.txt").read_text(encoding="utf-8"),
            "requests==2.32.3\n",
        )

    def test_secret_path_refused_before_any_command_runs(self):
        plan = {
            "summary": "bad",
            "files": [{"path": ".env", "new_content": "TOKEN=x\n"}],
            "diff_lines": 1,
        }
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(pr, "_run") as run_mock:
                with self.assertRaises(pr.SecretPathRefusal):
                    pr.open_fix_pr(
                        "GeltraxGT/ci-healer", plan, DIAGNOSIS, RUN_URL, tmp
                    )
            run_mock.assert_not_called()
            self.assertFalse((Path(tmp) / ".env").exists())

    def test_path_traversal_refused_before_any_command_runs(self):
        plan = {
            "summary": "bad",
            "files": [{"path": "../outside.txt", "new_content": "x"}],
            "diff_lines": 1,
        }
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(pr, "_run") as run_mock:
                with self.assertRaises(ValueError):
                    pr.open_fix_pr(
                        "GeltraxGT/ci-healer", plan, DIAGNOSIS, RUN_URL, tmp
                    )
            run_mock.assert_not_called()

    def test_empty_fix_plan_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(pr, "_run") as run_mock:
                with self.assertRaises(ValueError):
                    pr.open_fix_pr(
                        "GeltraxGT/ci-healer",
                        {"summary": "nothing", "files": [], "diff_lines": 0},
                        DIAGNOSIS,
                        RUN_URL,
                        tmp,
                    )
            run_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
