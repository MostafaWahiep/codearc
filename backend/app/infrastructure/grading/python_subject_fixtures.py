"""Pytest fixtures for testing an object through the Python adapter."""

from collections.abc import Callable, Iterator
from contextlib import ExitStack
from functools import partial

import pytest

from app.infrastructure.grading.python_subject_client import PythonSubjectClient


class _SubjectProxy:
    def __init__(self, client: PythonSubjectClient, subject_id: int) -> None:
        self._client = client
        self._subject_id = subject_id

    def __getattr__(self, method: str) -> Callable[..., object]:
        if method.startswith("_"):
            raise AttributeError(method)
        return partial(self._client.call, self._subject_id, method)


class PythonSubjectFixtures:
    def __init__(self, client: PythonSubjectClient) -> None:
        self._client = client

    @pytest.fixture
    def make_subject(self) -> Iterator[Callable[..., _SubjectProxy]]:
        with ExitStack() as subjects:
            def create(
                module_name: str, class_name: str, *args: object, **kwargs: object
            ) -> _SubjectProxy:
                subject_id = self._client.create(module_name, class_name, *args, **kwargs)
                subjects.callback(self._client.release, subject_id)
                return _SubjectProxy(self._client, subject_id)

            yield create
