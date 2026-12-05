from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, Signal

from training_controller.domain.models import JobConfig, RunConfig
from training_controller.services.run_service import RunService
from training_controller.storage.database import Database

NOW = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)


class FakeSession(QObject):
    event_received = Signal(object)
    stderr_received = Signal(str)
    process_exited = Signal(int)
    transport_error = Signal(str)
    handshake_timeout = Signal()
    heartbeat_timeout = Signal()

    def __init__(self, run_id: str):
        super().__init__()
        self.run_id = run_id
        self.started_args = None
        self.commands = []
        self.terminated = 0
        self.disposed = 0

    @property
    def is_running(self) -> bool:
        return True

    @property
    def forced(self) -> bool:
        return self.terminated > 0

    @property
    def unresponsive(self) -> bool:
        return False

    def start(self, interpreter, script, cwd, env=None):
        self.started_args = (interpreter, script, cwd, env)

    def send(self, command):
        self.commands.append(command)

    def terminate_confirmed(self):
        self.terminated += 1

    def dispose(self):
        self.disposed += 1


class FakeFactory:
    def __init__(self):
        self.sessions: list[FakeSession] = []

    def __call__(self, run_id: str) -> FakeSession:
        session = FakeSession(run_id)
        self.sessions.append(session)
        return session


def make_config(tmp_path) -> JobConfig:
    return JobConfig(
        interpreter="python",
        script="train.py",
        working_dir=str(tmp_path),
        run=RunConfig(
            learning_rate=0.01,
            loss_function="mse",
            batch_size=4,
            epochs=1,
            max_steps=100,
            seed=1,
        ),
    )


DEFAULT_PAYLOADS = {
    "hello": {
        "protocol_versions": ["tpcp/1.0"],
        "script_name": "fake",
        "script_version": "1.0",
        "capabilities": ["pause", "resume", "stop", "checkpoint"],
        "parameters_schema": None,
    },
    "ready": {"parameters": {}},
}


class UiEnv(SimpleNamespace):
    def start_run(self, job_id: str | None = None):
        job_id = job_id or self.service.create_job(make_config(self.tmp_path), name="demo")
        run_id = self.service.start(job_id)
        session = self.factory.sessions[-1]
        self.emit(session, "hello", 1, None)
        self.emit(session, "ready", 2, run_id)
        self.emit(session, "started", 3, run_id, {"global_step": 0})
        return run_id, session, job_id

    def emit(self, session: FakeSession, name: str, seq: int, run_id, payload=None):
        from training_controller.protocol.messages import PROTOCOL_VERSION, Event

        session.event_received.emit(
            Event(
                protocol=PROTOCOL_VERSION,
                type="event",
                id=f"evt-{seq}-{name}",
                run_id=run_id,
                seq=seq,
                timestamp=NOW,
                name=name,
                payload=DEFAULT_PAYLOADS.get(name, {}) if payload is None else payload,
            )
        )


@pytest.fixture
def ui_env(tmp_path, qapp):
    db = Database(tmp_path / "controller.db")
    db.initialize()
    factory = FakeFactory()
    service = RunService(db, session_factory=factory, stop_timeout_ms=0, clock=lambda: NOW)
    yield UiEnv(
        db=db,
        service=service,
        factory=factory,
        tmp_path=tmp_path,
        make_config=make_config,
        NOW=NOW,
    )
    service.dispose()
    db.close()
