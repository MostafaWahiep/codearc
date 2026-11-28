"""Launch the learner-side Python adapter in a fresh Docker container."""

import json
import logging
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from threading import Lock, Timer
from uuid import UUID, uuid4

from app.infrastructure.grading.python_subject_client import (
    PythonSubjectClient,
    SubjectProcessError,
)
from app.repositories.submission_snapshot_store import SubmissionSnapshotStore


class DockerSandboxError(RuntimeError):
    pass


logger = logging.getLogger(__name__)


class DockerSubjectLauncher:
    _ADAPTER = Path(__file__).resolve().parents[3] / "runner/python_subject_adapter.py"
    _CONTROL_TIMEOUT_SECONDS = 10
    _PROXY_VARIABLES = ("HTTP_PROXY", "HTTPS_PROXY", "FTP_PROXY", "ALL_PROXY", "NO_PROXY")
    _JOB_LABEL = "com.codearc.grading-job"
    _CONTAINER_NAME = re.compile(r"codearc-subject-[0-9a-f]{32}")

    def __init__(
        self,
        snapshot_store: SubmissionSnapshotStore,
        *,
        image: str = "python:3.14-slim",
        time_limit_seconds: float = 10,
        request_timeout_seconds: float = 5,
        job_id: UUID | None = None,
        staging_parent: Path | None = None,
    ) -> None:
        if time_limit_seconds <= 0 or request_timeout_seconds <= 0:
            raise ValueError("Sandbox time limits must be positive")
        self._snapshot_store = snapshot_store
        self._image = image
        self._time_limit_seconds = time_limit_seconds
        self._request_timeout_seconds = request_timeout_seconds
        self._job_id = job_id
        self._staging_parent = staging_parent

    @contextmanager
    def for_submission(
        self,
        attempt_id: UUID,
        submission_id: UUID,
    ) -> Generator[PythonSubjectClient, None, None]:
        with tempfile.TemporaryDirectory(
            prefix="codearc-submission-", dir=self._staging_parent
        ) as directory:
            staging = Path(directory).resolve()
            workspace = staging / "source"
            self._snapshot_store.materialize(attempt_id, submission_id, workspace)
            for path in (workspace, *workspace.rglob("*")):
                path.chmod(0o755 if path.is_dir() else 0o644)
            adapter = staging / "adapter.py"
            shutil.copyfile(self._ADAPTER, adapter)
            adapter.chmod(0o644)

            with self._launch(workspace, adapter) as client:
                yield client

    @contextmanager
    def _launch(
        self,
        workspace: Path,
        adapter: Path,
    ) -> Generator[PythonSubjectClient, None, None]:
        name = f"codearc-subject-{uuid4().hex}"
        create_arguments = self._create_arguments(name, workspace, adapter)

        removed = False
        removal_lock = Lock()

        def remove_container() -> None:
            nonlocal removed
            with removal_lock:
                if not removed:
                    self._run_docker("rm", "--force", name, allow_missing=True)
                    removed = True

        try:
            self._run_docker(*create_arguments)
        except BaseException as error:
            try:
                remove_container()
            except DockerSandboxError as cleanup_error:
                error.add_note(str(cleanup_error))
            raise

        def expire() -> None:
            try:
                remove_container()
            except DockerSandboxError:
                # Teardown will retry and surface a persistent cleanup failure.
                pass

        deadline = time.monotonic() + self._time_limit_seconds
        watchdog = Timer(self._time_limit_seconds, expire)
        watchdog.daemon = True
        try:
            try:
                process = subprocess.Popen(
                    ["docker", "container", "start", "--attach", "--interactive", name],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                )
            except OSError as error:
                raise DockerSandboxError("Could not start the Docker sandbox") from error

            with PythonSubjectClient(
                process,
                timeout_seconds=self._request_timeout_seconds,
                deadline=deadline,
                classify_disconnect=lambda: self._classify_disconnect(name),
            ) as client:
                watchdog.start()
                yield client
        finally:
            watchdog.cancel()
            remove_container()

    def _create_arguments(self, name: str, workspace: Path, adapter: Path) -> tuple[str, ...]:
        # Docker client configuration can inject proxy values into new containers.
        proxy_flags = [
            argument
            for variable in self._PROXY_VARIABLES
            for key in (variable, variable.lower())
            for argument in ("--env", f"{key}=")
        ]
        job_flags = (
            ["--label", f"{self._JOB_LABEL}={self._job_id}"]
            if self._job_id is not None else []
        )
        return (
            "create", "--name", name, "--pull", "never", "--interactive",
            *job_flags,
            "--network", "none", "--cpus", "1", "--memory", "256m",
            "--memory-swap", "256m", "--pids-limit", "32", "--log-driver", "none",
            "--read-only", "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=32m",
            "--user", "65534:65534", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges", "--workdir", "/tmp",
            *proxy_flags,
            "--mount", f"type=bind,source={workspace},target=/submission,readonly",
            "--mount", f"type=bind,source={adapter},target=/adapter.py,readonly",
            "--entrypoint", "python", self._image,
            "-I", "-B", "/adapter.py", "--workspace", "/submission",
        )

    @classmethod
    def cleanup_job(cls, job_id: UUID) -> None:
        names = cls._run_docker(
            "ls", "--all", "--filter", f"label={cls._JOB_LABEL}={job_id}",
            "--format", "{{.Names}}",
        )
        for name in names.splitlines():
            if cls._CONTAINER_NAME.fullmatch(name):
                cls._run_docker("rm", "--force", name, allow_missing=True)

    def _classify_disconnect(self, name: str) -> SubjectProcessError | None:
        try:
            output = self._run_docker("inspect", "--format", "{{json .State}}", name)
            state = json.loads(output)
        except (DockerSandboxError, ValueError):
            logger.exception("Could not inspect sandbox %s after disconnect", name)
            return None
        if not isinstance(state, dict):
            return None
        if state.get("OOMKilled") is True:
            return SubjectProcessError(
                "MemoryLimitExceeded", "The submission exceeded its memory limit"
            )
        if state.get("Status") == "exited" and not state.get("Error"):
            return SubjectProcessError(
                "ProcessExited", "The submission exited before replying"
            )
        logger.warning("Sandbox %s disconnected in state %s: %s", name, state.get("Status"), state.get("Error"))
        return None

    @classmethod
    def _run_docker(cls, *arguments: str, allow_missing: bool = False) -> str:
        try:
            result = subprocess.run(
                ["docker", "container", *arguments],
                capture_output=True,
                text=True,
                timeout=cls._CONTROL_TIMEOUT_SECONDS,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise DockerSandboxError(f"Docker {arguments[0]} could not complete") from error
        if result.returncode != 0 and not (
            allow_missing and "No such container" in result.stderr
        ):
            raise DockerSandboxError(
                f"Docker {arguments[0]} failed: {result.stderr.strip()}"
            )
        return result.stdout
