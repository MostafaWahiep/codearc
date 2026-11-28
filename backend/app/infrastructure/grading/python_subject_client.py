"""Exchange JSON lines with a running Python subject adapter."""

import json
import os
import selectors
import subprocess
import time
from collections.abc import Callable


class AdapterConnectionError(RuntimeError):
    pass


class AdapterProtocolError(AdapterConnectionError):
    pass


class AdapterTimeout(TimeoutError):
    pass


class SubjectCallError(RuntimeError):
    def __init__(self, error_type: str, message: str) -> None:
        super().__init__(f"{error_type}: {message}")
        self.error_type = error_type


class SubjectProcessError(SubjectCallError):
    """The submission process stopped and its adapter connection closed."""


class PythonSubjectClient:
    """Own a binary-pipe adapter process and send one request at a time.

    The caller launches the process and directs its stderr to a separate sink.
    """

    _MAX_REPLY_BYTES = 1024 * 1024

    def __init__(
        self,
        process: subprocess.Popen[bytes],
        *,
        timeout_seconds: float,
        deadline: float | None = None,
        classify_disconnect: Callable[[], SubjectProcessError | None] | None = None,
    ) -> None:
        if process.stdin is None or process.stdout is None:
            raise ValueError("The adapter requires stdin and stdout pipes")
        if timeout_seconds <= 0:
            raise ValueError("The adapter timeout must be positive")
        self._process = process
        self._stdin = process.stdin
        self._stdout = process.stdout
        self._timeout_seconds = timeout_seconds
        self._deadline = deadline
        self._classify_disconnect = classify_disconnect
        self._closed = False
        os.set_blocking(self._stdin.fileno(), False)
        os.set_blocking(self._stdout.fileno(), False)

    def __enter__(self) -> "PythonSubjectClient":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def release(self, subject_id: int) -> None:
        if self._closed:
            return

        self._exchange({"operation": "release", "subject_id": subject_id})

    def create(self, module_name: str, class_name: str, /, *args: object, **kwargs: object) -> int:
        subject_id =  self._exchange({
            "operation": "create",
            "module": module_name,
            "class_name": class_name,
            "args": args,
            "kwargs": kwargs
        })

        if type(subject_id) is not int:
            raise AdapterProtocolError("The adapter did not return an integer subject ID")

        return subject_id

    def call(self, subject_id: int, method: str, /, *args: object, **kwargs: object) -> object:
        return self._exchange({
            "operation": "call",
            "subject_id": subject_id,
            "method": method,
            "args": args,
            "kwargs": kwargs
        })

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self._process.poll() is None:
                self._process.kill()
            self._process.wait(timeout=1)
        finally:
            self._stdin.close()
            self._stdout.close()

    def _exchange(self, request: dict[str, object]) -> object:
        if self._closed:
            raise AdapterConnectionError("The adapter client is closed")
        payload = (json.dumps(request, allow_nan=False) + "\n").encode("utf-8")
        deadline = time.monotonic() + self._timeout_seconds
        if self._deadline is not None:
            deadline = min(deadline, self._deadline)
        try:
            self._write_request(payload, deadline)
            reply = self._read_reply(deadline)
            if isinstance(reply, dict):
                if reply.get("ok") is True and "value" in reply:
                    return reply["value"]
                if reply.get("ok") is False and isinstance(reply.get("error"), dict):
                    error = reply["error"]
                    if isinstance(error.get("type"), str) and isinstance(
                        error.get("message"), str
                    ):
                        raise SubjectCallError(error["type"], error["message"])
            raise AdapterProtocolError("The adapter returned an invalid reply")
        except AdapterTimeout:
            self.close()
            raise
        except AdapterConnectionError as error:
            mapped_error = self._disconnect_error(error)
            if mapped_error is not error:
                raise mapped_error from error
            raise
        except OSError as error:
            failure = AdapterConnectionError("Lost the connection to the adapter")
            raise self._disconnect_error(failure) from error

    def _disconnect_error(self, error: AdapterConnectionError) -> Exception:
        timed_out = self._deadline is not None and time.monotonic() >= self._deadline
        self.close()
        if timed_out:
            return AdapterTimeout("The adapter request timed out")
        if self._classify_disconnect is not None and not isinstance(
            error, AdapterProtocolError
        ):
            return self._classify_disconnect() or error
        return error

    def _write_request(self, payload: bytes, deadline: float) -> None:
        fd = self._stdin.fileno()
        remaining = memoryview(payload)
        while remaining:
            self._wait_for_pipe(fd, selectors.EVENT_WRITE, deadline)
            try:
                written = os.write(fd, remaining)
            except BlockingIOError:
                continue
            remaining = remaining[written:]

    def _read_reply(self, deadline: float) -> object:
        fd = self._stdout.fileno()
        reply = bytearray()
        while True:
            self._wait_for_pipe(fd, selectors.EVENT_READ, deadline)
            try:
                chunk = os.read(fd, 4096)
            except BlockingIOError:
                continue
            if not chunk:
                raise AdapterConnectionError("The adapter exited before replying")
            data, newline, extra = chunk.partition(b"\n")
            reply.extend(data)
            if len(reply) > self._MAX_REPLY_BYTES or extra:
                raise AdapterProtocolError("The adapter returned an invalid reply frame")
            if newline:
                try:
                    return json.loads(reply)
                except (ValueError, RecursionError) as error:
                    raise AdapterProtocolError(
                        "The adapter response was not valid JSON"
                    ) from error

    @staticmethod
    def _wait_for_pipe(fd: int, event: int, deadline: float) -> None:
        with selectors.DefaultSelector() as selector:
            selector.register(fd, event)
            remaining = deadline - time.monotonic()
            if (
                remaining <= 0
                or not selector.select(remaining)
                or time.monotonic() >= deadline
            ):
                raise AdapterTimeout("The adapter request timed out")
