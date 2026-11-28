import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pytest

from app.infrastructure.grading.python_subject_client import PythonSubjectClient, SubjectCallError
from app.infrastructure.grading.python_subject_fixtures import PythonSubjectFixtures


class PythonSubjectFixturesTests(unittest.TestCase):
    def test_releases_the_subject_while_the_shared_adapter_stays_open(self) -> None:
        root = Path(__file__).resolve().parents[3]
        level = root / "challenges/search-engine/v1/level-1"
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            shutil.copyfile(level / "solution.py", workspace / "search_engine.py")
            process = subprocess.Popen(
                [
                    sys.executable, "-B",
                    str(root / "backend/runner/python_subject_adapter.py"),
                    "--workspace", str(workspace),
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            with (
                PythonSubjectClient(process, timeout_seconds=2) as client,
                patch.object(client, "release", wraps=client.release) as release,
            ):
                result = pytest.main(
                    [
                        "-q",
                        "-p", "no:cacheprovider",
                        f"--rootdir={workspace}",
                        f"{level / 'tests/test_search.py'}::test_search_is_case_insensitive",
                    ],
                    plugins=[PythonSubjectFixtures(client)],
                )
                self.assertEqual(result, pytest.ExitCode.OK)
                release.assert_called_once()
                subject_id = release.call_args.args[0]
                self.assertIsNone(process.poll())
                with self.assertRaisesRegex(SubjectCallError, "Unknown subject ID"):
                    client.call(subject_id, "search_term", "python")

            self.assertIsNotNone(process.poll())
