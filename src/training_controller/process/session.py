"""QProcess-backed transport for one training subprocess (TPCP stdout/stdin)."""

from __future__ import annotations

import codecs

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, Signal

from training_controller.protocol.codec import EventDecoder, encode_command
from training_controller.protocol.messages import (
    ERROR_HEARTBEAT_TIMEOUT,
    ERROR_INTERNAL,
    ERROR_PROTOCOL,
    Command,
    Event,
    ProtocolError,
)

HANDSHAKE_TIMEOUT_MS = 10_000
HEARTBEAT_TIMEOUT_MS = 15_000


class ProcessSession(QObject):
    """Owns a training process and nothing else: no lifecycle policy here."""

    event_received = Signal(object)
    stderr_received = Signal(str)
    process_exited = Signal(int)
    transport_error = Signal(str)
    handshake_timeout = Signal()
    heartbeat_timeout = Signal()

    def __init__(
        self,
        run_id: str,
        *,
        handshake_timeout_ms: int = HANDSHAKE_TIMEOUT_MS,
        heartbeat_timeout_ms: int = HEARTBEAT_TIMEOUT_MS,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._run_id = run_id
        self._decoder = EventDecoder(run_id)
        self._stderr_decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._handshake_timeout_ms = handshake_timeout_ms
        self._heartbeat_timeout_ms = heartbeat_timeout_ms

        self._process = QProcess(self)
        self._process.setProcessChannelMode(QProcess.ProcessChannelMode.SeparateChannels)
        self._process.started.connect(self._on_started)
        self._process.readyReadStandardOutput.connect(self._on_stdout)
        self._process.readyReadStandardError.connect(self._on_stderr)
        self._process.finished.connect(self._on_finished)
        self._process.errorOccurred.connect(self._on_process_error)

        self._handshake_timer = QTimer(self)
        self._handshake_timer.setSingleShot(True)
        self._handshake_timer.timeout.connect(self._on_handshake_timeout)

        self._heartbeat_timer = QTimer(self)
        self._heartbeat_timer.setSingleShot(True)
        self._heartbeat_timer.timeout.connect(self._on_heartbeat_timeout)

        self._hello_seen = False
        self._exited = False
        self._forced = False
        self._crashed = False
        self._unresponsive = False
        self._exit_code: int | None = None
        self._last_error: ProtocolError | None = None

    @property
    def run_id(self) -> str:
        return self._run_id

    @property
    def is_running(self) -> bool:
        return self._process.state() != QProcess.ProcessState.NotRunning

    @property
    def forced(self) -> bool:
        return self._forced

    @property
    def crashed(self) -> bool:
        return self._crashed

    @property
    def unresponsive(self) -> bool:
        return self._unresponsive

    @property
    def exit_code(self) -> int | None:
        return self._exit_code

    @property
    def last_error(self) -> ProtocolError | None:
        return self._last_error

    def start(self, interpreter: str, script: str, cwd: str, env: dict[str, str] | None = None) -> None:
        if self._process.state() != QProcess.ProcessState.NotRunning:
            raise RuntimeError("session has already been started")
        self._decoder.reset(self._run_id)
        self._process.setProgram(interpreter)
        self._process.setArguments([script, "--control-stdio"])
        self._process.setWorkingDirectory(cwd)
        process_env = QProcessEnvironment.systemEnvironment()
        for key, value in (env or {}).items():
            process_env.insert(key, value)
        self._process.setProcessEnvironment(process_env)
        self._process.start()

    def send(self, command: Command) -> None:
        if not self.is_running:
            raise RuntimeError("cannot send a command to a process that is not running")
        data = encode_command(command)
        self._process.write(data)

    def terminate_confirmed(self) -> None:
        """Forced kill. Only call after explicit user (or pre-authorized schedule) consent."""
        if self._process.state() == QProcess.ProcessState.NotRunning:
            return
        self._forced = True
        self._process.kill()

    def dispose(self) -> None:
        self._handshake_timer.stop()
        self._heartbeat_timer.stop()
        if self._process.state() != QProcess.ProcessState.NotRunning:
            self._process.kill()
            self._process.waitForFinished(2000)

    def _on_started(self) -> None:
        if self._handshake_timeout_ms > 0:
            self._handshake_timer.start(self._handshake_timeout_ms)

    def _on_stdout(self) -> None:
        if self._exited:
            return
        data = bytes(self._process.readAllStandardOutput())
        if not data:
            return
        self._feed_stdout(data)

    def _feed_stdout(self, data: bytes) -> None:
        try:
            events = self._decoder.feed(data)
        except ProtocolError as exc:
            for event in exc.pending_events:
                self._deliver(event)
            self._report_error(exc)
            return
        for event in events:
            self._deliver(event)

    def _deliver(self, event: Event) -> None:
        if event.name == "hello":
            self._hello_seen = True
            self._handshake_timer.stop()
            if self._heartbeat_timeout_ms > 0:
                self._heartbeat_timer.start(self._heartbeat_timeout_ms)
        elif self._hello_seen and self._heartbeat_timeout_ms > 0 and not self._exited:
            self._heartbeat_timer.start(self._heartbeat_timeout_ms)
        if self._unresponsive:
            self._unresponsive = False
        self.event_received.emit(event)

    def _on_stderr(self) -> None:
        if self._exited:
            return
        data = bytes(self._process.readAllStandardError())
        if not data:
            return
        text = self._stderr_decoder.decode(data)
        if text:
            self.stderr_received.emit(text)

    def _on_handshake_timeout(self) -> None:
        self._handshake_timer.stop()
        self._report_error(
            ProtocolError(ERROR_PROTOCOL, f"handshake timeout: no hello within {self._handshake_timeout_ms} ms")
        )
        self.handshake_timeout.emit()

    def _on_heartbeat_timeout(self) -> None:
        self._heartbeat_timer.stop()
        self._unresponsive = True
        self._report_error(
            ProtocolError(
                ERROR_HEARTBEAT_TIMEOUT,
                f"no heartbeat or valid event within {self._heartbeat_timeout_ms} ms",
            )
        )
        self.heartbeat_timeout.emit()

    def _on_finished(self, exit_code: int, exit_status: QProcess.ExitStatus) -> None:
        if self._exited:
            return
        self._exited = True
        self._exit_code = exit_code
        self._crashed = exit_status == QProcess.ExitStatus.CrashExit or exit_code != 0
        self._handshake_timer.stop()
        self._heartbeat_timer.stop()

        remaining_stdout = bytes(self._process.readAllStandardOutput())
        if remaining_stdout:
            self._feed_stdout(remaining_stdout)
        try:
            self._decoder.finish()
        except ProtocolError as exc:
            self._report_error(exc)

        remaining_stderr = bytes(self._process.readAllStandardError())
        tail = self._stderr_decoder.decode(remaining_stderr, final=True)
        if tail:
            self.stderr_received.emit(tail)

        self.process_exited.emit(exit_code)

    def _on_process_error(self, error: QProcess.ProcessError) -> None:
        if error == QProcess.ProcessError.FailedToStart:
            if self._exited:
                return
            self._exited = True
            self._handshake_timer.stop()
            self._heartbeat_timer.stop()
            self._report_error(
                ProtocolError(ERROR_INTERNAL, f"failed to start process: {self._process.errorString()}")
            )
            self.process_exited.emit(-1)

    def _report_error(self, exc: ProtocolError) -> None:
        self._last_error = exc
        self.transport_error.emit(f"{exc.code}: {exc.message}")
