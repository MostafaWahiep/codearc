"""Entry point for the trusted grader process."""

import json
import sys
from dataclasses import asdict
from pathlib import Path
from uuid import UUID

from app.domain.submission_grade import GradeSuite, TestVisibility
from app.domain.test_bundle import TestCategory
from app.infrastructure.grading.docker_subject_launcher import DockerSubjectLauncher
from app.infrastructure.grading.pytest_submission_runner import PytestSubmissionRunner
from app.infrastructure.local_submission_snapshot_store import LocalSubmissionSnapshotStore


def main(request_path: Path, result_path: Path) -> None:
    request = json.loads(request_path.read_text(encoding="utf-8"))
    suites = tuple(
        GradeSuite(
            suite["level_id"],
            TestCategory(suite["category"]),
            TestVisibility(suite["visibility"]),
            Path(suite["path"]),
        )
        for suite in request["suites"]
    )
    launcher = DockerSubjectLauncher(
        LocalSubmissionSnapshotStore(Path(request["snapshot_root"])),
        job_id=UUID(request["job_id"]),
        staging_parent=request_path.parent,
    )
    result = PytestSubmissionRunner(launcher).run(
        UUID(request["attempt_id"]),
        UUID(request["submission_id"]),
        suites,
    )
    result_path.write_text(json.dumps(asdict(result)), encoding="utf-8")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
