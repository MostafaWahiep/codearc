import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest

from app.domain.submission import (
    SnapshotContext,
    SourceFile,
    SourceSnapshot,
    Submission,
    SubmissionStatus,
)
from app.infrastructure.grading.docker_subject_launcher import DockerSubjectLauncher
from app.infrastructure.grading.python_subject_client import AdapterTimeout, SubjectProcessError
from app.infrastructure.grading.python_subject_fixtures import PythonSubjectFixtures
from app.infrastructure.local_submission_snapshot_store import LocalSubmissionSnapshotStore


@unittest.skipUnless(os.environ.get("CODEARC_TEST_DOCKER") == "1", "Requires Docker")
class DockerSubjectLauncherTests(unittest.TestCase):
    _LEVEL = Path(__file__).resolve().parents[3] / "challenges/search-engine/v1/level-1"

    def setUp(self) -> None:
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self._directory = Path(directory)
        self._store = LocalSubmissionSnapshotStore(self._directory / "snapshots")

    def test_public_test_passes_or_fails_and_cleans_up(self) -> None:
        reference = (self._LEVEL / "solution.py").read_text(encoding="utf-8")
        incorrect = (
            "class SearchEngine:\n"
            "    def add_document(self, document_id, text): pass\n"
            "    def search_term(self, term): return []\n"
        )
        wrong_type = incorrect.replace("return []", "return None")
        for scenario, source, expected in (
            ("reference", reference, pytest.ExitCode.OK),
            ("wrong answer", incorrect, pytest.ExitCode.TESTS_FAILED),
            ("wrong return type", wrong_type, pytest.ExitCode.TESTS_FAILED),
        ):
            with self.subTest(scenario=scenario):
                submission = self._save(source)
                sandbox_id = uuid4()
                launcher = DockerSubjectLauncher(self._store)

                with (
                    patch(
                        "app.infrastructure.grading.docker_subject_launcher.uuid4",
                        return_value=sandbox_id,
                    ),
                    launcher.for_submission(
                        submission.attempt_id, submission.id
                    ) as client,
                    redirect_stdout(io.StringIO()) as output,
                ):
                    result = pytest.main(
                        [
                            "-q", "-p", "no:cacheprovider", f"--rootdir={self._directory}",
                            f"{self._LEVEL / 'tests/test_search.py'}::test_finds_documents_containing_term",
                        ],
                        plugins=[PythonSubjectFixtures(client)],
                    )

                self._assert_removed(f"codearc-subject-{sandbox_id.hex}")
                self.assertEqual(result, expected, output.getvalue())
                self.assertIn(
                    "1 passed" if expected == pytest.ExitCode.OK else "1 failed",
                    output.getvalue(),
                )
                if scenario == "wrong return type":
                    self.assertIn("AssertionError", output.getvalue())

    def test_deadline_stops_and_removes_the_container(self) -> None:
        submission = self._save(
            "import time\n"
            "class SearchEngine:\n"
            "    def search_term(self, term): time.sleep(30)\n"
        )
        launcher = DockerSubjectLauncher(
            self._store, time_limit_seconds=2, request_timeout_seconds=5
        )
        sandbox_id = uuid4()
        name = f"codearc-subject-{sandbox_id.hex}"
        with (
            patch(
                "app.infrastructure.grading.docker_subject_launcher.uuid4",
                return_value=sandbox_id,
            ),
            launcher.for_submission(submission.attempt_id, submission.id) as client,
        ):
            subject_id = client.create("search_engine", "SearchEngine")
            self._assert_restricted(name)
            with self.assertRaises(AdapterTimeout):
                client.call(subject_id, "search_term", "python")

        self._assert_removed(name)

    def test_learner_exit_is_reported_as_a_submission_failure(self) -> None:
        submission = self._save(
            "class SearchEngine:\n"
            "    def search_term(self, term): raise SystemExit(1)\n"
        )
        launcher = DockerSubjectLauncher(self._store)
        with launcher.for_submission(submission.attempt_id, submission.id) as client:
            subject_id = client.create("search_engine", "SearchEngine")
            with self.assertRaises(SubjectProcessError) as error:
                client.call(subject_id, "search_term", "python")
            self.assertEqual(error.exception.error_type, "ProcessExited")

    def _save(self, source: str) -> Submission:
        submission = Submission(
            id=uuid4(),
            attempt_id=uuid4(),
            level_id="single-term-search",
            sequence_number=1,
            status=SubmissionStatus.RECEIVED,
            created_at=datetime.now(timezone.utc),
            started_at=None,
            completed_at=None,
        )
        self._store.save(
            submission,
            SourceSnapshot(files=(SourceFile("search_engine.py", source),)),
            SnapshotContext(challenge_id="search-engine", challenge_version="1"),
        )
        return submission

    def _assert_removed(self, name: str) -> None:
        result = subprocess.run(
            ["docker", "container", "inspect", name],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("No such container", result.stderr)

    def _assert_restricted(self, name: str) -> None:
        result = subprocess.run(
            ["docker", "container", "inspect", name],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
        container = json.loads(result.stdout)[0]
        limits = container["HostConfig"]
        self.assertEqual(limits["NetworkMode"], "none")
        self.assertTrue(limits["ReadonlyRootfs"])
        self.assertEqual(limits["Memory"], 256 * 1024 * 1024)
        self.assertEqual(limits["PidsLimit"], 32)
        self.assertEqual(limits["NanoCpus"], 1_000_000_000)
        self.assertEqual(container["Config"]["User"], "65534:65534")
        self.assertEqual(
            {(mount["Destination"], mount["RW"]) for mount in container["Mounts"]},
            {("/submission", False), ("/adapter.py", False)},
        )
        for entry in container["Config"]["Env"]:
            key, _, value = entry.partition("=")
            if key.upper() in DockerSubjectLauncher._PROXY_VARIABLES:
                self.assertFalse(value, key)
