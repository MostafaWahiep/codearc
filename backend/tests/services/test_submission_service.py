import unittest
from collections.abc import Generator
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock, call
from uuid import uuid4

from app.domain.attempt import Attempt, AttemptStatus, LevelProgress
from app.domain.challenge_level import LevelProgressStatus
from app.domain.submission import (
    SnapshotContext,
    SourceFile,
    SourceSnapshot,
    Submission,
    SubmissionStatus,
)
from app.domain.submission_grade import GradeOutcome, SubmissionGrade
from app.repositories.attempt_repository import AttemptNotFound, AttemptRepository
from app.repositories.challenge_repository import ChallengeRepository
from app.repositories.submission_repository import SubmissionNotFound, SubmissionRepository
from app.repositories.submission_snapshot_store import SubmissionSnapshotStore
from app.repositories.transaction_manager import TransactionManager
from app.services.submission_grader import SubmissionGrader
from app.services.submission_service import (
    AttemptLevelNotActive,
    InvalidSubmissionState,
    SubmissionService,
)


class SubmissionServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.attempt_repository = Mock(spec=AttemptRepository)
        self.challenge_repository = Mock(spec=ChallengeRepository)
        self.submission_repository = Mock(spec=SubmissionRepository)
        self.submission_repository.add.side_effect = lambda submission: submission
        self.submission_repository.update_if_status.return_value = True
        self.snapshot_store = Mock(spec=SubmissionSnapshotStore)
        self.grader = Mock(spec=SubmissionGrader)
        self.transaction_manager = Mock(spec=TransactionManager)
        self.transaction_manager.transaction.side_effect = nullcontext
        self.now = datetime(2026, 11, 14, 12, tzinfo=timezone.utc)
        self.submission_id = uuid4()
        self.service = SubmissionService(
            attempt_repository=self.attempt_repository,
            challenge_repository=self.challenge_repository,
            submission_repository=self.submission_repository,
            snapshot_store=self.snapshot_store,
            transaction_manager=self.transaction_manager,
            clock=lambda: self.now,
            id_factory=lambda: self.submission_id,
            grader=self.grader.grade,
        )

    def test_creates_next_submission_for_active_level(self) -> None:
        attempt = self._attempt(submission_count=2)
        snapshot = self._snapshot()
        self.attempt_repository.get_by_id_for_update.return_value = attempt
        self.attempt_repository.update.side_effect = lambda updated: updated

        submission = self.service.create_submission(attempt.id, snapshot)

        self.assertEqual(submission.id, self.submission_id)
        self.assertEqual(submission.attempt_id, attempt.id)
        self.assertEqual(submission.level_id, attempt.active_level_id)
        self.assertEqual(submission.sequence_number, 3)
        self.assertEqual(submission.status, SubmissionStatus.RECEIVED)
        self.assertEqual(submission.created_at, self.now)
        self.assertIsNone(submission.started_at)
        self.assertIsNone(submission.completed_at)
        self.snapshot_store.save.assert_called_once_with(
            submission,
            snapshot,
            SnapshotContext(
                challenge_id=attempt.challenge_id,
                challenge_version=attempt.challenge_version,
            ),
        )
        updated_attempt = self.attempt_repository.update.call_args.args[0]
        self.assertEqual(updated_attempt.submission_count, 3)
        self.assertEqual(updated_attempt.updated_at, self.now)
        self.submission_repository.add.assert_called_once_with(submission)
        self.transaction_manager.transaction.assert_called_once_with()

    def test_allows_submission_for_completed_attempt(self) -> None:
        attempt = replace(
            self._attempt(),
            status=AttemptStatus.COMPLETED,
            completed_at=self.now,
        )
        self.attempt_repository.get_by_id_for_update.return_value = attempt
        self.attempt_repository.update.side_effect = lambda updated: updated

        submission = self.service.create_submission(attempt.id, self._snapshot())

        self.assertEqual(submission.level_id, attempt.active_level_id)
        self.submission_repository.add.assert_called_once_with(submission)

    def test_unknown_attempt_does_not_save_snapshot_or_submission(self) -> None:
        attempt_id = uuid4()
        self.attempt_repository.get_by_id_for_update.return_value = None

        with self.assertRaisesRegex(AttemptNotFound, str(attempt_id)):
            self.service.create_submission(attempt_id, self._snapshot())

        self.snapshot_store.save.assert_not_called()
        self.attempt_repository.update.assert_not_called()
        self.submission_repository.add.assert_not_called()

    def test_deletes_snapshot_when_database_write_fails(self) -> None:
        attempt = self._attempt()
        self.attempt_repository.get_by_id_for_update.return_value = attempt
        self.attempt_repository.update.side_effect = lambda updated: updated
        self.submission_repository.add.side_effect = RuntimeError("write failed")

        with self.assertRaisesRegex(RuntimeError, "write failed"):
            self.service.create_submission(attempt.id, self._snapshot())

        self.snapshot_store.delete.assert_called_once_with(
            attempt.id,
            self.submission_id,
        )

    def test_grades_between_committed_status_transactions(self) -> None:
        attempt = self._attempt()
        self._set_progression_attempt(attempt, "prefix-search")
        submission = replace(self._submission(), attempt_id=attempt.id)
        self.submission_repository.get_by_id.return_value = submission
        start = self.now
        end = start + timedelta(seconds=1)
        events = []
        verdict = SubmissionGrade(GradeOutcome.PASSED)
        running = replace(submission, status=SubmissionStatus.RUNNING, started_at=start)

        @contextmanager
        def transaction() -> Generator[None, None, None]:
            events.append("begin")
            yield
            events.append("commit")

        def run_grader(submission_id):
            self.assertEqual(submission_id, submission.id)
            self.assertEqual(events, ["begin", "commit"])
            self.submission_repository.update_if_status.assert_called_once_with(
                running, expected_status=SubmissionStatus.RECEIVED
            )
            events.append("grade")
            self.now = end
            return verdict

        self.transaction_manager.transaction.side_effect = transaction
        self.grader.grade.side_effect = run_grader

        result = self.service.grade_submission(submission.id)
        self.assertIs(result.grade, verdict)
        self.assertEqual(result.completed_level_id, submission.level_id)
        self.assertEqual(result.attempt.active_level_id, "prefix-search")
        self.assertEqual(result.attempt.levels[0].latest_passed_submission_id, submission.id)
        self.assertEqual(events, ["begin", "commit", "grade", "begin", "commit"])
        self.assertEqual(
            self.submission_repository.update_if_status.call_args_list,
            [
                call(running, expected_status=SubmissionStatus.RECEIVED),
                call(
                    replace(running, status=SubmissionStatus.PASSED, completed_at=end),
                    expected_status=SubmissionStatus.RUNNING,
                ),
            ],
        )

    def test_records_nonpassing_grades(self) -> None:
        attempt = self._attempt()
        self._set_progression_attempt(attempt)
        submission = replace(self._submission(), attempt_id=attempt.id)
        self.submission_repository.get_by_id.return_value = submission

        for outcome, expected_status in (
            (GradeOutcome.FAILED, SubmissionStatus.FAILED),
            (GradeOutcome.TIMED_OUT, SubmissionStatus.TIMED_OUT),
            (GradeOutcome.ERROR, SubmissionStatus.ERROR),
        ):
            with self.subTest(outcome=outcome):
                verdict = SubmissionGrade(outcome, timed_out=outcome == GradeOutcome.TIMED_OUT)
                self.grader.grade.return_value = verdict

                result = self.service.grade_submission(submission.id)
                self.assertIs(result.grade, verdict)
                self.assertIsNone(result.completed_level_id)
                self.assertEqual(result.attempt.active_level_id, attempt.active_level_id)
                self.assertEqual(result.attempt.levels[0].status, LevelProgressStatus.ACTIVE)
                completed = self.submission_repository.update_if_status.call_args.args[0]
                self.assertEqual(completed.status, expected_status)
                self.assertEqual(completed.completed_at, self.now)

    def test_grader_exception_returns_and_records_an_error(self) -> None:
        attempt = self._attempt()
        self._set_progression_attempt(attempt)
        submission = replace(self._submission(), attempt_id=attempt.id)
        self.submission_repository.get_by_id.return_value = submission
        self.grader.grade.side_effect = RuntimeError("worker stopped unexpectedly")

        with self.assertLogs("app.services.submission_service"):
            result = self.service.grade_submission(submission.id)

        self.assertEqual(result.grade.outcome, GradeOutcome.ERROR)
        self.assertEqual(result.submission.status, SubmissionStatus.ERROR)
        self.assertEqual(result.submission.completed_at, self.now)
        self.assertIsNone(result.completed_level_id)

    def test_already_claimed_submission_does_not_run_grader(self) -> None:
        submission = self._submission()
        self.submission_repository.get_by_id.return_value = submission
        self.submission_repository.update_if_status.return_value = False

        with self.assertRaisesRegex(InvalidSubmissionState, "received"):
            self.service.grade_submission(submission.id)

        self.grader.grade.assert_not_called()

    def test_missing_submission_does_not_run_grader(self) -> None:
        self.submission_repository.get_by_id.return_value = None

        with self.assertRaises(SubmissionNotFound):
            self.service.grade_submission(self.submission_id)

        self.grader.grade.assert_not_called()
        self.submission_repository.update_if_status.assert_not_called()

    def test_stale_target_is_rejected_before_saving_or_grading(self) -> None:
        attempt = self._attempt()
        self._set_progression_attempt(attempt, "prefix-search")
        with self.assertRaises(AttemptLevelNotActive):
            self.service.submit_solution(attempt.id, "prefix-search", self._snapshot())
        self.snapshot_store.save.assert_not_called()
        self.grader.grade.assert_not_called()

    def test_late_passing_grade_keeps_the_previously_linked_submission(self) -> None:
        attempt = self._attempt()
        submission = replace(self._submission(), attempt_id=attempt.id)
        self._set_progression_attempt(attempt, "prefix-search")
        self.grader.grade.return_value = SubmissionGrade(GradeOutcome.PASSED)
        self.submission_repository.get_by_id.return_value = submission

        first = self.service.grade_submission(submission.id)
        self.attempt_repository.get_by_id_for_update.return_value = first.attempt
        second = replace(submission, id=uuid4())
        self.submission_repository.get_by_id.return_value = second
        late = self.service.grade_submission(second.id)

        self.assertIsNone(late.completed_level_id)
        self.assertEqual(late.submission.status, SubmissionStatus.PASSED)
        self.assertEqual(late.attempt, first.attempt)
        self.assertEqual(late.attempt.levels[0].latest_passed_submission_id, submission.id)
        self.attempt_repository.update.assert_called_once_with(first.attempt)

    def test_final_pass_returns_the_completed_attempt(self) -> None:
        attempt = self._attempt()
        submission = replace(self._submission(), attempt_id=attempt.id)
        self._set_progression_attempt(attempt)
        self.grader.grade.return_value = SubmissionGrade(GradeOutcome.PASSED)
        self.submission_repository.get_by_id.return_value = submission

        result = self.service.grade_submission(submission.id)

        self.assertEqual(result.attempt.status, AttemptStatus.COMPLETED)
        self.assertEqual(result.attempt.completed_at, self.now)
        self.assertEqual(result.attempt.active_level_id, submission.level_id)
        self.assertEqual(result.completed_level_id, submission.level_id)

    def _set_progression_attempt(self, attempt: Attempt, *later_level_ids: str) -> None:
        self.attempt_repository.get_by_id_for_update.return_value = attempt
        self.attempt_repository.update.side_effect = lambda updated: updated
        self.challenge_repository.get_manifest.return_value = SimpleNamespace(
            id=attempt.challenge_id,
            version=attempt.challenge_version,
            levels=tuple(
                SimpleNamespace(id=level_id)
                for level_id in (attempt.active_level_id, *later_level_ids)
            ),
        )

    def _submission(self) -> Submission:
        return Submission(
            id=self.submission_id,
            attempt_id=uuid4(),
            level_id="single-term-search",
            sequence_number=1,
            status=SubmissionStatus.RECEIVED,
            created_at=self.now - timedelta(seconds=1),
            started_at=None,
            completed_at=None,
        )

    @staticmethod
    def _snapshot() -> SourceSnapshot:
        return SourceSnapshot(
            files=(
                SourceFile(
                    path="search_engine.py",
                    content="class SearchEngine:\n    pass\n",
                ),
            ),
        )

    @staticmethod
    def _attempt(submission_count: int = 0) -> Attempt:
        now = datetime(2026, 11, 14, 11, tzinfo=timezone.utc)
        return Attempt(
            id=uuid4(),
            user_id=uuid4(),
            challenge_id="search-engine",
            challenge_version="1",
            status=AttemptStatus.IN_PROGRESS,
            started_at=now,
            updated_at=now,
            completed_at=None,
            active_level_id="single-term-search",
            submission_count=submission_count,
            levels=(
                LevelProgress(
                    level_id="single-term-search",
                    status=LevelProgressStatus.ACTIVE,
                    submission_count=0,
                    completed_at=None,
                ),
            ),
        )


if __name__ == "__main__":
    unittest.main()
