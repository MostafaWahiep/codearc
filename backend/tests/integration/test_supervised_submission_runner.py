import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from app.domain.submission import (
    SnapshotContext, SourceFile, SourceSnapshot, Submission, SubmissionStatus,
)
from app.domain.submission_grade import GradeOutcome, GradeSuite, TestVisibility
from app.domain.test_bundle import TestCategory
from app.infrastructure.grading.docker_subject_launcher import DockerSubjectLauncher
from app.infrastructure.grading.supervised_submission_runner import SupervisedSubmissionRunner
from app.infrastructure.local_submission_snapshot_store import LocalSubmissionSnapshotStore


@unittest.skipUnless(os.environ.get("CODEARC_TEST_DOCKER") == "1", "Requires Docker")
class SupervisedSubmissionRunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self._snapshot_root = root / "snapshots"
        self._store = LocalSubmissionSnapshotStore(self._snapshot_root)
        self._suite_path = root / "suite"
        self._suite_path.mkdir()
        self._suite = GradeSuite(
            "count-items", TestCategory.CURRENT, TestVisibility.PUBLIC,
            self._suite_path,
        )
        self._submission = self._save(SourceFile("tally.py", "# fixture"))
        self._cleanup = self.enterContext(
            patch.object(
                DockerSubjectLauncher, "cleanup_job", wraps=DockerSubjectLauncher.cleanup_job
            )
        )

    def test_fresh_process_ignores_host_pytest_filters_and_module_state(self) -> None:
        (self._suite_path / "test_sample.py").write_text(
            "count = 0\n"
            "def test_first():\n    global count\n    count += 1\n"
            "def test_second():\n    assert count == 1\n",
            encoding="utf-8",
        )
        with patch.dict(os.environ, {"PYTEST_ADDOPTS": "-k test_first"}):
            for _ in range(2):
                grade = self._run(timeout=10)
                self.assertEqual(grade.outcome, GradeOutcome.PASSED)
                self.assertEqual(grade.passed_count, 2)

    def test_grades_a_multifile_python_project_with_two_live_subjects(self) -> None:
        self._submission = self._save(
            SourceFile(
                "tally.py",
                "from steps import next_total\n"
                "class Tally:\n"
                "    def __init__(self, start, step=1):\n"
                "        self.total = start\n"
                "        self.step = step\n"
                "    def increment(self):\n"
                "        self.total = next_total(self.total, self.step)\n"
                "        return self.total\n",
            ),
            SourceFile("steps.py", "def next_total(total, step):\n    return total + step\n"),
        )
        (self._suite_path / "test_tally.py").write_text(
            "def test_independent_tallies(make_subject):\n"
            "    first = make_subject('tally', 'Tally', 0, step=2)\n"
            "    second = make_subject('tally', 'Tally', 10)\n"
            "    assert first.increment() == 2\n"
            "    assert second.increment() == 11\n"
            "    assert first.increment() == 4\n",
            encoding="utf-8",
        )

        grade = self._run(timeout=10)

        self.assertEqual(grade.outcome, GradeOutcome.PASSED)
        self.assertEqual(grade.passed_count, 1)

    def test_total_deadline_covers_a_hang_in_trusted_pytest(self) -> None:
        (self._suite_path / "test_sample.py").write_text(
            "from pathlib import Path\n"
            "import time\n"
            "def test_stalled():\n"
            "    Path(__file__).with_name('started').touch()\n"
            "    time.sleep(30)\n",
            encoding="utf-8",
        )

        grade = self._run(timeout=3)

        self.assertTrue((self._suite_path / "started").is_file())
        self.assertEqual(grade.outcome, GradeOutcome.TIMED_OUT)
        self.assertTrue(grade.timed_out)
        self._cleanup.assert_called_once()
        job_id = self._cleanup.call_args.args[0]
        containers = DockerSubjectLauncher._run_docker(
            "ls", "--all", "--filter", f"label={DockerSubjectLauncher._JOB_LABEL}={job_id}",
            "--format", "{{.Names}}",
        )
        self.assertEqual(containers.strip(), "")

    def _save(self, *files: SourceFile) -> Submission:
        submission = Submission(
            id=uuid4(), attempt_id=uuid4(), level_id=self._suite.level_id,
            sequence_number=1, status=SubmissionStatus.RECEIVED,
            created_at=datetime.now(timezone.utc), started_at=None, completed_at=None,
        )
        self._store.save(submission, SourceSnapshot(files), SnapshotContext("tally", "1"))
        return submission

    def _run(self, timeout: float):
        runner = SupervisedSubmissionRunner(self._snapshot_root, timeout_seconds=timeout)
        return runner.run(
            self._submission.attempt_id,
            self._submission.id,
            (self._suite,),
        )
