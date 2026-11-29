from importlib import import_module

import pytest


class SubjectLoadError(Exception):
    def __init__(self, error: Exception | SystemExit) -> None:
        super().__init__(str(error))
        self.error = error


@pytest.fixture
def make_subject():
    """Create an object from the learner's workspace."""

    def create(module_name: str, class_name: str, *args, **kwargs):
        try:
            subject_class = getattr(import_module(module_name), class_name)
        except (Exception, SystemExit) as error:
            raise SubjectLoadError(error) from error
        return subject_class(*args, **kwargs)

    return create
