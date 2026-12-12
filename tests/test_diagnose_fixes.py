"""Slice B tests: diagnose + fixes + CLI offline modes. No network."""
import json
import os
import tempfile
import unittest
from pathlib import Path

from healer.cli import main as cli_main, parse_log
from healer.diagnose import diagnose, llm_diagnose
from healer.fixes import MAX_DIFF_LINES, count_diff_lines, generate_fix, is_refusal

FIXTURES = Path(__file__).parent / "fixtures" / "logs"


def diag_fixture(name):
    text = (FIXTURES / name).read_text(encoding="utf-8")
    return diagnose(parse_log(text), {"repo": "GeltraxGT/ci-healer-sandbox"})


class TestDiagnoseClassification(unittest.TestCase):
    CASES = [
        ("missing_dependency.txt", "missing-dependency", 0.8),
        ("missing_dependency_yaml.txt", "missing-dependency", 0.8),
        ("workflow_python_version.txt", "workflow-config", 0.8),
        ("action_version.txt", "action-version", 0.8),
        ("test_assertion.txt", "test-assertion", 0.8),
        ("permission_scope.txt", "permission-scope", 0.8),
        ("network_flake.txt", "network-flake", 0.6),
        ("syntax_error.txt", "syntax-error", 0.8),
        ("import_error.txt", "import-error", 0.8),
        ("unknown.txt", "unknown", 0.0),
    ]

    def test_classification_and_confidence(self):
        for fixture, expected, min_conf in self.CASES:
            with self.subTest(fixture=fixture):
                d = diag_fixture(fixture)
                self.assertEqual(d["failure_class"], expected)
                self.assertGreaterEqual(d["confidence"], min_conf)
                self.assertLessEqual(d["confidence"], 1.0)
                self.assertTrue(d["summary"])
                self.assertIn("details", d)
                if expected != "unknown":
                    self.assertTrue(d["evidence"], "evidence must be real log lines")

    def test_unknown_confidence_is_low_and_no_fix(self):
        d = diag_fixture("unknown.txt")
        self.assertLess(d["confidence"], 0.5)
        self.assertIsNone(d["proposed_fix"])

    def test_missing_dependency_details_and_package_mapping(self):
        d = diag_fixture("missing_dependency.txt")
        self.assertEqual(d["details"]["module"], "requests")
        self.assertEqual(d["details"]["package"], "requests")
        d2 = diag_fixture("missing_dependency_yaml.txt")
        self.assertEqual(d2["details"]["module"], "yaml")
        self.assertEqual(d2["details"]["package"], "PyYAML")

    def test_module_package_map_common(self):
        for module, package in [("PIL", "Pillow"), ("cv2", "opencv-python"),
                                ("sklearn", "scikit-learn")]:
            parsed = {"steps": [], "error_lines": [
                {"line_no": 1, "text": f"ModuleNotFoundError: No module named '{module}'",
                 "context": []}],
                "annotations": [], "raw_tail": ""}
            d = diagnose(parsed, {})
            self.assertEqual(d["details"]["package"], package)

    def test_workflow_and_action_details(self):
        d = diag_fixture("workflow_python_version.txt")
        self.assertEqual(d["details"]["bad_python_version"], "3.99")
        d = diag_fixture("action_version.txt")
        self.assertEqual(d["details"]["action"], "actions/setup-python")
        self.assertEqual(d["details"]["requested_version"], "v9")

    def test_diagnose_only_classes_have_no_proposed_fix(self):
        for fixture in ("permission_scope.txt", "network_flake.txt",
                        "test_assertion.txt", "syntax_error.txt"):
            self.assertIsNone(diag_fixture(fixture)["proposed_fix"], fixture)

    def test_empty_and_malformed_input(self):
        for parsed in ({}, None, {"error_lines": None}, "junk"):
            d = diagnose(parsed, None)
            self.assertEqual(d["failure_class"], "unknown")

    def test_llm_hook_off_without_key(self):
        old = {k: os.environ.pop(k, None)
               for k in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY")}
        try:
            self.assertIsNone(llm_diagnose(parse_log("boom"), {}))
        finally:
            for k, v in old.items():
                if v is not None:
                    os.environ[k] = v


class FixTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rel, content):
        p = self.repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return p


class TestFixGeneration(FixTestBase):
    def test_missing_dependency_appends_requirement(self):
        self.write("requirements.txt", "click\n")
        plan = generate_fix(diag_fixture("missing_dependency.txt"), self.repo)
        self.assertFalse(is_refusal(plan), plan)
        self.assertEqual(plan["files"][0]["path"], "requirements.txt")
        self.assertEqual(plan["files"][0]["new_content"], "click\nrequests\n")
        self.assertEqual(plan["diff_lines"], 1)

    def test_missing_dependency_creates_requirements(self):
        plan = generate_fix(diag_fixture("missing_dependency_yaml.txt"), self.repo)
        self.assertFalse(is_refusal(plan), plan)
        self.assertEqual(plan["files"][0]["new_content"], "PyYAML\n")

    def test_missing_dependency_no_duplicate(self):
        self.write("requirements.txt", "Requests>=2.0\n")
        plan = generate_fix(diag_fixture("missing_dependency.txt"), self.repo)
        self.assertTrue(is_refusal(plan))
        self.assertIn("already", plan["reason"])

    def test_action_version_bump_preserves_formatting(self):
        self.write(".github/workflows/ci.yml",
                   "name: CI\njobs:\n  test:\n    steps:\n"
                   "      - uses: actions/checkout@v4\n"
                   "      - uses: actions/setup-python@v9\n"
                   "        with:\n          python-version: '3.12'\n")
        plan = generate_fix(diag_fixture("action_version.txt"), self.repo)
        self.assertFalse(is_refusal(plan), plan)
        new = plan["files"][0]["new_content"]
        self.assertIn("actions/setup-python@v5", new)
        self.assertIn("actions/checkout@v4", new)
        self.assertNotIn("@v9", new)

    def test_workflow_python_version_fix(self):
        self.write(".github/workflows/ci.yml",
                   "jobs:\n  test:\n    steps:\n"
                   "      - uses: actions/setup-python@v5\n"
                   "        with:\n          python-version: '3.99'\n")
        plan = generate_fix(diag_fixture("workflow_python_version.txt"), self.repo)
        self.assertFalse(is_refusal(plan), plan)
        self.assertIn("python-version: '3.12'", plan["files"][0]["new_content"])

    def test_import_error_known_rename(self):
        self.write("app.py", "from collections import Mapping\n\nx = Mapping\n")
        plan = generate_fix(diag_fixture("import_error.txt"), self.repo)
        self.assertFalse(is_refusal(plan), plan)
        self.assertIn("from collections.abc import Mapping",
                      plan["files"][0]["new_content"])


class TestSafetyRefusals(FixTestBase):
    def test_refused_classes(self):
        for fixture in ("permission_scope.txt", "network_flake.txt",
                        "test_assertion.txt", "syntax_error.txt", "unknown.txt"):
            with self.subTest(fixture=fixture):
                plan = generate_fix(diag_fixture(fixture), self.repo)
                self.assertTrue(is_refusal(plan), plan)
                self.assertTrue(plan["reason"])

    def test_unknown_action_not_guessed(self):
        d = {"failure_class": "action-version",
             "details": {"action": "someone/mystery-action",
                         "requested_version": "v9"}}
        self.write(".github/workflows/ci.yml",
                   "steps:\n  - uses: someone/mystery-action@v9\n")
        plan = generate_fix(d, self.repo)
        self.assertTrue(is_refusal(plan))

    def test_secret_path_refused(self):
        # A workflow file whose path matches the secret rail must never be
        # written, even if it contains the bad action ref.
        self.write(".github/workflows/secret-ci.yml",
                   "steps:\n  - uses: actions/setup-python@v9\n")
        plan = generate_fix(diag_fixture("action_version.txt"), self.repo)
        self.assertTrue(is_refusal(plan), plan)
        self.assertIn("secret", plan["reason"].lower())

    def test_permissions_block_never_modified(self):
        # Fixer only rewrites the uses: line; assert permissions survive
        # byte-identical in a successful plan (rail allows unchanged block).
        wf = ("permissions:\n  contents: read\njobs:\n  test:\n    steps:\n"
              "      - uses: actions/setup-python@v9\n")
        self.write(".github/workflows/ci.yml", wf)
        plan = generate_fix(diag_fixture("action_version.txt"), self.repo)
        self.assertFalse(is_refusal(plan), plan)
        self.assertIn("permissions:\n  contents: read\n",
                      plan["files"][0]["new_content"])

    def test_diff_cap(self):
        self.assertEqual(count_diff_lines("a\n", "b\n"), 2)
        self.assertGreater(
            count_diff_lines("", "\n".join(str(i) for i in range(100))), MAX_DIFF_LINES)
        # Oversized real fix: rename appears on >30 lines -> >60 changed.
        self.write("app.py", "from collections import Mapping\n" * 40)
        plan = generate_fix(diag_fixture("import_error.txt"), self.repo)
        self.assertTrue(is_refusal(plan), plan)
        self.assertIn("cap", plan["reason"])

    def test_bad_repo_path_and_bad_diagnosis(self):
        self.assertTrue(is_refusal(generate_fix(
            diag_fixture("missing_dependency.txt"), self.repo / "nope")))
        self.assertTrue(is_refusal(generate_fix(None, self.repo)))
        self.assertTrue(is_refusal(generate_fix({}, self.repo)))


class TestCliOffline(FixTestBase):
    def test_diagnose_log_file_exit_0(self):
        rc = cli_main(["diagnose", "--log-file",
                       str(FIXTURES / "missing_dependency.txt")])
        self.assertEqual(rc, 0)

    def test_diagnose_unknown_exit_2(self):
        rc = cli_main(["diagnose", "--log-file", str(FIXTURES / "unknown.txt")])
        self.assertEqual(rc, 2)

    def test_heal_dry_run_changes_nothing_and_logs(self):
        self.write("requirements.txt", "click\n")
        log = self.repo / "healer-log.json"
        rc = cli_main(["heal", "--log-file",
                       str(FIXTURES / "missing_dependency.txt"),
                       "--repo-path", str(self.repo), "--log", str(log)])
        self.assertEqual(rc, 0)
        self.assertEqual((self.repo / "requirements.txt").read_text(), "click\n")
        data = json.loads(log.read_text())
        self.assertEqual(data["version"], 1)
        self.assertEqual(data["entries"][-1]["action"], "dry_run")
        self.assertEqual(data["entries"][-1]["failure_class"], "missing-dependency")

    def test_heal_apply_writes_file(self):
        self.write("requirements.txt", "click\n")
        log = self.repo / "healer-log.json"
        rc = cli_main(["heal", "--log-file",
                       str(FIXTURES / "missing_dependency.txt"),
                       "--repo-path", str(self.repo), "--log", str(log),
                       "--apply"])
        self.assertEqual(rc, 0)
        self.assertEqual((self.repo / "requirements.txt").read_text(),
                         "click\nrequests\n")

    def test_heal_refused_exit_2_and_logs_refused(self):
        log = self.repo / "healer-log.json"
        rc = cli_main(["heal", "--log-file",
                       str(FIXTURES / "permission_scope.txt"),
                       "--repo-path", str(self.repo), "--log", str(log)])
        self.assertEqual(rc, 2)
        data = json.loads(log.read_text())
        self.assertEqual(data["entries"][-1]["action"], "refused")


if __name__ == "__main__":
    unittest.main()
