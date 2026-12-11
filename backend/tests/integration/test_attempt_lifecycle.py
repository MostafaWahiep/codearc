import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID, uuid4
from unittest.mock import Mock

from dependency_injector import providers

from app import create_app
from app.domain.submission_grade import (
    CaseOutcome,
    GradeOutcome,
    GradedCase,
    SubmissionGrade,
    TestVisibility,
)
from app.domain.test_bundle import TestCategory
from app.extensions import db
from app.infrastructure.database.attempt_models import AttemptModel


class AttemptLifecycleIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = TemporaryDirectory()
        temporary_root = Path(self.temporary_directory.name)
        database_path = temporary_root.joinpath("codearc.db")
        self.submission_storage_root = temporary_root.joinpath("submissions")
        self.app = create_app(
            {
                "TESTING": True,
                "SQLALCHEMY_DATABASE_URI": f"sqlite:///{database_path}",
                "CODEARC_SUBMISSION_STORAGE_ROOT": self.submission_storage_root,
            }
        )
        self.app_context = self.app.app_context()
        self.app_context.push()
        db.create_all()
        self.client = self.app.test_client()

    def tearDown(self) -> None:
        db.session.remove()
        db.drop_all()
        db.engine.dispose()
        self.app_context.pop()
        self.temporary_directory.cleanup()

    def test_discovers_challenge_submits_and_receives_the_next_level(self) -> None:
        challenges_response = self.client.get("/api/v1/challenges")

        self.assertEqual(challenges_response.status_code, 200)
        challenges = challenges_response.get_json()
        self.assertGreater(len(challenges), 0)
        challenge = next(challenge for challenge in challenges if challenge["id"] == "search-engine")

        user_id = str(uuid4())
        start_response = self.client.post(
            "/api/v1/attempts",
            json={
                "userId": user_id,
                "challengeId": challenge["id"],
            },
        )

        self.assertEqual(start_response.status_code, 201)
        started_attempt = start_response.get_json()
        self.assertEqual(started_attempt["challengeId"], challenge["id"])
        self.assertEqual(started_attempt["version"], challenge["version"])
        self.assertEqual(started_attempt["status"], "in_progress")
        self.assertIsNotNone(started_attempt["activeLevelId"])

        db.session.remove()

        attempts_response = self.client.get(
            "/api/v1/attempts",
            query_string={
                "userId": user_id,
                "challengeId": challenge["id"],
            },
        )

        self.assertEqual(attempts_response.status_code, 200)
        attempts = attempts_response.get_json()
        self.assertEqual(len(attempts), 1)
        self.assertEqual(attempts[0]["id"], started_attempt["id"])
        self.assertNotIn("levels", attempts[0])

        retrieve_response = self.client.get(
            f"/api/v1/attempts/{started_attempt['id']}"
        )

        self.assertEqual(retrieve_response.status_code, 200)
        self.assertEqual(retrieve_response.get_json(), started_attempt)

        level_response = self.client.get(
            f"/api/v1/attempts/{started_attempt['id']}"
            f"/levels/{started_attempt['activeLevelId']}"
        )

        self.assertEqual(level_response.status_code, 200)
        visible_level = level_response.get_json()
        self.assertEqual(visible_level["id"], started_attempt["activeLevelId"])
        self.assertEqual(visible_level["status"], "active")
        self.assertGreater(len(visible_level["sections"]), 0)
        self.assertIsNone(visible_level["designFeedback"])
        self.assertNotIn("levels", visible_level)

        tests_response = self.client.get(
            f"/api/v1/attempts/{started_attempt['id']}/tests"
        )

        self.assertEqual(tests_response.status_code, 200)
        test_bundle = tests_response.get_json()
        self.assertEqual(test_bundle["runner"], "pytest")
        self.assertGreater(len(test_bundle["files"]), 0)
        self.assertTrue(
            all(file["category"] == "current" for file in test_bundle["files"])
        )

        grade = SubmissionGrade(
            outcome=GradeOutcome.PASSED,
            collected_count=2,
            cases=(
                GradedCase(
                    level_id=visible_level["id"],
                    category=TestCategory.CURRENT,
                    visibility=TestVisibility.PUBLIC,
                    outcome=CaseOutcome.PASSED,
                    name="test_public",
                ),
                GradedCase(
                    level_id=visible_level["id"],
                    category=TestCategory.CURRENT,
                    visibility=TestVisibility.PRIVATE,
                    outcome=CaseOutcome.PASSED,
                    name="private_detail",
                    message="private_fixture",
                ),
            ),
        )
        runner = Mock()
        runner.run.return_value = grade
        with self.app.container.submission_runner.override(providers.Object(runner)):
            submission_response = self.client.post(
                f"/api/v1/attempts/{started_attempt['id']}/submissions",
                json={
                    "levelId": visible_level["id"],
                    "files": [
                        {
                            "path": "search_engine.py",
                            "content": "class SearchEngine:\n    pass\n",
                        },
                    ],
                },
            )

        self.assertEqual(submission_response.status_code, 201)
        result = submission_response.get_json()
        submission = result["submission"]
        self.assertEqual(submission["attemptId"], started_attempt["id"])
        self.assertEqual(submission["levelId"], started_attempt["activeLevelId"])
        self.assertEqual(submission["sequenceNumber"], 1)
        self.assertEqual(submission["status"], "passed")
        self.assertEqual(result["grade"]["passedCount"], 2)
        self.assertIsNone(result["grade"]["cases"][1]["name"])
        self.assertIsNone(result["grade"]["cases"][1]["message"])
        self.assertEqual(result["completedLevelId"], visible_level["id"])
        self.assertEqual(result["attempt"]["activeLevelId"], "prefix-search")
        self.assertEqual(result["level"]["id"], "prefix-search")
        runner.run.assert_called_once()
        self.assertTrue(
            self.submission_storage_root.joinpath(
                started_attempt["id"],
                submission["id"],
                "source",
                "search_engine.py",
            ).is_file(),
        )

        stored_attempt = db.session.get(
            AttemptModel,
            UUID(started_attempt["id"]),
        )
        self.assertIsNotNone(stored_attempt)
        self.assertEqual(stored_attempt.submission_count, 1)


if __name__ == "__main__":
    unittest.main()
