from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from app.domain.attempt import Attempt
from app.domain.submission import Submission
from app.domain.test_bundle import TestCategory


class TestVisibility(str, Enum):
    PUBLIC = "public"
    PRIVATE = "private"


@dataclass(frozen=True)
class GradeSuite:
    level_id: str
    category: TestCategory
    visibility: TestVisibility
    path: Path


class GradeOutcome(str, Enum):
    PASSED = "passed"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    ERROR = "error"


class CaseOutcome(str, Enum):
    PASSED = "passed"
    FAILED = "failed"
    SKIPPED = "skipped"
    TIMED_OUT = "timed_out"
    ERROR = "error"


@dataclass(frozen=True)
class GradedCase:
    level_id: str
    category: TestCategory
    visibility: TestVisibility
    outcome: CaseOutcome
    name: str | None = None
    message: str | None = None


@dataclass(frozen=True)
class SubmissionGrade:
    outcome: GradeOutcome
    cases: tuple[GradedCase, ...] = ()
    collected_count: int = 0
    duration_ms: int = 0
    message: str | None = None
    timed_out: bool = False

    @property
    def passed_count(self) -> int:
        return sum(case.outcome == CaseOutcome.PASSED for case in self.cases)

    @property
    def failed_count(self) -> int:
        return len(self.cases) - self.passed_count - self.skipped_count

    @property
    def skipped_count(self) -> int:
        return sum(case.outcome == CaseOutcome.SKIPPED for case in self.cases)


@dataclass(frozen=True)
class SubmissionResult:
    submission: Submission
    grade: SubmissionGrade
    attempt: Attempt
    completed_level_id: str | None
