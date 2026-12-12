from __future__ import annotations

import json
import os
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from training_debugger.client import (
    InvalidConfiguration,
    TrainingDebugger,
    TrainingStopped,
)

PROTOCOL = "tpcp/1.0"
RUN_ID = "run-1"
# Must be absolute on every OS; "C:/..." is not absolute on POSIX.
RESUME_PATH = str(Path(__file__).resolve().parent / "checkpoints" / "model.pt")
PARAMETERS = {
    "learning_rate": 0.01,
    "loss_function": "mse",
    "batch_size": 4,
    "epochs": 2,
    "max_steps": 10,
    "seed": 1,
    "extra": {"hidden": 8},
}


class Capture:
    def __init__(self):
        self._lock = threading.Lock()
        self._buffer = ""

    def write(self, text: str) -> int:
        with self._lock:
            self._buffer += text
        return len(text)

    def flush(self) -> None:
        pass

    def text(self) -> str:
        with self._lock:
            return self._buffer

    def messages(self) -> list[dict]:
        parsed = []
        for line in self.text().splitlines():
            line = line.strip()
            if line:
                parsed.append(json.loads(line))
        return parsed

    def names(self) -> list[str]:
        return [message["name"] for message in self.messages()]


class CommandChannel:
    def __init__(self):
        read_fd, write_fd = os.pipe()
        self.reader = open(read_fd, "r", encoding="utf-8", newline="\n")
        self.writer = open(write_fd, "w", encoding="utf-8", newline="\n")
        self.seq = 0

    def send(
        self,
        name: str,
        payload: dict | None = None,
        *,
        run_id: str | None = RUN_ID,
        reply_to: str | None = None,
    ) -> str:
        self.seq += 1
        command_id = f"cmd-{self.seq}"
        message = {
            "protocol": PROTOCOL,
            "type": "command",
            "id": command_id,
            "seq": self.seq,
            "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "name": name,
            "payload": payload or {},
        }
        if run_id is not None:
            message["run_id"] = run_id
        if reply_to is not None:
            message["reply_to"] = reply_to
        text = json.dumps(message)
        # NaN/Infinity are not valid JSON; the control side emits them as
        # overflowing literals so the SDK still parses the command and can
        # reject the value semantically.
        text = text.replace("NaN", "1e999").replace("Infinity", "1e999")
        self.writer.write(text + "\n")
        self.writer.flush()
        return command_id

    def close(self) -> None:
        try:
            self.writer.close()
        except OSError:
            pass


@pytest.fixture
def sdk_env():
    channel = CommandChannel()
    out = Capture()
    err = Capture()
    created: list[TrainingDebugger] = []

    def make(**overrides) -> TrainingDebugger:
        options = {
            "script_name": "demo-script",
            "script_version": "0.1",
            "stdin": channel.reader,
            "stdout": out,
            "stderr": err,
            "heartbeat_interval": 0.05,
        }
        options.update(overrides)
        debugger = TrainingDebugger(**options)
        created.append(debugger)
        return debugger

    yield SimpleNamespace(channel=channel, out=out, err=err, make=make, created=created)

    for debugger in created:
        debugger.close()
    channel.close()


def wait_for_message(capture: Capture, name: str, *, timeout: float = 2.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for message in capture.messages():
            if message["name"] == name:
                return message
        time.sleep(0.005)
    raise AssertionError(f"no {name!r} event; saw {capture.names()}")


def wait_for_count(capture: Capture, name: str, count: int, *, timeout: float = 2.0) -> list[dict]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = [message for message in capture.messages() if message["name"] == name]
        if len(found) >= count:
            return found
        time.sleep(0.005)
    raise AssertionError(f"wanted {count} {name!r} events; saw {capture.names()}")


def wait_for_ack(capture: Capture, command: str, *, timeout: float = 2.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for message in capture.messages():
            if message["name"] == "ack" and message["payload"].get("command") == command:
                return message
        time.sleep(0.005)
    raise AssertionError(f"no ack for {command!r}; saw {capture.names()}")


def start_debugger(env, debugger: TrainingDebugger, *, resume_from=None, parameters=None, start=True):
    debugger.handshake(["pause", "resume", "stop", "checkpoint"])
    env.channel.send(
        "configure",
        {"parameters": parameters or dict(PARAMETERS), "resume_from": resume_from},
    )
    if start:
        env.channel.send("start", {})
    return debugger.wait_for_start(timeout=2.0)


def run_in_thread(func, results, errors):
    def target():
        try:
            results.append(func())
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread


# --- handshake and configuration -----------------------------------------


def test_handshake_sends_hello_and_starts_heartbeat(sdk_env):
    debugger = sdk_env.make(capabilities=["pause", "stop"])
    assert debugger.handshake(["pause", "resume"], {"type": "object"}) is debugger

    hello = wait_for_message(sdk_env.out, "hello")
    assert hello["protocol"] == PROTOCOL
    assert hello["type"] == "event"
    assert "run_id" not in hello
    assert hello["seq"] == 1
    payload = hello["payload"]
    assert payload["protocol_versions"] == [PROTOCOL]
    assert payload["script_name"] == "demo-script"
    assert payload["script_version"] == "0.1"
    assert payload["capabilities"] == ["pause", "resume"]
    assert payload["parameters_schema"] == {"type": "object"}

    heartbeat = wait_for_message(sdk_env.out, "heartbeat", timeout=1.0)
    assert heartbeat["payload"]["state"] == "connecting"
    assert heartbeat["payload"]["global_step"] == 0


def test_wait_for_start_returns_config_and_sends_ready(sdk_env):
    debugger = sdk_env.make()
    config = start_debugger(sdk_env, debugger, resume_from=RESUME_PATH)

    assert config.learning_rate == 0.01
    assert config.loss_function == "mse"
    assert config.batch_size == 4
    assert config.epochs == 2
    assert config.max_steps == 10
    assert config.seed == 1
    assert config.extra == {"hidden": 8}
    assert config.resume_from == RESUME_PATH

    ready = wait_for_message(sdk_env.out, "ready")
    assert ready["run_id"] == RUN_ID
    assert ready["reply_to"] == "cmd-1"
    assert ready["payload"]["parameters"]["learning_rate"] == 0.01

    acks = wait_for_count(sdk_env.out, "ack", 1)
    assert acks[0]["reply_to"] == "cmd-1"
    assert acks[0]["payload"]["accepted"] is True


@pytest.mark.parametrize(
    "mutate, fragment",
    [
        (lambda p: p.pop("learning_rate"), "learning_rate"),
        (lambda p: p.update(loss_function=""), "loss_function"),
        (lambda p: p.update(batch_size=0), "batch_size"),
        (lambda p: p.update(epochs=0), "epochs"),
        (lambda p: p.update(seed="1"), "seed"),
        (lambda p: p.update(extra={"learning_rate": 0.1}), "extra"),
        (lambda p: p.update(extra={"w": float("nan")}), "finite"),
        (lambda p: p.update(custom=1), "unsupported"),
    ],
)
def test_invalid_parameters_report_error_without_ready(sdk_env, mutate, fragment):
    parameters = dict(PARAMETERS)
    mutate(parameters)
    debugger = sdk_env.make()
    debugger.handshake([])
    sdk_env.channel.send("configure", {"parameters": parameters, "resume_from": None})

    with pytest.raises(InvalidConfiguration) as excinfo:
        debugger.wait_for_start(timeout=2.0)
    assert fragment in str(excinfo.value).lower()

    error = wait_for_message(sdk_env.out, "error")
    assert error["payload"]["code"] == "INVALID_CONFIG"
    assert error["reply_to"] == "cmd-1"
    assert "ready" not in sdk_env.out.names()


def test_wait_for_start_times_out_without_configure(sdk_env):
    debugger = sdk_env.make()
    debugger.handshake([])
    with pytest.raises(TimeoutError):
        debugger.wait_for_start(timeout=0.1)


# --- reporting ------------------------------------------------------------


def test_report_events_share_run_id_and_increment_seq(sdk_env):
    debugger = sdk_env.make()
    start_debugger(sdk_env, debugger)
    debugger.poll(0)

    debugger.report_metric(1, {"loss": 0.5, "val_loss": 0.6}, epoch=0)
    debugger.report_progress(1, total_steps=100, epoch=0, total_epochs=2)
    debugger.report_checkpoint("C:/ckpt/step1.pt", 1)
    debugger.complete(2)

    messages = sdk_env.out.messages()
    metric = next(m for m in messages if m["name"] == "metric")
    assert metric["payload"] == {"global_step": 1, "epoch": 0, "metrics": {"loss": 0.5, "val_loss": 0.6}}
    progress = next(m for m in messages if m["name"] == "progress")
    assert progress["payload"]["total_steps"] == 100
    checkpoint = next(m for m in messages if m["name"] == "checkpoint")
    assert checkpoint["payload"] == {"path": "C:/ckpt/step1.pt", "global_step": 1, "complete": True}
    completed = next(m for m in messages if m["name"] == "completed")
    assert completed["payload"] == {"global_step": 2}

    seqs = [message["seq"] for message in messages]
    assert seqs == list(range(1, len(seqs) + 1))
    assert all(message.get("run_id") == RUN_ID for message in messages[1:])


def test_first_poll_sends_resumed_with_loaded_step(sdk_env):
    debugger = sdk_env.make()
    start_debugger(sdk_env, debugger, resume_from=RESUME_PATH)

    debugger.poll(40)

    resumed = wait_for_message(sdk_env.out, "resumed")
    assert resumed["payload"] == {"global_step": 40}


def test_fail_sends_error_event_and_stops_heartbeat(sdk_env):
    debugger = sdk_env.make()
    start_debugger(sdk_env, debugger)
    debugger.poll(0)

    debugger.fail("TRAINING_ERROR", "loss became nan", retryable=False, details={"step": 4})

    error = wait_for_message(sdk_env.out, "error")
    assert error["payload"]["code"] == "TRAINING_ERROR"
    assert error["payload"]["message"] == "loss became nan"
    assert error["payload"]["details"] == {"step": 4}
    time.sleep(0.06)
    before = len([m for m in sdk_env.out.messages() if m["name"] == "heartbeat"])
    time.sleep(0.15)
    assert len([m for m in sdk_env.out.messages() if m["name"] == "heartbeat"]) == before


# --- pause and stop at safe points ---------------------------------------


def test_pause_blocks_poll_until_resume_and_invokes_callbacks(sdk_env):
    calls = []
    debugger = sdk_env.make(
        on_pause=lambda step: calls.append(("pause", step)),
        on_resume=lambda step: calls.append(("resume", step)),
    )
    start_debugger(sdk_env, debugger)
    debugger.poll(4)

    sdk_env.channel.send("pause")
    wait_for_ack(sdk_env.out, "pause")
    results: list[int] = []
    errors: list[BaseException] = []
    thread = run_in_thread(lambda: debugger.poll(5), results, errors)
    paused = wait_for_message(sdk_env.out, "paused")
    time.sleep(0.05)
    assert thread.is_alive()
    assert paused["payload"] == {"global_step": 5}

    sdk_env.channel.send("resume")
    thread.join(2.0)
    assert not thread.is_alive()
    assert errors == []
    assert results == [5]

    resumed = wait_for_message(sdk_env.out, "resumed")
    assert resumed["payload"] == {"global_step": 5}
    assert calls == [("pause", 5), ("resume", 5)]


def test_stop_at_safe_point_saves_checkpoint_and_raises(sdk_env, tmp_path):
    checkpoint = tmp_path / "stop.json"
    calls = []

    def on_checkpoint(step):
        calls.append(step)
        checkpoint.write_text("state", encoding="utf-8")
        return str(checkpoint)

    debugger = sdk_env.make(on_checkpoint=on_checkpoint)
    start_debugger(sdk_env, debugger)
    sdk_env.channel.send("stop", {"reason": "user"})
    wait_for_ack(sdk_env.out, "stop")

    with pytest.raises(TrainingStopped) as excinfo:
        debugger.poll(7)

    assert calls == [7]
    assert excinfo.value.reason == "user"
    assert excinfo.value.checkpoint_path == str(checkpoint)
    assert excinfo.value.global_step == 7

    stopping = wait_for_message(sdk_env.out, "stopping")
    assert stopping["payload"] == {"reason": "user"}
    saved = wait_for_message(sdk_env.out, "checkpoint")
    assert saved["payload"] == {"path": str(checkpoint), "global_step": 7, "complete": True}
    stopped = wait_for_message(sdk_env.out, "stopped")
    assert stopped["payload"] == {
        "global_step": 7,
        "checkpoint_path": str(checkpoint),
        "reason": "user",
    }


def test_stop_while_paused_still_saves_and_exits(sdk_env, tmp_path):
    checkpoint = tmp_path / "paused-stop.json"

    def on_checkpoint(step):
        checkpoint.write_text("state", encoding="utf-8")
        return str(checkpoint)

    debugger = sdk_env.make(on_checkpoint=on_checkpoint)
    start_debugger(sdk_env, debugger)
    debugger.poll(2)

    sdk_env.channel.send("pause")
    wait_for_ack(sdk_env.out, "pause")

    errors: list[BaseException] = []
    results: list[int] = []
    thread = run_in_thread(lambda: debugger.poll(3), results, errors)
    paused = wait_for_message(sdk_env.out, "paused")
    assert paused["payload"] == {"global_step": 3}
    time.sleep(0.05)
    assert thread.is_alive()

    sdk_env.channel.send("stop", {"reason": "scheduled"})
    thread.join(2.0)
    assert not thread.is_alive()
    assert results == []
    assert len(errors) == 1
    stopped = errors[0]
    assert isinstance(stopped, TrainingStopped)
    assert stopped.reason == "scheduled"
    assert stopped.checkpoint_path is not None
    assert wait_for_message(sdk_env.out, "stopped")["payload"]["reason"] == "scheduled"


def test_unknown_command_reports_error_and_keeps_running(sdk_env):
    debugger = sdk_env.make()
    start_debugger(sdk_env, debugger)

    sdk_env.channel.send("teleport")
    error = wait_for_message(sdk_env.out, "error")
    assert error["payload"]["code"] == "INVALID_STATE"
    assert "teleport" in error["payload"]["message"]

    debugger.report_metric(1, {"loss": 0.9}, epoch=0)
    assert wait_for_message(sdk_env.out, "metric")["payload"]["global_step"] == 1


def test_third_party_prints_are_redirected_to_stderr(monkeypatch):
    channel = CommandChannel()
    protocol_stream = Capture()
    log_stream = Capture()
    monkeypatch.setattr(sys, "stdout", protocol_stream)
    monkeypatch.setattr(sys, "stderr", log_stream)

    debugger = TrainingDebugger(script_name="redirect-demo", stdin=channel.reader, heartbeat_interval=0.05)
    try:
        debugger.handshake([])
        print("third party log line")
        time.sleep(0.02)
        assert "third party log line" in log_stream.text()
        assert "third party log line" not in protocol_stream.text()
        assert wait_for_message(protocol_stream, "hello")["payload"]["script_name"] == "redirect-demo"
    finally:
        debugger.close()
        channel.close()
    assert sys.stdout is protocol_stream
