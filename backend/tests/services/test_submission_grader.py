import unittest
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call
from uuid import uuid4

from app.domain.attempt import Attempt, AttemptStatus, LevelProgress
from app.domain.challenge_level import LevelProgressStatus
from app.domain.submission_grade import (
    GradeOutcome, GradeSuite, SubmissionGrade, TestVisibility,
)
from app.domain.test_bundle import TestCategory
from app.repositories.attempt_repository import AttemptRepository
from app.repositories.challenge_repository import ChallengeRepository
from app.repositories.submission_repository import SubmissionRepository
from app.services.submission_grader import SubmissionGrader, SubmissionTestRunner


class SubmissionGraderTests(unittest.TestCase):
    def test_grades_the_submitted_level_on_its_pinned_release(self) -> None:
        level_ids = ("single-term-search", "prefix-search", "phrase-search")
        now = datetime.now(timezone.utc)
        attempt = Attempt(
            id=uuid4(),
            user_id=uuid4(),
            challenge_id="search-engine",
            challenge_version="2",
            status=AttemptStatus.IN_PROGRESS,
            started_at=now,
            updated_at=now,
            completed_at=None,
            active_level_id=level_ids[2],
            submission_count=3,
            levels=(
                LevelProgress(level_ids[0], LevelProgressStatus.COMPLETED, 1, now),
                LevelProgress(level_ids[1], LevelProgressStatus.COMPLETED, 2, now),
                LevelProgress(level_ids[2], LevelProgressStatus.ACTIVE, 0, None),
            ),
        )
        saved = SimpleNamespace(id=uuid4(), attempt_id=attempt.id, level_id=level_ids[1])
        submissions = Mock(spec=SubmissionRepository)
        submissions.get_by_id.return_value = saved
        attempts = Mock(spec=AttemptRepository)
        attempts.get_by_id.return_value = attempt

        challenges = Mock(spec=ChallengeRepository)
        challenges.get_manifest.return_value = SimpleNamespace(
            levels=tuple(SimpleNamespace(id=level_id) for level_id in level_ids)
        )
        public = (Path("/public/terms"), Path("/public/prefix"))
        private = Path("/private/terms")
        challenges.get_public_tests_path.side_effect = public
        challenges.get_private_tests_path.side_effect = (private, None)
        reading = False

        @contextmanager
        def transaction():
            nonlocal reading
            reading = True
            try:
                yield
            finally:
                reading = False

        expected = SubmissionGrade(GradeOutcome.PASSED)

        def run(*args):
            self.assertFalse(reading)
            return expected

        runner = Mock(spec=SubmissionTestRunner)
        runner.run.side_effect = run
        transactions = Mock()
        transactions.transaction.side_effect = transaction
        grader = SubmissionGrader(
            submissions, attempts, challenges, runner, transactions,
        )

        self.assertEqual(grader.grade(saved.id), expected)
        challenges.get_manifest.assert_called_once_with("search-engine", "2")
        lookups = [call("search-engine", "2", level_id) for level_id in level_ids[:2]]
        self.assertEqual(challenges.get_public_tests_path.call_args_list, lookups)
        self.assertEqual(challenges.get_private_tests_path.call_args_list, lookups)
        runner.run.assert_called_once_with(
            attempt.id,
            saved.id,
            (
                GradeSuite(level_ids[0], TestCategory.REGRESSION, TestVisibility.PUBLIC, public[0]),
                GradeSuite(level_ids[0], TestCategory.REGRESSION, TestVisibility.PRIVATE, private),
                GradeSuite(level_ids[1], TestCategory.CURRENT, TestVisibility.PUBLIC, public[1]),
            ),
        )
