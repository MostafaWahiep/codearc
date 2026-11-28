from pathlib import Path
from typing import Protocol

from app.domain.challenge import ChallengeManifest
from app.domain.challenge_level import LoadedChallengeLevel
from app.domain.starter_file import StarterFiles
from app.domain.test_bundle import PublicTestFile


class ChallengeNotFound(LookupError):
    def __init__(self, challenge_id: str) -> None:
        super().__init__(f"Challenge '{challenge_id}' was not found")
        self.challenge_id = challenge_id


class ChallengeReleaseNotFound(LookupError):
    pass


class ChallengeRepository(Protocol):
    def list_manifests(self) -> tuple[ChallengeManifest, ...]:
        ...

    def get_manifest(
        self,
        challenge_id: str,
        version: str,
    ) -> ChallengeManifest:
        ...

    def get_latest_manifest(
        self,
        challenge_id: str,
    ) -> ChallengeManifest:
        ...

    def load_level(
        self,
        challenge_id: str,
        version: str,
        level_id: str,
    ) -> LoadedChallengeLevel:
        ...

    def load_design_feedback(
        self,
        challenge_id: str,
        version: str,
        level_id: str,
    ) -> str:
        ...

    def load_public_tests(
        self,
        challenge_id: str,
        version: str,
        level_id: str,
    ) -> tuple[PublicTestFile, ...]:
        ...

    def get_private_tests_path(
        self,
        challenge_id: str,
        version: str,
        level_id: str,
    ) -> Path | None:
        ...

    def get_public_tests_path(
        self,
        challenge_id: str,
        version: str,
        level_id: str,
    ) -> Path:
        ...

    def load_starter_files(
        self,
        challenge_id: str,
        version: str,
    ) -> StarterFiles:
        ...
