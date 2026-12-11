import logging
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from uuid import UUID

from app.domain.attempt import (
    Attempt,
    AttemptStatus,
    record_active_level_result,
)
from app.domain.submission import (
    SnapshotContext,
    SourceSnapshot,
    Submission,
    SubmissionStatus,
)
from app.domain.submission_grade import GradeOutcome, SubmissionGrade, SubmissionResult
from app.repositories.attempt_repository import AttemptNotFound, AttemptRepository
from app.repositories.challenge_repository import ChallengeRepository
from app.repositories.submission_repository import SubmissionNotFound, SubmissionRepository
from app.repositories.submission_snapshot_store import SubmissionSnapshotStore
from app.repositories.transaction_manager import TransactionManager


logger = logging.getLogger(__name__)


class InvalidSubmissionState(RuntimeError):
    pass


class AttemptLevelNotActive(LookupError):
    def __init__(self, attempt_id: UUID, level_id: str, active_level_id: str) -> None:
        super().__init__(
            f"Level '{level_id}' is not the active level in attempt "
            f"'{attempt_id}'. The active level is '{active_level_id}'"
        )
        self.attempt_id = attempt_id
        self.level_id = level_id
        self.active_level_id = active_level_id


class SubmissionService:
    def __init__(
        self,
        attempt_repository: AttemptRepository,
        challenge_repository: ChallengeRepository,
        submission_repository: SubmissionRepository,
        snapshot_store: SubmissionSnapshotStore,
        transaction_manager: TransactionManager,
        clock: Callable[[], datetime],
        id_factory: Callable[[], UUID],
        grader: Callable[[UUID], SubmissionGrade],
    ) -> None:
        self._attempt_repository = attempt_repository
        self._challenge_repository = challenge_repository
        self._submission_repository = submission_repository
        self._snapshot_store = snapshot_store
        self._transaction_manager = transaction_manager
        self._clock = clock
        self._id_factory = id_factory
        self._grade = grader

    def submit_solution(
        self,
        attempt_id: UUID,
        target_level_id: str,
        snapshot: SourceSnapshot,
    ) -> SubmissionResult:
        submission = self.create_submission(
            attempt_id, snapshot, target_level_id=target_level_id
        )
        return self.grade_submission(submission.id)

    def create_submission(
        self,
        attempt_id: UUID,
        snapshot: SourceSnapshot,
        *,
        target_level_id: str | None = None,
    ) -> Submission:
        submission: Submission | None = None
        snapshot_saved = False

        try:
            with self._transaction_manager.transaction():
                attempt = self._get_attempt(attempt_id)
                if target_level_id is not None and target_level_id != attempt.active_level_id:
                    raise AttemptLevelNotActive(attempt.id, target_level_id, attempt.active_level_id)

                now = self._clock()
                submission = self._new_submission(
                    attempt=attempt,
                    time=now
                )
                self._snapshot_store.save(
                    submission,
                    snapshot,
                    SnapshotContext(
                        challenge_id=attempt.challenge_id,
                        challenge_version=attempt.challenge_version,
                    ),
                )
                snapshot_saved = True

                self._attempt_repository.update(
                    replace(
                        attempt,
                        submission_count=submission.sequence_number,
                        updated_at=now,
                    ),
                )
                return self._submission_repository.add(submission)
        except Exception:
            if snapshot_saved and submission is not None:
                self._delete_snapshot(submission)
            raise

    def grade_submission(self, submission_id: UUID) -> SubmissionResult:
        with self._transaction_manager.transaction():
            submission = self._submission_repository.get_by_id(submission_id)
            if submission is None:
                raise SubmissionNotFound(submission_id)

            running = replace(
                submission, status=SubmissionStatus.RUNNING, started_at=self._clock()
            )
            if not self._submission_repository.update_if_status(
                running, expected_status=SubmissionStatus.RECEIVED
            ):
                raise InvalidSubmissionState(
                    f"Submission '{submission_id}' must be received before grading"
                )

        try:
            grade = self._grade(submission_id)
        except Exception:
            logger.exception("Could not grade submission %s", submission_id)
            grade = SubmissionGrade(
                GradeOutcome.ERROR, message="The grader could not complete the submission."
            )

        try:
            return self._finish_grading(running, grade)
        except Exception:
            with self._transaction_manager.transaction():
                self._submission_repository.update_if_status(
                    replace(running, status=SubmissionStatus.ERROR, completed_at=self._clock()),
                    expected_status=SubmissionStatus.RUNNING,
                )
            raise

    def _finish_grading(self, running: Submission, grade: SubmissionGrade) -> SubmissionResult:
        with self._transaction_manager.transaction():
            attempt = self._get_attempt(running.attempt_id)
            now = self._clock()
            completed = replace(
                running,
                status=SubmissionStatus(grade.outcome.value),
                completed_at=now,
            )
            if not self._submission_repository.update_if_status(
                completed, expected_status=SubmissionStatus.RUNNING
            ):
                raise InvalidSubmissionState(
                    f"Submission '{running.id}' must be running to record a grade"
                )

            completed_level_id = None
            if (
                attempt.status == AttemptStatus.IN_PROGRESS
                and running.level_id == attempt.active_level_id
            ):
                passed = grade.outcome == GradeOutcome.PASSED
                challenge = self._challenge_repository.get_manifest(
                    attempt.challenge_id, attempt.challenge_version
                )
                attempt = self._attempt_repository.update(
                    record_active_level_result(
                        attempt,
                        challenge,
                        passed_submission_id=running.id if passed else None,
                        recorded_at=now,
                    )
                )
                if passed:
                    completed_level_id = running.level_id

            return SubmissionResult(completed, grade, attempt, completed_level_id)

    def _get_attempt(
        self,
        attempt_id: UUID,
    ) -> Attempt:
        attempt = self._attempt_repository.get_by_id_for_update(attempt_id)

        if attempt is None:
            raise AttemptNotFound(attempt_id)

        return attempt

    def _new_submission(
        self,
        attempt: Attempt,
        time: datetime,
    ) -> Submission:
        sequence_number = attempt.submission_count + 1
        return Submission(
            id=self._id_factory(),
            attempt_id=attempt.id,
            level_id=attempt.active_level_id,
            sequence_number=sequence_number,
            status=SubmissionStatus.RECEIVED,
            created_at=time,
            started_at=None,
            completed_at=None,
        )

    def _delete_snapshot(self, submission: Submission) -> None:
        self._snapshot_store.delete(
            submission.attempt_id,
            submission.id,
        )
