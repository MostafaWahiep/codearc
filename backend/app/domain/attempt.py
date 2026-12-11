from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum
from uuid import UUID

from app.domain.challenge import ChallengeManifest
from app.domain.challenge_level import LevelProgressStatus


class InvalidAttemptState(RuntimeError):
    pass


class AttemptStatus(str, Enum):
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"


@dataclass(frozen=True)
class LevelProgress:
    level_id: str
    status: LevelProgressStatus
    submission_count: int
    completed_at: datetime | None
    latest_passed_submission_id: UUID | None = None

    @classmethod
    def active(cls, level_id: str) -> "LevelProgress":
        return cls(
            level_id=level_id,
            status=LevelProgressStatus.ACTIVE,
            submission_count=0,
            completed_at=None,
        )


@dataclass(frozen=True)
class Attempt:
    id: UUID
    user_id: UUID
    challenge_id: str
    challenge_version: str
    status: AttemptStatus
    started_at: datetime
    updated_at: datetime
    completed_at: datetime | None
    active_level_id: str
    submission_count: int
    levels: tuple[LevelProgress, ...]


def record_active_level_result(
    attempt: Attempt,
    challenge: ChallengeManifest,
    *,
    passed_submission_id: UUID | None,
    recorded_at: datetime,
) -> Attempt:
    level_id = attempt.active_level_id
    progress = next((level for level in attempt.levels if level.level_id == level_id), None)
    if progress is None:
        raise InvalidAttemptState(
            f"Attempt '{attempt.id}' has no progress for '{level_id}'"
        )

    progress = replace(progress, submission_count=progress.submission_count + 1)
    if passed_submission_id is not None:
        progress = replace(
            progress,
            status=LevelProgressStatus.COMPLETED,
            completed_at=progress.completed_at or recorded_at,
            latest_passed_submission_id=passed_submission_id,
        )

    updated_attempt = replace(
        attempt,
        updated_at=recorded_at,
        levels=tuple(
            progress if level.level_id == level_id else level
            for level in attempt.levels
        ),
    )
    if passed_submission_id is None:
        return updated_attempt

    level_ids = [level.id for level in challenge.levels]
    try:
        next_index = level_ids.index(level_id) + 1
    except ValueError as error:
        raise InvalidAttemptState(
            f"Level '{level_id}' is missing from challenge "
            f"'{challenge.id}' version '{challenge.version}'"
        ) from error
    if next_index == len(level_ids):
        return replace(
            updated_attempt,
            status=AttemptStatus.COMPLETED,
            completed_at=recorded_at,
        )

    next_level_id = level_ids[next_index]
    return replace(
        updated_attempt,
        active_level_id=next_level_id,
        levels=(*updated_attempt.levels, LevelProgress.active(next_level_id)),
    )
