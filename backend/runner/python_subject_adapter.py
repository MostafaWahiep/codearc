"""Run a challenge's Python object behind a JSON-lines interface."""

import argparse
import json
import sys
from contextlib import redirect_stdout
from importlib import import_module
from pathlib import Path


class SubjectAdapter:
    def __init__(self) -> None:
        self._subject_by_id: dict[int, object] = {}
        self._next_subject_id = 0

    def handle(self, request: object) -> object:
        if not isinstance(request, dict):
            raise ValueError("Request must be a JSON object")

        operation = request.get("operation")
        args = request.get("args", [])
        kwargs = request.get("kwargs", {})
        if not isinstance(args, list) or not isinstance(kwargs, dict):
            raise ValueError("args must be an array and kwargs must be an object")

        if operation == "create":
            return self._create(request, args, kwargs)

        if operation == "call":
            return self._call(request, args, kwargs)

        if operation == "release":
            subject_id = self._get_subject_id(request)
            self._subject_by_id.pop(subject_id, None)
            return None

        raise ValueError("Operation must be create, call, or release")

    def _create(
        self, request: dict[str, object], args: list[object], kwargs: dict[str, object]
    ) -> int:
        module_name = request.get("module")
        class_name = request.get("class_name")
        if (
            not isinstance(module_name, str)
            or not module_name
            or not isinstance(class_name, str)
            or not class_name
        ):
            raise ValueError("module and class_name must be non-empty strings")

        module = import_module(module_name)
        subject_class = getattr(module, class_name)
        subject = subject_class(*args, **kwargs)

        subject_id = self._next_subject_id
        self._subject_by_id[subject_id] = subject
        self._next_subject_id += 1
        return subject_id

    def _call(
        self, request: dict[str, object], args: list[object], kwargs: dict[str, object]
    ) -> object:
        subject_id = self._get_subject_id(request)
        method = request.get("method")
        if (
            not isinstance(method, str)
            or not method.isidentifier()
            or method.startswith("_")
        ):
            raise ValueError("Method must be a public Python identifier")
        try:
            subject = self._subject_by_id[subject_id]
        except KeyError as error:
            raise RuntimeError(f"Unknown subject ID {subject_id}") from error
        return getattr(subject, method)(*args, **kwargs)

    @staticmethod
    def _get_subject_id(request: dict[str, object]) -> int:
        subject_id = request.get("subject_id")
        if type(subject_id) is not int:
            raise ValueError("An integer subject_id must be provided")
        return subject_id


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", required=True, type=Path)
    options = parser.parse_args()

    sys.path.insert(0, str(options.workspace.resolve()))
    adapter = SubjectAdapter()
    output = sys.stdout
    for line in sys.stdin:
        # Keep ordinary prints out of the JSON replies.
        with redirect_stdout(sys.stderr):
            try:
                value = adapter.handle(json.loads(line))
                reply = json.dumps({"ok": True, "value": value}, allow_nan=False)
            except Exception as error:
                reply = json.dumps(
                    {
                        "ok": False,
                        "error": {
                            "type": type(error).__name__,
                            "message": str(error),
                        },
                    }
                )
        print(reply, file=output, flush=True)


if __name__ == "__main__":
    main()
