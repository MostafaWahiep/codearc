from importlib import import_module

import pytest


@pytest.fixture
def make_subject():
    """Create an object from the learner's workspace."""

    def create(module_name: str, class_name: str, *args, **kwargs):
        subject_class = getattr(import_module(module_name), class_name)
        return subject_class(*args, **kwargs)

    return create
