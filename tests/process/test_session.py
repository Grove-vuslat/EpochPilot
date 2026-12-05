from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from training_controller.process.session import ProcessSession
from training_controller.protocol.messages import PROTOCOL_VERSION, Command

RUN_ID = "33333333-3333-4333-8333-333333333333"
FAKE_SCRIPT = Path(__file__).resolve().parents[1] / "fakes" / "training_script.py"


class Recorder:
    def __init__(self, session: ProcessSession):
        self.session = session
        self.events = []
        self.errors: list[str] = []
        self.stderr: list[str] = []
        self.exit_codes: list[int] = []
        self.handshake_timeouts = 0
        self.heartbeat_timeouts = 0
        session.event_received.connect(self.events.append)
        session.transport_error.connect(self.errors.append)
        session.stderr_received.connect(self.stderr.append)
        session.process_exited.connect(self.exit_codes.append)
        session.handshake_timeout.connect(lambda: setattr(self, "handshake_timeouts", self.handshake_timeouts + 1))
        session.heartbeat_timeout.connect(lambda: setattr(self, "heartbeat_timeouts", self.heartbeat_timeouts + 1))

    def names(self) -> list[str]:
        return [event.name for event in self.events]

    def event(self, name: str):
        return next(event for event in self.events if event.name == name)


@pytest.fixture
def sessions():
    created: list[ProcessSession] = []
    yield created
    for session in created:
        session.dispose()


def launch(qtbot, sessions, mode: str = "normal", *, handshake_ms: int = 4000, heartbeat_ms: int = 4000, env=None):
    session = ProcessSession(RUN_ID, handshake_timeout_ms=handshake_ms, heartbeat_timeout_ms=heartbeat_ms)
    recorder = Recorder(session)
    sessions.append(session)
    session.start(
        sys.executable,
        str(FAKE_SCRIPT),
        str(FAKE_SCRIPT.parent),
        {"FAKE_MODE": mode, "FAKE_HEARTBEAT_INTERVAL": "0.2", **(env or {})},
    )
    return session, recorder


def wait_event(qtbot, recorder: Recorder, name: str, timeout: int = 5000):
    qtbot.waitUntil(lambda: name in recorder.names(), timeout=timeout)
    return recorder.event(name)


def send(session: ProcessSession, name: str, seq: int, payload: dict | None = None) -> None:
    session.send(
        Command(
            protocol=PROTOCOL_VERSION,
            type="command",
            id=f"cmd-{seq}",
            run_id=RUN_ID,
            seq=seq,
            timestamp=datetime.now(timezone.utc),
            name=name,
            payload=payload or {},
        )
    )


CONFIGURE_PAYLOAD = {
    "parameters": {
        "learning_rate": 0.05,
        "loss_function": "mse",
        "batch_size": 4,
        "epochs": 2,
        "max_steps": 100,
        "seed": 7,
        "extra": {"hidden": 8},
    },
    "resume_from": None,
}


def ready_session(qtbot, sessions, mode: str = "normal"):
    session, recorder = launch(qtbot, sessions, mode=mode)
    wait_event(qtbot, recorder, "hello")
    send(session, "configure", 1, CONFIGURE_PAYLOAD)
    wait_event(qtbot, recorder, "ready")
    return session, recorder


def test_handshake_emits_hello_event(qtbot, sessions):
    session, recorder = launch(qtbot, sessions)
    hello = wait_event(qtbot, recorder, "hello")
    assert hello.payload["script_name"] == "fake"
    assert hello.payload["protocol_versions"] == [PROTOCOL_VERSION]
    assert "pause" in hello.payload["capabilities"]
    assert session.is_running


def test_configure_round_trip_includes_ack_and_ready(qtbot, sessions):
    session, recorder = launch(qtbot, sessions)
    wait_event(qtbot, recorder, "hello")
    send(session, "configure", 1, CONFIGURE_PAYLOAD)
    ready = wait_event(qtbot, recorder, "ready")
    ack = wait_event(qtbot, recorder, "ack")
    assert ack.reply_to == "cmd-1"
    assert ack.payload["accepted"] is True
    assert ready.payload["parameters"]["learning_rate"] == 0.05


def test_start_produces_started_and_metrics(qtbot, sessions):
    session, recorder = ready_session(qtbot, sessions)
    send(session, "start", 2)
    wait_event(qtbot, recorder, "started")
    metric = wait_event(qtbot, recorder, "metric")
    assert metric.payload["global_step"] >= 0
    assert "loss" in metric.payload["metrics"]
    progress = wait_event(qtbot, recorder, "progress")
    assert progress.payload["total_steps"] == 100


def test_stderr_is_forwarded_separately(qtbot, sessions):
    session, recorder = launch(qtbot, sessions)
    qtbot.waitUntil(lambda: "training log line" in "".join(recorder.stderr), timeout=5000)
    wait_event(qtbot, recorder, "hello")


def test_garbage_stdout_is_reported_and_channel_survives(qtbot, sessions):
    session, recorder = launch(qtbot, sessions, mode="garbage_stdout")
    wait_event(qtbot, recorder, "hello")
    qtbot.waitUntil(lambda: any("PROTOCOL_ERROR" in error for error in recorder.errors), timeout=5000)
    qtbot.waitUntil(lambda: "heartbeat" in recorder.names(), timeout=5000)
    assert session.is_running


def test_handshake_timeout_is_visible_without_killing(qtbot, sessions):
    session, recorder = launch(qtbot, sessions, mode="no_hello", handshake_ms=300)
    qtbot.waitSignal(session.handshake_timeout, timeout=4000).wait()
    assert session.is_running
    assert any("handshake" in error.lower() for error in recorder.errors)


def test_heartbeat_timeout_marks_unresponsive_without_killing(qtbot, sessions):
    session, recorder = launch(qtbot, sessions, mode="silent_after_hello", heartbeat_ms=300)
    wait_event(qtbot, recorder, "hello")
    qtbot.waitSignal(session.heartbeat_timeout, timeout=4000).wait()
    assert session.unresponsive is True
    assert session.is_running


def test_normal_stop_uses_protocol_and_exits_zero(qtbot, sessions):
    session, recorder = ready_session(qtbot, sessions)
    send(session, "start", 2)
    wait_event(qtbot, recorder, "started")
    send(session, "stop", 3, {"reason": "user"})
    stopped = wait_event(qtbot, recorder, "stopped")
    qtbot.waitUntil(lambda: bool(recorder.exit_codes), timeout=5000)
    assert stopped.payload["checkpoint_path"]
    assert recorder.exit_codes == [0]
    assert session.forced is False


def test_forced_terminate_is_explicit_and_does_not_fake_stopped(qtbot, sessions):
    session, recorder = ready_session(qtbot, sessions, mode="stop_ignored")
    send(session, "start", 2)
    wait_event(qtbot, recorder, "started")
    send(session, "stop", 3, {"reason": "user"})
    qtbot.wait(300)
    assert "stopped" not in recorder.names()
    session.terminate_confirmed()
    qtbot.waitUntil(lambda: bool(recorder.exit_codes), timeout=5000)
    assert session.forced is True
    assert "stopped" not in recorder.names()


def test_exit_code_is_reported_before_handshake(qtbot, sessions):
    session, recorder = launch(qtbot, sessions, mode="exit_now", handshake_ms=500)
    qtbot.waitUntil(lambda: bool(recorder.exit_codes), timeout=5000)
    assert recorder.exit_codes == [7]
    qtbot.wait(300)
    assert recorder.handshake_timeouts == 0


def test_crash_exit_is_flagged(qtbot, sessions):
    session, recorder = launch(qtbot, sessions, mode="crash")
    wait_event(qtbot, recorder, "hello")
    qtbot.waitUntil(lambda: bool(recorder.exit_codes), timeout=5000)
    assert recorder.exit_codes == [3]
    assert session.crashed is True


def test_truncated_output_at_exit_is_reported(qtbot, sessions):
    session, recorder = launch(qtbot, sessions, mode="truncate_json")
    wait_event(qtbot, recorder, "hello")
    qtbot.waitUntil(lambda: bool(recorder.exit_codes), timeout=5000)
    assert any("truncated" in error.lower() for error in recorder.errors)


def test_event_from_another_run_is_rejected(qtbot, sessions):
    session, recorder = launch(qtbot, sessions, mode="spoof_run")
    wait_event(qtbot, recorder, "hello")
    qtbot.waitUntil(lambda: any("different run" in error for error in recorder.errors), timeout=5000)


def test_arguments_are_passed_without_shell(qtbot, sessions):
    session, recorder = launch(qtbot, sessions, mode="echo_args")
    qtbot.waitUntil(lambda: any("ARGV=" in chunk for chunk in recorder.stderr), timeout=5000)
    line = next(chunk for chunk in recorder.stderr if "ARGV=" in chunk)
    argv = json.loads(line.split("ARGV=", 1)[1].strip())
    assert argv[0].endswith("training_script.py")
    assert "--control-stdio" in argv
    assert len(argv) == 2


def test_environment_overrides_are_applied(qtbot, sessions):
    session, recorder = launch(qtbot, sessions, mode="echo_args", env={"FAKE_MARKER": "abc"})
    qtbot.waitUntil(lambda: any("MARKER=abc" in chunk for chunk in recorder.stderr), timeout=5000)


def test_oversized_stdout_is_reported(qtbot, sessions):
    session, recorder = launch(qtbot, sessions, mode="huge_line")
    qtbot.waitUntil(lambda: any("1 MiB" in error for error in recorder.errors), timeout=8000)
