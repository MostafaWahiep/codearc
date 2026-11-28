import logging
from typing import Protocol
from uuid import UUID

from app.domain.attempt import Attempt
from app.domain.challenge_level import LevelProgressStatus
from app.domain.submission_grade import (
    GradeOutcome,
    GradeSuite,
    SubmissionGrade,
    TestVisibility,
)
from app.domain.test_bundle import TestCategory
from app.repositories.attempt_repository import AttemptNotFound, AttemptRepository
from app.repositories.challenge_repository import ChallengeRepository
from app.repositories.submission_repository import SubmissionNotFound, SubmissionRepository
from app.repositories.transaction_manager import TransactionManager


logger = logging.getLogger(__name__)


class SubmissionTestRunner(Protocol):
    def run(
        self,
        attempt_id: UUID,
        submission_id: UUID,
        suites: tuple[GradeSuite, ...],
    ) -> SubmissionGrade: ...


class SubmissionGrader:
    def __init__(
        self,
        submission_repository: SubmissionRepository,
        attempt_repository: AttemptRepository,
        challenge_repository: ChallengeRepository,
        runner: SubmissionTestRunner,
        transaction_manager: TransactionManager,
    ) -> None:
        self._submissions = submission_repository
        self._attempts = attempt_repository
        self._challenges = challenge_repository
        self._runner = runner
        self._transactions = transaction_manager

    def grade(self, submission_id: UUID) -> SubmissionGrade:
        with self._transactions.transaction():
            submission = self._submissions.get_by_id(submission_id)
            if submission is None:
                raise SubmissionNotFound(submission_id)
            attempt = self._attempts.get_by_id(submission.attempt_id)
            if attempt is None:
                raise AttemptNotFound(submission.attempt_id)

            try:
                suites = self._build_plan(attempt, submission.level_id)
            except (LookupError, OSError, ValueError):
                logger.exception(
                    "Could not build grading plan for submission %s", submission_id
                )
                return SubmissionGrade(
                    outcome=GradeOutcome.ERROR,
                    message="The grader could not prepare the test suites.",
                )

        return self._runner.run(attempt.id, submission.id, suites)

    def _build_plan(
        self, attempt: Attempt, submitted_level_id: str
    ) -> tuple[GradeSuite, ...]:
        release = (attempt.challenge_id, attempt.challenge_version)
        manifest = self._challenges.get_manifest(*release)
        progress = {level.level_id: level.status for level in attempt.levels}
        level_ids = [level.id for level in manifest.levels]
        if submitted_level_id not in progress:
            raise ValueError("The submitted level is not visible in this attempt")
        submitted_index = level_ids.index(submitted_level_id)

        suites = []
        for level_id in level_ids[:submitted_index + 1]:
            current = level_id == submitted_level_id
            if not current and progress.get(level_id) != LevelProgressStatus.COMPLETED:
                continue
            category = TestCategory.CURRENT if current else TestCategory.REGRESSION
            public_path = self._challenges.get_public_tests_path(*release, level_id)
            suites.append(
                GradeSuite(level_id, category, TestVisibility.PUBLIC, public_path)
            )
            private_path = self._challenges.get_private_tests_path(*release, level_id)
            if private_path is not None:
                suites.append(
                    GradeSuite(level_id, category, TestVisibility.PRIVATE, private_path)
                )
        return tuple(suites)
