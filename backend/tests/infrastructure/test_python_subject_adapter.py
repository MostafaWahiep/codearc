import unittest

from runner.python_subject_adapter import SubjectAdapter


class PythonSubjectAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.adapter = SubjectAdapter()

    def test_calls_reach_the_requested_subject(self) -> None:
        first = self._create_counter()
        second = self._create_counter()

        self.assertNotEqual(first, second)
        self._call(first, "update", ["python"])
        self.assertIsNone(self._call(second, "get", "python"))
        self._call(second, "update", ["python", "python"])
        self.assertEqual(self._call(first, "get", "python"), 1)
        self.assertEqual(self._call(second, "get", "python"), 2)

    def test_rejects_non_integer_subject_ids(self) -> None:
        self._create_counter()
        self._create_counter()

        for subject_id in (False, True, None, "0", 0.0, []):
            with self.subTest(subject_id=subject_id):
                with self.assertRaisesRegex(ValueError, "integer subject_id"):
                    self._call(subject_id, "get", "python")

    def test_reports_an_unknown_subject_id(self) -> None:
        self._create_counter()

        with self.assertRaisesRegex(RuntimeError, "Unknown subject ID 999"):
            self._call(999, "get", "python")

    def test_release_removes_only_the_selected_subject(self) -> None:
        first = self._create_counter()
        second = self._create_counter()
        self._call(second, "update", ["python"])

        for _ in range(2):
            self.adapter.handle({"operation": "release", "subject_id": first})

        with self.assertRaisesRegex(RuntimeError, "Unknown subject ID"):
            self._call(first, "get", "python")
        self.assertEqual(self._call(second, "get", "python"), 1)
        self.assertNotIn(self._create_counter(), (first, second))

    def _create_counter(self) -> object:
        return self.adapter.handle(
            {"operation": "create", "module": "collections", "class_name": "Counter"}
        )

    def _call(self, subject_id: object, method: str, *args: object) -> object:
        return self.adapter.handle(
            {
                "operation": "call",
                "subject_id": subject_id,
                "method": method,
                "args": list(args),
            },
        )
