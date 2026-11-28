import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from app.infrastructure.grading.python_subject_client import (
    AdapterConnectionError,
    AdapterProtocolError,
    AdapterTimeout,
    PythonSubjectClient,
    SubjectCallError,
)


class PythonSubjectClientTests(unittest.TestCase):
    def test_calls_the_search_engine_reference_solution(self) -> None:
        root = Path(__file__).resolve().parents[3]
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            shutil.copyfile(
                root / "challenges/search-engine/v1/level-1/solution.py",
                workspace / "search_engine.py",
            )
            process = self._start(
                str(root / "backend/runner/python_subject_adapter.py"),
                "--workspace", str(workspace),
            )
            with PythonSubjectClient(process, timeout_seconds=2) as client:
                first = client.create("search_engine", "SearchEngine")
                second = client.create("search_engine", "SearchEngine")
                self.assertNotEqual(first, second)
                with self.assertRaises(SubjectCallError) as error:
                    client.call(first, "search_term")
                self.assertEqual(error.exception.error_type, "TypeError")

                client.call(first, "add_document", "doc-1", "Python")
                self.assertEqual(client.call(second, "search_term", "PYTHON"), [])
                self.assertEqual(client.call(first, "search_term", "PYTHON"), ["doc-1"])

            self.assertIsNotNone(process.poll())

    def test_reports_an_adapter_that_exits_before_replying(self) -> None:
        process = self._start("-c", "import sys; sys.stdin.readline()")
        with PythonSubjectClient(process, timeout_seconds=2) as client:
            with self.assertRaises(AdapterConnectionError):
                client.create("search_engine", "SearchEngine")

        self.assertIsNotNone(process.poll())

    def test_times_out_and_closes_the_process(self) -> None:
        process = self._start(
            "-c", "import sys, time; sys.stdin.readline(); time.sleep(30)"
        )
        with PythonSubjectClient(process, timeout_seconds=0.2) as client:
            with self.assertRaises(AdapterTimeout):
                client.create("search_engine", "SearchEngine")
            self.assertIsNotNone(process.poll())

    def test_rejects_malformed_json_replies(self) -> None:
        process = self._start(
            "-c", "import sys; sys.stdin.readline(); print('invalid', flush=True)"
        )
        with PythonSubjectClient(process, timeout_seconds=2) as client:
            with self.assertRaises(AdapterProtocolError):
                client.create("search_engine", "SearchEngine")

        self.assertIsNotNone(process.poll())

    def test_rejects_a_boolean_create_reply(self) -> None:
        process = self._start(
            "-c", """import sys; sys.stdin.readline(); print('{"ok": true, "value": false}', flush=True)"""
        )
        with PythonSubjectClient(process, timeout_seconds=2) as client:
            with self.assertRaisesRegex(AdapterProtocolError, "integer subject ID"):
                client.create("search_engine", "SearchEngine")

    @staticmethod
    def _start(*args: str) -> subprocess.Popen[bytes]:
        return subprocess.Popen(
            [sys.executable, "-B", *args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
