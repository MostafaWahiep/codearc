"""Run trusted pytest suites around a sandboxed submission."""

import logging
import os
import time
from uuid import UUID

import pytest

from app.domain.submission_grade import (
    CaseOutcome,
    GradeOutcome,
    GradeSuite,
    GradedCase,
    SubmissionGrade,
    TestVisibility,
)
from app.infrastructure.grading.docker_subject_launcher import (
    DockerSandboxError,
    DockerSubjectLauncher,
)
from app.infrastructure.grading.python_subject_client import (
    AdapterConnectionError,
    AdapterTimeout,
    SubjectCallError,
    SubjectProcessError,
)
from app.infrastructure.grading.python_subject_fixtures import PythonSubjectFixtures
from app.repositories.submission_snapshot_store import SnapshotStoreError


logger = logging.getLogger(__name__)


class PytestSubmissionRunner:
    def __init__(self, launcher: DockerSubjectLauncher) -> None:
        self._launcher = launcher

    def run(
        self,
        attempt_id: UUID,
        submission_id: UUID,
        suites: tuple[GradeSuite, ...],
    ) -> SubmissionGrade:
        if not suites:
            return SubmissionGrade(
                outcome=GradeOutcome.ERROR, message="No grading suites were selected."
            )

        started = time.monotonic()
        report = _GradingReport(suites)
        try:
            with self._launcher.for_submission(attempt_id, submission_id) as client:
                exit_code = pytest.main(
                    [
                        "-p", "no:terminal",
                        "-p", "no:cacheprovider",
                        "-c", os.devnull,
                        "--disable-plugin-autoload",
                        "--import-mode=importlib",
                        f"--rootdir={suites[0].path.anchor}",
                        *(str(suite.path) for suite in suites),
                    ],
                    plugins=[PythonSubjectFixtures(client), report],
                )
        except (DockerSandboxError, SnapshotStoreError, OSError):
            logger.exception("Could not run grading for submission %s", submission_id)
            exit_code = pytest.ExitCode.INTERNAL_ERROR

        return report.result(exit_code, round((time.monotonic() - started) * 1_000))


class _GradingReport:
    _PRIORITY = {
        CaseOutcome.PASSED: 0,
        CaseOutcome.SKIPPED: 1,
        CaseOutcome.FAILED: 2,
        CaseOutcome.TIMED_OUT: 3,
        CaseOutcome.ERROR: 4,
    }

    def __init__(self, suites: tuple[GradeSuite, ...]) -> None:
        self._suites = suites
        self._collected_count = 0
        self._discovered: set[str] = set()
        self._items: dict[str, GradeSuite] = {}
        self._cases: dict[str, GradedCase] = {}
        self._timed_out = False
        self._subject_process_failure: str | None = None
        self._deselected = False

    def pytest_deselected(self, items: list[pytest.Item]) -> None:
        if items:
            self._deselected = True

    def pytest_itemcollected(self, item: pytest.Item) -> None:
        self._discovered.add(item.nodeid)

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        self._collected_count = len(self._discovered)
        if self._discovered != {item.nodeid for item in session.items}:
            self._deselected = True
        for item in session.items:
            path = item.path.resolve()
            suites = [suite for suite in self._suites if path.is_relative_to(suite.path)]
            if len(suites) == 1:
                self._items[item.nodeid] = suites[0]

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_makereport(self, item: pytest.Item, call: pytest.CallInfo):
        report = yield
        suite = self._items.get(item.nodeid)
        if suite is None or (report.passed and report.when != "call"):
            return report

        error = call.excinfo.value if call.excinfo is not None else None
        outcome = self._case_outcome(report, error)
        if outcome == CaseOutcome.TIMED_OUT:
            self._timed_out = True
            item.session.shouldfail = "The submitted code exceeded the time limit."
        elif isinstance(error, SubjectProcessError):
            self._subject_process_failure = str(error)
            item.session.shouldfail = self._subject_process_failure
        elif isinstance(error, AdapterConnectionError):
            item.session.shouldfail = "The grader lost its connection to the submission."

        if outcome == CaseOutcome.ERROR and error is not None:
            logger.warning(
                "Grader error during pytest %s",
                report.when,
                exc_info=error,
            )
        previous = self._cases.get(item.nodeid)
        if previous is None or self._PRIORITY[outcome] > self._PRIORITY[previous.outcome]:
            public = suite.visibility == TestVisibility.PUBLIC
            self._cases[item.nodeid] = GradedCase(
                level_id=suite.level_id,
                category=suite.category,
                visibility=suite.visibility,
                outcome=outcome,
                name=item.name if public else None,
                message=self._message(outcome, public),
            )
        return report

    @staticmethod
    def _case_outcome(report: pytest.TestReport, error: BaseException | None) -> CaseOutcome:
        if report.skipped or getattr(report, "wasxfail", None) is not None:
            return CaseOutcome.SKIPPED
        if report.passed:
            return CaseOutcome.PASSED
        if isinstance(error, AdapterTimeout):
            return CaseOutcome.TIMED_OUT
        if isinstance(error, SubjectCallError) or (
            report.when == "call" and isinstance(error, (AssertionError, pytest.fail.Exception))
        ):
            return CaseOutcome.FAILED
        return CaseOutcome.ERROR

    @staticmethod
    def _message(outcome: CaseOutcome, public: bool) -> str | None:
        if outcome == CaseOutcome.FAILED:
            return "The test failed." if public else "A private test failed."
        if outcome == CaseOutcome.TIMED_OUT:
            return "The submitted code exceeded the time limit."
        if outcome == CaseOutcome.ERROR:
            return "The grader could not complete this check."
        if outcome == CaseOutcome.SKIPPED:
            return "A required check was skipped."
        return None

    def result(self, exit_code: int, duration_ms: int) -> SubmissionGrade:
        cases = tuple(self._cases.values())
        outcomes = {case.outcome for case in cases}
        message = None
        if self._deselected:
            outcome = GradeOutcome.ERROR
            message = "The grader filtered out required tests."
        elif exit_code == pytest.ExitCode.NO_TESTS_COLLECTED:
            outcome = GradeOutcome.ERROR
            message = "The grader did not collect any tests."
        elif (
            exit_code not in (pytest.ExitCode.OK, pytest.ExitCode.TESTS_FAILED)
            or self._collected_count == 0
            or set(self._items.values()) != set(self._suites)
            or outcomes.intersection((CaseOutcome.ERROR, CaseOutcome.SKIPPED))
        ):
            outcome = GradeOutcome.ERROR
            message = "The grader could not complete every required check."
        elif self._timed_out:
            outcome = GradeOutcome.TIMED_OUT
        elif self._subject_process_failure is not None:
            outcome = GradeOutcome.FAILED
            message = self._subject_process_failure
        elif len(cases) != self._collected_count:
            outcome = GradeOutcome.ERROR
            message = "The grader could not complete every required check."
        elif CaseOutcome.FAILED in outcomes:
            outcome = GradeOutcome.FAILED
        elif exit_code == pytest.ExitCode.OK:
            outcome = GradeOutcome.PASSED
        else:
            outcome = GradeOutcome.ERROR
            message = "The grader returned an unexpected result."

        return SubmissionGrade(
            outcome=outcome,
            cases=cases,
            collected_count=self._collected_count,
            duration_ms=duration_ms,
            message=message,
            timed_out=self._timed_out,
        )
