"""Tests for healer.github_api, healer.watch and healer.parse.

Pure stdlib, no network: the transport layer is mocked wherever watch is
exercised, and github_api itself is tested against mocked urllib/subprocess.
"""

import io
import json
import os
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from healer import github_api, parse, watch

FIXTURES = Path(__file__).parent / "fixtures" / "parse"


def load_fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


# --------------------------------------------------------------------------
# healer.github_api
# --------------------------------------------------------------------------


class GitHubApiGhModeTests(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("GITHUB_TOKEN", None)

    def test_api_get_uses_gh_and_parses_json(self):
        completed = mock.Mock(
            returncode=0, stdout=json.dumps({"ok": True}).encode(), stderr=b""
        )
        with mock.patch.object(
            github_api.subprocess, "run", return_value=completed
        ) as run:
            self.assertEqual(github_api.api_get("repos/o/r/actions/runs"), {"ok": True})
        run.assert_called_once()
        self.assertEqual(
            run.call_args.args[0], ["gh", "api", "repos/o/r/actions/runs"]
        )

    def test_api_get_text_uses_gh(self):
        completed = mock.Mock(returncode=0, stdout=b"log line\n", stderr=b"")
        with mock.patch.object(github_api.subprocess, "run", return_value=completed):
            self.assertEqual(
                github_api.api_get_text("repos/o/r/actions/jobs/1/logs"), "log line\n"
            )

    def test_gh_http_error_raises_with_status(self):
        completed = mock.Mock(
            returncode=1, stdout=b"", stderr=b"gh: Not Found (HTTP 404)\n"
        )
        with mock.patch.object(github_api.subprocess, "run", return_value=completed):
            with self.assertRaises(github_api.HealerAPIError) as caught:
                github_api.api_get("repos/o/nope/actions/runs")
        self.assertEqual(caught.exception.status, 404)
        self.assertIn("Not Found", caught.exception.message)

    def test_missing_gh_binary_raises_clear_error(self):
        with mock.patch.object(
            github_api.subprocess, "run", side_effect=FileNotFoundError
        ):
            with self.assertRaises(github_api.HealerAPIError) as caught:
                github_api.api_get("repos/o/r")
        self.assertIsNone(caught.exception.status)
        self.assertIn("GITHUB_TOKEN", caught.exception.message)


class GitHubApiTokenModeTests(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, {"GITHUB_TOKEN": "test-token-value"})
        env.start()
        self.addCleanup(env.stop)

    def _mock_opener(self, body: bytes):
        response = mock.MagicMock()
        response.read.return_value = body
        response.__enter__.return_value = response
        opener = mock.Mock()
        opener.open.return_value = response
        return opener

    def test_api_get_sends_bearer_token_to_api_github(self):
        opener = self._mock_opener(json.dumps({"id": 7}).encode())
        with mock.patch.object(
            github_api.urllib.request, "build_opener", return_value=opener
        ):
            self.assertEqual(github_api.api_get("repos/o/r/actions/runs/7"), {"id": 7})
        request = opener.open.call_args.args[0]
        self.assertEqual(
            request.full_url, "https://api.github.com/repos/o/r/actions/runs/7"
        )
        self.assertEqual(request.get_header("Authorization"), "Bearer test-token-value")

    def test_http_error_message_extracted_and_token_not_leaked(self):
        body = json.dumps({"message": "Bad credentials"}).encode()
        error = urllib.error.HTTPError(
            url="https://api.github.com/repos/o/r",
            code=401,
            msg="Unauthorized",
            hdrs=None,
            fp=io.BytesIO(body),
        )
        opener = mock.Mock()
        opener.open.side_effect = error
        with mock.patch.object(
            github_api.urllib.request, "build_opener", return_value=opener
        ):
            with self.assertRaises(github_api.HealerAPIError) as caught:
                github_api.api_get("repos/o/r")
        self.assertEqual(caught.exception.status, 401)
        self.assertEqual(caught.exception.message, "Bad credentials")
        self.assertNotIn("test-token-value", str(caught.exception))

    def test_redirect_strips_authorization_cross_host_only(self):
        handler = github_api._NoAuthRedirectHandler()
        request = urllib.request.Request(
            "https://api.github.com/repos/o/r/actions/jobs/1/logs",
            headers={"Authorization": "Bearer test-token-value"},
        )
        cross_host = handler.redirect_request(
            request,
            None,
            302,
            "Found",
            {},
            "https://productionresultssa.blob.core.windows.net/logs?sig=abc",
        )
        self.assertIsNone(cross_host.get_header("Authorization"))

        same_host = handler.redirect_request(
            request, None, 302, "Found", {}, "https://api.github.com/other"
        )
        self.assertEqual(
            same_host.get_header("Authorization"), "Bearer test-token-value"
        )


# --------------------------------------------------------------------------
# healer.watch
# --------------------------------------------------------------------------

RAW_RUN = {
    "id": 12345,
    "name": "CI",
    "head_branch": "main",
    "head_sha": "abc123",
    "html_url": "https://github.com/o/r/actions/runs/12345",
    "created_at": "2026-12-12T06:56:00Z",
    "conclusion": "failure",
    "event": "push",
}


class WatchTests(unittest.TestCase):
    def test_list_failed_runs_maps_fields(self):
        payload = {"total_count": 1, "workflow_runs": [RAW_RUN]}
        with mock.patch.object(
            watch.github_api, "api_get", return_value=payload
        ) as api_get:
            runs = watch.list_failed_runs("o/r", limit=5)
        api_get.assert_called_once_with(
            "repos/o/r/actions/runs?status=failure&per_page=5"
        )
        self.assertEqual(
            runs,
            [
                {
                    "id": 12345,
                    "name": "CI",
                    "branch": "main",
                    "sha": "abc123",
                    "url": "https://github.com/o/r/actions/runs/12345",
                    "created_at": "2026-12-12T06:56:00Z",
                    "conclusion": "failure",
                    "event": "push",
                }
            ],
        )

    def test_list_failed_runs_respects_limit(self):
        payload = {"workflow_runs": [dict(RAW_RUN, id=i) for i in range(5)]}
        with mock.patch.object(watch.github_api, "api_get", return_value=payload):
            self.assertEqual(len(watch.list_failed_runs("o/r", limit=2)), 2)

    def test_get_run(self):
        with mock.patch.object(
            watch.github_api, "api_get", return_value=RAW_RUN
        ) as api_get:
            run = watch.get_run("o/r", 12345)
        api_get.assert_called_once_with("repos/o/r/actions/runs/12345")
        self.assertEqual(run["id"], 12345)
        self.assertEqual(run["branch"], "main")

    def test_invalid_repo_rejected(self):
        with self.assertRaises(ValueError):
            watch.list_failed_runs("not-a-repo")

    def _jobs_payload(self):
        return {
            "jobs": [
                {"id": 1, "name": "test (3.12)", "conclusion": "failure"},
                {"id": 2, "name": "lint", "conclusion": "success"},
                {"id": 3, "name": "deploy", "conclusion": "skipped"},
            ]
        }

    def test_fetch_job_logs_caches_and_never_refetches(self):
        with tempfile.TemporaryDirectory() as cache_dir:
            with mock.patch.object(
                watch.github_api, "api_get", return_value=self._jobs_payload()
            ), mock.patch.object(
                watch.github_api,
                "api_get_text",
                side_effect=lambda path: f"log for {path}\n",
            ) as api_get_text:
                first = watch.fetch_job_logs("o/r", 99, cache_dir)
                second = watch.fetch_job_logs("o/r", 99, cache_dir)

            # Skipped job omitted; both real jobs fetched exactly once total.
            self.assertEqual(sorted(first), ["lint", "test (3.12)"])
            self.assertEqual(first, second)
            self.assertEqual(api_get_text.call_count, 2)
            api_get_text.assert_any_call("repos/o/r/actions/jobs/1/logs")

            cache_file = Path(cache_dir) / "o-r" / "99" / "test-3.12.log"
            self.assertTrue(cache_file.is_file())
            self.assertEqual(cache_file.read_text(), first["test (3.12)"])

    def test_fetch_job_logs_uses_preexisting_cache(self):
        with tempfile.TemporaryDirectory() as cache_dir:
            run_cache = Path(cache_dir) / "o-r" / "99"
            run_cache.mkdir(parents=True)
            (run_cache / "lint.log").write_text("cached lint log\n")
            with mock.patch.object(
                watch.github_api, "api_get", return_value=self._jobs_payload()
            ), mock.patch.object(
                watch.github_api, "api_get_text", return_value="fresh log\n"
            ) as api_get_text:
                logs = watch.fetch_job_logs("o/r", 99, cache_dir)
            self.assertEqual(logs["lint"], "cached lint log\n")
            fetched_paths = [call.args[0] for call in api_get_text.call_args_list]
            self.assertEqual(fetched_paths, ["repos/o/r/actions/jobs/1/logs"])

    def test_fetch_job_logs_skips_404_but_propagates_other_errors(self):
        jobs = {
            "jobs": [
                {"id": 1, "name": "expired", "conclusion": "failure"},
                {"id": 2, "name": "ok", "conclusion": "failure"},
            ]
        }
        with tempfile.TemporaryDirectory() as cache_dir:
            with mock.patch.object(
                watch.github_api, "api_get", return_value=jobs
            ), mock.patch.object(
                watch.github_api,
                "api_get_text",
                side_effect=[
                    github_api.HealerAPIError(404, "Not Found"),
                    "ok log\n",
                ],
            ):
                logs = watch.fetch_job_logs("o/r", 99, cache_dir)
            self.assertEqual(logs, {"ok": "ok log\n"})

            with mock.patch.object(
                watch.github_api, "api_get", return_value=jobs
            ), mock.patch.object(
                watch.github_api,
                "api_get_text",
                side_effect=github_api.HealerAPIError(500, "Server Error"),
            ):
                with self.assertRaises(github_api.HealerAPIError):
                    watch.fetch_job_logs("o/r", 100, cache_dir)

    def test_fetch_job_logs_duplicate_names_disambiguated(self):
        jobs = {
            "jobs": [
                {"id": 1, "name": "test", "conclusion": "failure"},
                {"id": 2, "name": "test", "conclusion": "failure"},
            ]
        }
        with tempfile.TemporaryDirectory() as cache_dir:
            with mock.patch.object(
                watch.github_api, "api_get", return_value=jobs
            ), mock.patch.object(
                watch.github_api,
                "api_get_text",
                side_effect=["first\n", "second\n"],
            ):
                logs = watch.fetch_job_logs("o/r", 99, cache_dir)
        self.assertEqual(logs, {"test": "first\n", "test (2)": "second\n"})


# --------------------------------------------------------------------------
# healer.parse
# --------------------------------------------------------------------------


class ParsePytestFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.parsed = parse.parse_log(load_fixture("pytest_module_not_found.txt"))

    def test_steps_split_on_groups(self):
        names = [step["name"] for step in self.parsed["steps"]]
        self.assertEqual(
            names,
            [
                "(outside steps)",
                "Run actions/checkout@v4",
                "Set up Python 3.12",
                "Run tests",
            ],
        )

    def test_timestamps_and_ansi_stripped(self):
        all_lines = [line for step in self.parsed["steps"] for line in step["lines"]]
        for line in all_lines:
            self.assertNotIn("\x1b", line)
            self.assertFalse(line.startswith("2026-"), line)
        self.assertIn("ModuleNotFoundError: No module named 'requests'", all_lines)

    def test_traceback_exception_is_error_line_with_block_context(self):
        matches = [
            error
            for error in self.parsed["error_lines"]
            if error["text"] == "ModuleNotFoundError: No module named 'requests'"
        ]
        self.assertEqual(len(matches), 1)
        context = matches[0]["context"]
        self.assertIn("Traceback (most recent call last):", context)
        self.assertTrue(any("test_weather.py" in line for line in context))
        self.assertTrue(any("import requests" in line for line in context))

    def test_error_annotation_and_exit_code_surfaced(self):
        self.assertIn(
            "error: Process completed with exit code 2.", self.parsed["annotations"]
        )
        texts = [error["text"] for error in self.parsed["error_lines"]]
        self.assertIn("##[error]Process completed with exit code 2.", texts)
        self.assertTrue(any("ERROR collecting" in text for text in texts))
        self.assertTrue(any(text.startswith("ImportError while") for text in texts))

    def test_line_numbers_are_one_based_original_positions(self):
        raw_lines = load_fixture("pytest_module_not_found.txt").splitlines()
        expected = next(
            i + 1 for i, line in enumerate(raw_lines) if "ModuleNotFoundError" in line
        )
        actual = next(
            error["line_no"]
            for error in self.parsed["error_lines"]
            if "ModuleNotFoundError" in error["text"]
        )
        self.assertEqual(actual, expected)


class ParseSetupPythonFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.parsed = parse.parse_log(load_fixture("setup_python_version_error.txt"))

    def test_annotations_collected(self):
        self.assertEqual(len(self.parsed["annotations"]), 2)
        self.assertIn("3.99", self.parsed["annotations"][0])
        self.assertTrue(self.parsed["annotations"][0].startswith("error: "))

    def test_error_lines_include_version_not_found(self):
        texts = [error["text"] for error in self.parsed["error_lines"]]
        self.assertTrue(any("was not found for Ubuntu" in text for text in texts))
        # The plain "not available" line is not itself flagged as an error.
        self.assertFalse(any("is not available" in text for text in texts))

    def test_last_step_is_setup_python(self):
        self.assertEqual(
            self.parsed["steps"][-1]["name"], "Run actions/setup-python@v5"
        )


class ParseActionResolutionFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.parsed = parse.parse_log(load_fixture("action_resolution_error.txt"))

    def test_no_groups_means_single_step(self):
        self.assertEqual(len(self.parsed["steps"]), 1)
        self.assertEqual(self.parsed["steps"][0]["name"], "log")
        self.assertEqual(len(self.parsed["steps"][0]["lines"]), 8)

    def test_unable_to_resolve_action_surfaced(self):
        texts = [error["text"] for error in self.parsed["error_lines"]]
        self.assertTrue(any("Unable to resolve action" in text for text in texts))
        self.assertEqual(
            self.parsed["annotations"],
            ["error: Unable to resolve action `actions/checkout@v99`, not found"],
        )


class ParseUnitTests(unittest.TestCase):
    def test_empty_log(self):
        parsed = parse.parse_log("")
        self.assertEqual(parsed["steps"], [{"name": "log", "lines": []}])
        self.assertEqual(parsed["error_lines"], [])
        self.assertEqual(parsed["annotations"], [])
        self.assertEqual(parsed["raw_tail"], "")

    def test_raw_tail_is_last_80_lines(self):
        text = "\n".join(f"line {i}" for i in range(200))
        tail = parse.parse_log(text)["raw_tail"].splitlines()
        self.assertEqual(len(tail), 80)
        self.assertEqual(tail[0], "line 120")
        self.assertEqual(tail[-1], "line 199")

    def test_generic_error_patterns_and_context(self):
        text = "\n".join(
            [
                "starting",
                "FAILED tests/test_x.py::test_y - assert 1 == 2",
                "Error: something broke",
                "bash: frobnicate: command not found",
                "done",
            ]
        )
        errors = parse.parse_log(text)["error_lines"]
        self.assertEqual([error["line_no"] for error in errors], [2, 3, 4])
        self.assertEqual(
            errors[0]["context"],
            [
                "starting",
                "Error: something broke",
                "bash: frobnicate: command not found",
            ],
        )

    def test_workflow_command_annotation(self):
        parsed = parse.parse_log("::error file=app.py,line=3::boom\n")
        self.assertEqual(parsed["annotations"], ["error: boom"])
        self.assertEqual(len(parsed["error_lines"]), 1)

    def test_truncated_traceback_still_surfaced(self):
        text = "Traceback (most recent call last):\n  File \"x.py\", line 1, in <module>\n"
        errors = parse.parse_log(text)["error_lines"]
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]["text"], "Traceback (most recent call last):")

    def test_ansi_and_timestamp_stripping_inline(self):
        text = "2026-12-12T06:56:00.1234567Z \x1b[31mred error: bad\x1b[0m\n"
        parsed = parse.parse_log(text)
        self.assertEqual(parsed["steps"][0]["lines"], ["red error: bad"])
        self.assertEqual(parsed["error_lines"][0]["text"], "red error: bad")


if __name__ == "__main__":
    unittest.main()
