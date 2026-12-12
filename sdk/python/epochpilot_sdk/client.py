"""Training-side TPCP 1.0 client: handshake, safe-point polling, reporting."""

from __future__ import annotations

import math
import sys
import threading
import time
import uuid
from typing import Any, Callable, TextIO

from .messages import (
    ERROR_INTERNAL,
    ERROR_INVALID_CONFIG,
    ERROR_INVALID_STATE,
    ERROR_PROTOCOL,
    PROTOCOL_VERSION,
    SUPPORTED_PROTOCOL_VERSIONS,
    InvalidConfiguration,
    ProtocolError,
    RunConfig,
    dump_message,
    load_message,
    parse_configure,
    utc_timestamp,
)

DEFAULT_CAPABILITIES = ["pause", "resume", "stop", "checkpoint"]

StepCallback = Callable[[int], Any]
CheckpointCallback = Callable[[int], Any]


class TrainingStopped(Exception):
    def __init__(self, reason: str, checkpoint_path: str | None = None, global_step: int = 0):
        self.reason = reason
        self.checkpoint_path = checkpoint_path
        self.global_step = global_step
        super().__init__(f"training stopped: {reason}")


class TrainingDebugger:
    def __init__(
        self,
        *,
        script_name: str,
        script_version: str = "1.0",
        capabilities: list[str] | None = None,
        on_pause: StepCallback | None = None,
        on_resume: StepCallback | None = None,
        on_checkpoint: CheckpointCallback | None = None,
        stdin: TextIO | None = None,
        stdout: TextIO | None = None,
        stderr: TextIO | None = None,
        heartbeat_interval: float = 5.0,
    ) -> None:
        if not script_name:
            raise ValueError("script_name must not be empty")
        if heartbeat_interval <= 0:
            raise ValueError("heartbeat_interval must be positive")

        self.script_name = script_name
        self.script_version = script_version
        self.capabilities = list(capabilities or DEFAULT_CAPABILITIES)
        self._on_pause = on_pause
        self._on_resume = on_resume
        self._on_checkpoint = on_checkpoint
        self._heartbeat_interval = heartbeat_interval

        self._stdin = stdin if stdin is not None else sys.stdin
        self._stderr = stderr if stderr is not None else sys.stderr
        self._redirected = stdout is None
        if stdout is None:
            self._original_stdout = sys.stdout
            self._stdout = sys.stdout
        else:
            self._stdout = stdout
        if self._redirected:
            # stdout is reserved for TPCP; third-party prints belong on stderr.
            sys.stdout = sys.stderr

        self._lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._condition = threading.Condition(self._lock)
        self._seq = 0
        self._run_id: str | None = None
        self._state = "connecting"
        self._current_step = 0

        self._handshaken = False
        self._config: RunConfig | None = None
        self._configure_message: dict[str, Any] | None = None
        self._configure_config: RunConfig | None = None
        self._configure_error: InvalidConfiguration | None = None
        self._start_requested = False
        self._pause_requested = False
        self._resume_requested = False
        self._stop_requested = False
        self._stop_reason = "user"
        self._stop_handled = False
        self._checkpoint_path: str | None = None
        self._closed = False
        self._started_sent = False

        self._heartbeat_stop = threading.Event()
        self._reader_thread: threading.Thread | None = None
        self._heartbeat_thread: threading.Thread | None = None

    # --- handshake --------------------------------------------------------

    def handshake(
        self,
        capabilities: list[str] | None = None,
        parameters_schema: dict[str, Any] | None = None,
    ) -> "TrainingDebugger":
        if self._handshaken:
            raise RuntimeError("handshake() can only be called once")
        self._handshaken = True
        self._send_event(
            "hello",
            {
                "protocol_versions": list(SUPPORTED_PROTOCOL_VERSIONS),
                "script_name": self.script_name,
                "script_version": self.script_version,
                "capabilities": list(capabilities if capabilities is not None else self.capabilities),
                "parameters_schema": parameters_schema,
            },
        )
        self._reader_thread = threading.Thread(
            target=self._read_loop, name="tpcp-reader", daemon=True
        )
        self._reader_thread.start()
        self._heartbeat_thread = threading.Thread(
            target=self._heartbeat_loop, name="tpcp-heartbeat", daemon=True
        )
        self._heartbeat_thread.start()
        return self

    def wait_for_start(self, timeout: float | None = None) -> RunConfig:
        if not self._handshaken:
            raise RuntimeError("handshake() must be called before wait_for_start()")
        deadline = None if timeout is None else time.monotonic() + timeout

        with self._condition:
            while self._configure_message is None and self._configure_error is None:
                self._raise_if_closed()
                if not self._condition.wait(_remaining(deadline)):
                    raise TimeoutError("configure was not received in time")
            if self._configure_error is not None:
                raise self._configure_error
            message = self._configure_message

        config = self._configure_config
        assert config is not None
        self._config = config
        if message.get("run_id"):
            self._run_id = message["run_id"]
        self._send_event("ready", {"parameters": config.parameters()}, reply_to=message["id"])

        with self._condition:
            while not self._start_requested:
                if self._stop_requested:
                    raise TrainingStopped(self._stop_reason, None, self._current_step)
                self._raise_if_closed()
                if not self._condition.wait(_remaining(deadline)):
                    raise TimeoutError("start was not received in time")
        self._state = "starting"
        return config

    # --- safe-point API ---------------------------------------------------

    def poll(self, global_step: int) -> int:
        if self._config is None:
            raise RuntimeError("wait_for_start() must be called before poll()")
        step = int(global_step)
        started_event: tuple[str, int] | None = None

        with self._condition:
            self._current_step = step
            if not self._started_sent:
                self._started_sent = True
                event_name = "resumed" if self._config.resume_from else "started"
                started_event = (event_name, step)
            stop = self._stop_requested
            pause = self._pause_requested and not stop
            if pause:
                self._pause_requested = False

        if started_event is not None:
            self._send_event(started_event[0], {"global_step": started_event[1]})
        if stop:
            self._handle_stop(step)
        if pause:
            self._handle_pause(step)
        return step

    def report_metric(self, global_step: int, metrics: dict[str, float], *, epoch: int = 0) -> None:
        self._require_started()
        step = int(global_step)
        if not isinstance(metrics, dict) or "loss" not in metrics:
            raise InvalidConfiguration("metrics must be a mapping containing 'loss'")
        for name, value in metrics.items():
            if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
                raise InvalidConfiguration(f"metric {name!r} must be a finite number")
        with self._lock:
            self._current_step = step
        self._send_event(
            "metric",
            {"global_step": step, "epoch": int(epoch), "metrics": dict(metrics)},
        )

    def report_progress(
        self,
        global_step: int,
        *,
        total_steps: int | None = None,
        epoch: int | None = None,
        total_epochs: int | None = None,
    ) -> None:
        self._require_started()
        step = int(global_step)
        if total_steps is not None and total_steps < 1:
            raise InvalidConfiguration("total_steps must be >= 1 when provided")
        payload: dict[str, Any] = {"global_step": step, "total_steps": total_steps}
        if epoch is not None:
            payload["epoch"] = int(epoch)
        if total_epochs is not None:
            payload["total_epochs"] = int(total_epochs)
        with self._lock:
            self._current_step = step
        self._send_event("progress", payload)

    def report_checkpoint(self, path: str, global_step: int, *, complete: bool = True) -> None:
        self._require_started()
        if not path:
            raise InvalidConfiguration("checkpoint path must not be empty")
        self._send_event(
            "checkpoint",
            {"path": str(path), "global_step": int(global_step), "complete": bool(complete)},
        )

    def complete(self, global_step: int | None = None) -> None:
        self._require_started()
        step = self._current_step if global_step is None else int(global_step)
        with self._lock:
            self._current_step = step
            self._state = "completed"
        self._heartbeat_stop.set()
        self._send_event("completed", {"global_step": step})

    def fail(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        with self._lock:
            self._state = "failed"
        self._heartbeat_stop.set()
        self._send_error(
            code or ERROR_INTERNAL,
            message or "training failed",
            details=details,
            retryable=retryable,
        )

    def close(self) -> None:
        with self._condition:
            self._closed = True
            self._condition.notify_all()
        self._heartbeat_stop.set()
        if self._redirected:
            sys.stdout = self._original_stdout
            self._redirected = False

    # --- internals: reading and commands ----------------------------------

    def _read_loop(self) -> None:
        try:
            for line in self._stdin:
                if self._closed:
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    message = load_message(line)
                except ProtocolError as exc:
                    self._send_error(exc.code, exc.message, details=exc.details)
                    continue
                self._handle_command(message)
        except Exception as exc:
            self._send_error(ERROR_INTERNAL, f"stdin reader failed: {exc}")
        finally:
            with self._condition:
                self._closed = True
                self._condition.notify_all()

    def _handle_command(self, message: dict[str, Any]) -> None:
        name = message["name"]
        if message.get("run_id"):
            with self._lock:
                self._run_id = message["run_id"]

        if name == "configure":
            self._handle_configure(message)
            return

        if name == "shutdown":
            with self._condition:
                self._closed = True
                self._condition.notify_all()
            return

        if name not in ("start", "pause", "resume", "stop"):
            self._send_error(
                ERROR_INVALID_STATE,
                f"unsupported command {name!r}",
                reply_to=message["id"],
            )
            return

        with self._condition:
            if name == "start":
                self._start_requested = True
            elif name == "pause":
                if self._state != "paused":
                    self._pause_requested = True
            elif name == "resume":
                self._resume_requested = True
            else:
                if not self._stop_requested:
                    self._stop_requested = True
                    self._stop_reason = message["payload"].get("reason") or "user"
            self._condition.notify_all()

        self._send_ack(name, message)

    def _handle_configure(self, message: dict[str, Any]) -> None:
        try:
            config = parse_configure(message["payload"])
        except InvalidConfiguration as exc:
            with self._condition:
                self._configure_error = exc
                self._condition.notify_all()
            self._send_ack("configure", message, accepted=False, reason=exc.message)
            self._send_error(
                ERROR_INVALID_CONFIG,
                exc.message,
                details=exc.details,
                reply_to=message["id"],
            )
            return

        with self._condition:
            self._configure_message = message
            self._configure_config = config
            self._condition.notify_all()
        self._send_ack("configure", message)

    # --- internals: pause and stop ----------------------------------------

    def _handle_pause(self, step: int) -> None:
        with self._lock:
            self._state = "paused"
        if self._on_pause is not None:
            try:
                self._on_pause(step)
            except Exception as exc:
                self.fail(ERROR_INTERNAL, f"on_pause callback failed: {exc}", details={"step": step})
                raise
        self._send_event("paused", {"global_step": step})

        with self._condition:
            while not (self._resume_requested or self._stop_requested or self._closed):
                self._condition.wait()
            stop = self._stop_requested
            self._resume_requested = False
            closed = self._closed

        if stop:
            self._handle_stop(step)
        if closed and not self._stop_handled:
            self._stop_requested = True
            self._stop_reason = "control channel closed"
            self._handle_stop(step)

        with self._lock:
            self._state = "running"
        if self._on_resume is not None:
            try:
                self._on_resume(step)
            except Exception as exc:
                self.fail(ERROR_INTERNAL, f"on_resume callback failed: {exc}", details={"step": step})
                raise
        self._send_event("resumed", {"global_step": step})

    def _handle_stop(self, step: int) -> None:
        with self._condition:
            if self._stop_handled:
                raise TrainingStopped(self._stop_reason, self._checkpoint_path, step)
            self._stop_handled = True
            reason = self._stop_reason
            self._state = "stopping"

        self._send_event("stopping", {"reason": reason})
        checkpoint_path: str | None = None
        if self._on_checkpoint is not None:
            try:
                result = self._on_checkpoint(step)
            except Exception as exc:
                self.fail(ERROR_INTERNAL, f"on_checkpoint callback failed: {exc}", details={"step": step})
                raise
            if result is not None:
                checkpoint_path = str(result)
                self.report_checkpoint(checkpoint_path, step, complete=True)

        with self._lock:
            self._checkpoint_path = checkpoint_path
            self._state = "stopped"
        self._send_event(
            "stopped",
            {"global_step": step, "checkpoint_path": checkpoint_path, "reason": reason},
        )
        self._heartbeat_stop.set()
        raise TrainingStopped(reason, checkpoint_path, step)

    # --- internals: heartbeat and sending ---------------------------------

    def _heartbeat_loop(self) -> None:
        while not self._heartbeat_stop.wait(self._heartbeat_interval):
            with self._lock:
                state = self._state
                step = self._current_step
            try:
                self._send_event("heartbeat", {"state": state, "global_step": step})
            except Exception:
                return

    def _send_ack(
        self,
        name: str,
        message: dict[str, Any],
        *,
        accepted: bool = True,
        reason: str | None = None,
    ) -> None:
        payload: dict[str, Any] = {"accepted": accepted, "command": name}
        if reason:
            payload["reason"] = reason
        self._send_event("ack", payload, reply_to=message["id"])

    def _send_error(
        self,
        code: str,
        message: str,
        *,
        details: dict[str, Any] | None = None,
        reply_to: str | None = None,
        retryable: bool = False,
    ) -> None:
        self._send_event(
            "error",
            {
                "code": code,
                "message": message,
                "retryable": retryable,
                "details": details or {},
            },
            reply_to=reply_to,
        )

    def _send_event(
        self,
        name: str,
        payload: dict[str, Any],
        *,
        reply_to: str | None = None,
    ) -> None:
        with self._write_lock:
            self._seq += 1
            message: dict[str, Any] = {
                "protocol": PROTOCOL_VERSION,
                "type": "event",
                "id": str(uuid.uuid4()),
                "seq": self._seq,
                "timestamp": utc_timestamp(),
                "name": name,
                "payload": payload,
            }
            if self._run_id:
                message["run_id"] = self._run_id
            if reply_to:
                message["reply_to"] = reply_to
            self._stdout.write(dump_message(message) + "\n")
            self._stdout.flush()

    # --- internals: guards ------------------------------------------------

    def _require_started(self) -> None:
        if self._config is None:
            raise RuntimeError("wait_for_start() must be called before reporting")

    def _raise_if_closed(self) -> None:
        if self._closed:
            raise TrainingStopped("control channel closed", None, self._current_step)


def _remaining(deadline: float | None) -> float | None:
    if deadline is None:
        return None
    return max(0.0, deadline - time.monotonic())
