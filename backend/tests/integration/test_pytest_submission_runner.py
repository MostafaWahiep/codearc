import os
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from app.domain.submission_grade import (
    CaseOutcome, GradeOutcome, GradeSuite, TestVisibility,
)
from app.domain.test_bundle import TestCategory
from app.infrastructure.grading.docker_subject_launcher import DockerSubjectLauncher
from app.infrastructure.grading.pytest_submission_runner import PytestSubmissionRunner
from app.infrastructure.grading.python_subject_client import SubjectProcessError


class PytestSubmissionRunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self._root = Path(directory).resolve()
        self._launcher = Mock(spec=DockerSubjectLauncher)
        self._launcher.for_submission.return_value = nullcontext(None)
        self._runner = PytestSubmissionRunner(self._launcher)

    def test_filtered_cases_cannot_produce_a_pass(self) -> None:
        public = self._suite("public", TestVisibility.PUBLIC, TestCategory.CURRENT)
        self._write(public, "def test_first(): pass\ndef test_second(): pass\n")
        with patch.dict(os.environ, {"PYTEST_ADDOPTS": "-k test_first"}):
            result = self._run(public)

        self.assertEqual(result.outcome, GradeOutcome.ERROR)
        self.assertEqual(result.collected_count, 2)
        self.assertEqual(result.passed_count, 1)
        self.assertIn("filtered", result.message)

    def test_silently_dropped_case_cannot_produce_a_pass(self) -> None:
        public = self._suite("public", TestVisibility.PUBLIC, TestCategory.CURRENT)
        self._write(public, "def test_first(): pass\ndef test_second(): pass\n")
        (public.path / "conftest.py").write_text(
            "def pytest_collection_modifyitems(items):\n    items.pop()\n",
            encoding="utf-8",
        )

        result = self._run(public)

        self.assertEqual(result.outcome, GradeOutcome.ERROR)
        self.assertEqual((result.collected_count, result.passed_count), (2, 1))

    def test_fixture_assertion_is_a_grader_failure(self) -> None:
        public = self._suite("public", TestVisibility.PUBLIC, TestCategory.CURRENT)
        self._write(
            public,
            "import pytest\n"
            "@pytest.fixture\n"
            "def broken_fixture():\n    assert False\n"
            "def test_with_fixture(broken_fixture): pass\n",
        )
        with self.assertLogs("app.infrastructure.grading.pytest_submission_runner"):
            result = self._run(public)

        self.assertEqual(result.outcome, GradeOutcome.ERROR)
        self.assertEqual(result.cases[0].outcome, CaseOutcome.ERROR)

    def test_invalid_learner_result_is_a_failure(self) -> None:
        public = self._suite("public", TestVisibility.PUBLIC, TestCategory.CURRENT)
        self._write(
            public,
            "def test_list(make_subject):\n"
            "    subject = make_subject('search_engine', 'SearchEngine')\n"
            "    matches = subject.search_term('python')\n"
            "    assert isinstance(matches, list)\n"
            "    assert sorted(matches) == ['doc-1']\n",
        )
        client = Mock()
        client.call.return_value = None
        self._launcher.for_submission.return_value = nullcontext(client)

        result = self._run(public)

        self.assertEqual(result.outcome, GradeOutcome.FAILED)
        self.assertEqual(result.cases[0].outcome, CaseOutcome.FAILED)

    def test_process_exit_stops_the_run_and_preserves_the_failure(self) -> None:
        public = self._suite("public", TestVisibility.PUBLIC, TestCategory.CURRENT)
        self._write(
            public,
            "def test_first(make_subject):\n"
            "    subject = make_subject('search_engine', 'SearchEngine')\n"
            "    subject.search_term('python')\n"
            "def test_second(make_subject):\n"
            "    make_subject('search_engine', 'SearchEngine')\n",
        )
        client = Mock()
        client.create.return_value = 0
        client.call.side_effect = SubjectProcessError(
            "ProcessExited", "The submission exited before replying"
        )
        self._launcher.for_submission.return_value = nullcontext(client)

        result = self._run(public)

        self.assertEqual(result.outcome, GradeOutcome.FAILED)
        self.assertEqual(result.collected_count, 2)
        self.assertEqual(len(result.cases), 1)
        self.assertEqual(result.cases[0].outcome, CaseOutcome.FAILED)
        self.assertIn("The submission exited before replying", result.message)
        client.create.assert_called_once_with("search_engine", "SearchEngine")

    def test_private_failures_only_show_safe_details(self) -> None:
        public = self._suite("public", TestVisibility.PUBLIC, TestCategory.CURRENT)
        private = self._suite("private", TestVisibility.PRIVATE, TestCategory.REGRESSION)
        self._write(public, "def test_public_check():\n    assert True\n")
        self._write(
            private,
            "def test_hidden_name():\n    assert False, 'hidden assertion detail'\n",
        )

        result = self._run(public, private)

        self.assertEqual(result.outcome, GradeOutcome.FAILED)
        self.assertEqual((result.collected_count, result.passed_count, result.failed_count), (2, 1, 1))
        self.assertEqual(result.cases[0].name, "test_public_check")
        failure = result.cases[1]
        self.assertEqual(failure.outcome, CaseOutcome.FAILED)
        self.assertEqual(failure.category, TestCategory.REGRESSION)
        self.assertIsNone(failure.name)
        self.assertEqual(failure.message, "A private test failed.")
        self.assertNotIn("hidden", repr(result))

    def test_reports_timeouts_separately_from_wrong_answers(self) -> None:
        public = self._suite("public", TestVisibility.PUBLIC, TestCategory.CURRENT)
        self._write(
            public,
            "from app.infrastructure.grading.python_subject_client import AdapterTimeout\n"
            "def test_timeout():\n    raise AdapterTimeout('internal details')\n"
            "def test_after_timeout(): pass\n",
        )

        result = self._run(public)

        self.assertEqual(result.outcome, GradeOutcome.TIMED_OUT)
        self.assertTrue(result.timed_out)
        self.assertEqual(result.collected_count, 2)
        self.assertEqual(len(result.cases), 1)
        self.assertEqual(result.failed_count, 1)
        self.assertNotIn("internal details", repr(result))

    def test_empty_or_unexecuted_suites_cannot_pass(self) -> None:
        current = self._suite("current", TestVisibility.PUBLIC, TestCategory.CURRENT)
        regression = self._suite("regression", TestVisibility.PUBLIC, TestCategory.REGRESSION)
        self._write(regression, "def test_regression_check():\n    assert True\n")

        self.assertEqual(self._run(current).outcome, GradeOutcome.ERROR)
        self.assertEqual(self._run(current, regression).outcome, GradeOutcome.ERROR)

    def test_cleanup_error_preserves_timeout_information(self) -> None:
        public = self._suite("public", TestVisibility.PUBLIC, TestCategory.CURRENT)
        self._write(
            public,
            "import pytest\n"
            "from app.infrastructure.grading.python_subject_client import AdapterTimeout\n"
            "@pytest.fixture\n"
            "def cleanup():\n    yield\n    raise RuntimeError('cleanup failed')\n"
            "def test_timeout(cleanup):\n    raise AdapterTimeout('deadline')\n",
        )

        result = self._run(public)

        self.assertEqual(result.outcome, GradeOutcome.ERROR)
        self.assertTrue(result.timed_out)

    def _suite(self, name: str, visibility: TestVisibility, category: TestCategory) -> GradeSuite:
        path = self._root / name
        path.mkdir()
        return GradeSuite(name, category, visibility, path)

    @staticmethod
    def _write(suite: GradeSuite, content: str) -> None:
        (suite.path / "test_sample.py").write_text(content, encoding="utf-8")

    def _run(self, *suites: GradeSuite):
        return self._runner.run(uuid4(), uuid4(), suites)
