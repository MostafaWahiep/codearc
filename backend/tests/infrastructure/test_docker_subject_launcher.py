import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from app.infrastructure.grading.docker_subject_launcher import (
    DockerSandboxError,
    DockerSubjectLauncher,
)


class DockerCreationCleanupTests(unittest.TestCase):
    def test_creation_error_attempts_cleanup_by_the_reserved_name(self) -> None:
        launcher = DockerSubjectLauncher(Mock())
        create_error = DockerSandboxError("Docker create could not complete")
        with patch.object(launcher, "_run_docker", side_effect=(create_error, "")) as docker:
            with self.assertRaises(DockerSandboxError) as raised:
                with launcher._launch(
                    Path("/staging/source"), Path("/staging/adapter.py"),
                ):
                    self.fail("Creation failure must not yield a client")

        self.assertIs(raised.exception, create_error)
        create, cleanup = docker.call_args_list
        name = create.args[create.args.index("--name") + 1]
        self.assertEqual(cleanup.args, ("rm", "--force", name))
        self.assertEqual(cleanup.kwargs, {"allow_missing": True})
