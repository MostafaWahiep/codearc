"""Run one grading job in a fresh process with a wall-clock deadline."""

import json
import logging
import os
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict
from pathlib import Path
from uuid import UUID, uuid4

from app.domain.submission_grade import (
    CaseOutcome,
    GradeOutcome,
    GradeSuite,
    GradedCase,
    SubmissionGrade,
    TestVisibility,
)
from app.domain.test_bundle import TestCategory
from app.infrastructure.grading.docker_subject_launcher import (
    DockerSandboxError,
    DockerSubjectLauncher,
)


logger = logging.getLogger(__name__)


class SupervisedSubmissionRunner:
    _BACKEND_ROOT = Path(__file__).resolve().parents[3]

    def __init__(
        self, snapshot_root: Path, *, timeout_seconds: float = 30
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("The grading timeout must be positive")
        self._snapshot_root = Path(snapshot_root).resolve()
        self._timeout_seconds = timeout_seconds

    def run(
        self,
        attempt_id: UUID,
        submission_id: UUID,
        suites: tuple[GradeSuite, ...],
    ) -> SubmissionGrade:
        started = time.monotonic()
        job_id = uuid4()
        process = None
        timed_out = False
        grade = None
        cleaned_up = True
        with tempfile.TemporaryDirectory(prefix="codearc-grading-job-") as directory:
            try:
                job = Path(directory)
                request = job / "request.json"
                result = job / "result.json"
                request.write_text(
                    json.dumps(
                        {
                            "job_id": str(job_id),
                            "attempt_id": str(attempt_id),
                            "submission_id": str(submission_id),
                            "snapshot_root": str(self._snapshot_root),
                            "suites": [asdict(suite) for suite in suites],
                        },
                        default=str,
                    ),
                    encoding="utf-8",
                )
                env = {
                    key: value for key, value in os.environ.items()
                    if not key.startswith("PYTEST_") and key != "PYTHONPATH"
                }
                process = subprocess.Popen(
                    [sys.executable, "-B", "-m", "runner.grade_submission", str(request), str(result)],
                    cwd=self._BACKEND_ROOT,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    start_new_session=True,
                )
                exit_code = process.wait(timeout=self._timeout_seconds)
                if exit_code != 0:
                    raise subprocess.CalledProcessError(exit_code, process.args)
                grade = self._read_result(result)
            except subprocess.TimeoutExpired:
                timed_out = True
            except (subprocess.SubprocessError, OSError, ValueError, KeyError, TypeError):
                logger.exception("Grading worker failed for submission %s", submission_id)
            finally:
                if process is not None:
                    if grade is None:
                        cleaned_up = self._stop_worker(process, job_id)
                    cleaned_up = self._cleanup_job(job_id) and cleaned_up

        if grade is not None and cleaned_up:
            return grade
        timed_out = timed_out or (grade is not None and grade.timed_out)
        return SubmissionGrade(
            outcome=GradeOutcome.TIMED_OUT if timed_out and cleaned_up else GradeOutcome.ERROR,
            duration_ms=round((time.monotonic() - started) * 1_000),
            message=(
                "Grading exceeded the total time limit."
                if timed_out and cleaned_up else "The grading worker could not complete the run."
            ),
            timed_out=timed_out,
        )

    @staticmethod
    def _stop_worker(process: subprocess.Popen, job_id: UUID) -> bool:
        try:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            logger.exception("Could not stop grading worker for job %s", job_id)
            return False
        return True

    @staticmethod
    def _cleanup_job(job_id: UUID) -> bool:
        try:
            DockerSubjectLauncher.cleanup_job(job_id)
        except DockerSandboxError:
            logger.exception("Could not remove all sandboxes for grading job %s", job_id)
            return False
        return True

    @staticmethod
    def _read_result(path: Path) -> SubmissionGrade:
        result = json.loads(path.read_text(encoding="utf-8"))
        return SubmissionGrade(
            outcome=GradeOutcome(result["outcome"]),
            cases=tuple(
                GradedCase(
                    level_id=case["level_id"],
                    category=TestCategory(case["category"]),
                    visibility=TestVisibility(case["visibility"]),
                    outcome=CaseOutcome(case["outcome"]),
                    name=case["name"],
                    message=case["message"],
                )
                for case in result["cases"]
            ),
            collected_count=result["collected_count"],
            duration_ms=result["duration_ms"],
            message=result["message"],
            timed_out=result["timed_out"],
        )
