from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, Signal

from training_controller.domain.models import (
    CheckpointRef,
    JobConfig,
    Run,
    RunConfig,
    Schedule,
)
from training_controller.domain.states import RunState
from training_controller.protocol.messages import PROTOCOL_VERSION, Event
from training_controller.services.run_service import RunService, RunServiceError
from training_controller.storage.database import Database

NOW = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)

DEFAULT_PAYLOADS = {
    "hello": {
        "protocol_versions": ["tpcp/1.0"],
        "script_name": "fake",
        "script_version": "1.0",
        "capabilities": ["pause", "resume", "stop", "checkpoint"],
        "parameters_schema": None,
    },
    "ready": {"parameters": {}},
    "ack": {"accepted": True, "command": "pause"},
    "started": {"global_step": 0},
    "resumed": {"global_step": 40},
    "metric": {"global_step": 1, "epoch": 0, "metrics": {"loss": 0.5}},
    "progress": {"global_step": 1, "total_steps": 100, "epoch": 0, "total_epochs": 5},
    "checkpoint": {"path": "C:/ckpt/run.pt", "global_step": 10, "complete": True},
    "paused": {"global_step": 10},
    "stopping": {"reason": "user"},
    "stopped": {"global_step": 10, "checkpoint_path": None, "reason": "user"},
    "completed": {"global_step": 100},
    "heartbeat": {"state": "running", "global_step": 10},
    "error": {"code": "TRAINING_ERROR", "message": "boom", "retryable": False, "details": {}},
}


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


class Recorder:
    def __init__(self, service: RunService):
        self.states = []
        self.errors = []
        self.finished = []
        self.checkpoints = []
        self.metrics = []
        self.progress = []
        service.run_state_changed.connect(lambda run_id, state: self.states.append((run_id, state)))
        service.error_occurred.connect(
            lambda run_id, code, message: self.errors.append((run_id, code, message))
        )
        service.run_finished.connect(lambda run_id, state: self.finished.append((run_id, state)))
        service.checkpoint_changed.connect(lambda run_id, ref: self.checkpoints.append((run_id, ref)))
        service.metric_received.connect(
            lambda run_id, step, metrics: self.metrics.append((run_id, step, metrics))
        )
        service.progress_received.connect(lambda run_id, payload: self.progress.append((run_id, payload)))


@pytest.fixture
def env(tmp_path):
    db = Database(tmp_path / "controller.db")
    db.initialize()
    factory = FakeFactory()
    service = RunService(db, session_factory=factory, stop_timeout_ms=150, clock=lambda: NOW)
    recorder = Recorder(service)
    yield SimpleNamespace(
        service=service,
        factory=factory,
        db=db,
        tmp_path=tmp_path,
        recorder=recorder,
    )
    service.dispose()
    db.close()


def make_config(tmp_path=None) -> JobConfig:
    return JobConfig(
        interpreter="python",
        script="train.py",
        working_dir=str(tmp_path) if tmp_path else "C:/work",
        env={"A": "1"},
        run=RunConfig(
            learning_rate=0.05,
            loss_function="mse",
            batch_size=4,
            epochs=2,
            max_steps=100,
            seed=3,
            extra={"hidden": 16},
        ),
    )


def event(name: str, seq: int, run_id: str | None, payload: dict | None = None, reply_to: str | None = None) -> Event:
    return Event(
        protocol=PROTOCOL_VERSION,
        type="event",
        id=f"evt-{seq}-{name}",
        run_id=run_id,
        seq=seq,
        timestamp=NOW,
        name=name,
        payload=DEFAULT_PAYLOADS.get(name, {}) if payload is None else payload,
        reply_to=reply_to,
    )


def emit(session: FakeSession, name: str, seq: int, run_id: str | None, payload: dict | None = None, reply_to=None):
    session.event_received.emit(event(name, seq, run_id, payload, reply_to))


def new_job(env, name: str = "demo") -> str:
    return env.service.add_task(make_config(env.tmp_path), name=name)


def bring_to_running(env, job_id: str | None = None):
    service = env.service
    job_id = job_id or new_job(env)
    run_id = service.start(job_id)
    session = env.factory.sessions[-1]
    emit(session, "hello", 1, None)
    emit(session, "ready", 2, run_id)
    emit(session, "started", 3, run_id, {"global_step": 0})
    assert service.runs.get(run_id).state is RunState.RUNNING
    return run_id, session, job_id


# --- job + start ----------------------------------------------------------


def test_create_job_persists_config(env):
    job_id = env.service.create_job(make_config(env.tmp_path), name="demo")
    job = env.service.jobs.get(job_id)
    assert job is not None
    assert job.name == "demo"
    assert job.config.run.learning_rate == 0.05
    assert job.config.run.extra == {"hidden": 16}


def test_start_full_flow_sends_configure_and_start(env):
    service = env.service
    job_id = new_job(env)
    run_id = service.start(job_id)
    session = env.factory.sessions[-1]

    assert session.started_args == ("python", "train.py", str(env.tmp_path), {"A": "1"})
    assert service.runs.get(run_id).state is RunState.CONNECTING
    assert env.recorder.states == [(run_id, RunState.CONNECTING)]

    emit(session, "hello", 1, None)
    assert service.runs.get(run_id).state is RunState.CONFIGURING
    configure = session.commands[-1]
    assert configure.name == "configure"
    assert configure.payload["resume_from"] is None
    assert configure.payload["parameters"]["learning_rate"] == 0.05
    assert configure.payload["parameters"]["extra"] == {"hidden": 16}

    emit(session, "ready", 2, run_id)
    assert service.runs.get(run_id).state is RunState.STARTING
    assert session.commands[-1].name == "start"

    emit(session, "started", 3, run_id, {"global_step": 0})
    assert service.runs.get(run_id).state is RunState.RUNNING
    assert [state for _, state in env.recorder.states] == [
        RunState.CONNECTING,
        RunState.CONFIGURING,
        RunState.READY,
        RunState.STARTING,
        RunState.RUNNING,
    ]


def test_start_rejects_second_active_run(env):
    run_id, session, job_id = bring_to_running(env)
    with pytest.raises(RunServiceError) as exc:
        env.service.start(job_id)
    assert exc.value.code == "INVALID_STATE"
    assert len(env.factory.sessions) == 1


# --- task list ------------------------------------------------------------


def test_add_task_persists_without_starting(env):
    task_id = env.service.add_task(make_config(env.tmp_path), name="saved")
    assert env.service.first_task().id == task_id
    assert env.service.active_run() is None
    assert len(env.factory.sessions) == 0


def test_task_update_does_not_rewrite_started_run(env):
    task_id = env.service.add_task(make_config(env.tmp_path), name="v1")
    run_id = env.service.start(task_id)
    session = env.factory.sessions[-1]
    emit(session, "hello", 1, None)
    emit(session, "ready", 2, run_id)
    emit(session, "started", 3, run_id, {"global_step": 0})

    changed = make_config(env.tmp_path)
    changed.run.learning_rate = 0.5
    with pytest.raises(RunServiceError):
        env.service.update_task(task_id, changed, name="v2")

    env.service.stop(run_id)
    emit(session, "stopped", 4, run_id, {"global_step": 0, "checkpoint_path": None, "reason": "user"})
    session.process_exited.emit(0)
    updated = env.service.update_task(task_id, changed, name="v2")
    assert updated.name == "v2"
    assert env.service.runs.get(run_id).config.run.learning_rate == 0.05


def test_active_and_scheduled_tasks_cannot_be_removed(env):
    task_id = env.service.add_task(make_config(env.tmp_path), name="protected")
    env.service.schedules.create(
        Schedule(job_id=task_id, kind="start", run_at=NOW + timedelta(hours=1))
    )
    with pytest.raises(RunServiceError):
        env.service.remove_task(task_id)

    env.service.schedules.update_status(
        env.service.schedules.list_pending()[0].id, "cancelled"
    )
    run_id = env.service.start(task_id)
    with pytest.raises(RunServiceError):
        env.service.remove_task(task_id)
    session = env.factory.sessions[-1]
    emit(session, "hello", 1, None)
    emit(session, "ready", 2, run_id)
    emit(session, "started", 3, run_id, {"global_step": 0})
    with pytest.raises(RunServiceError):
        env.service.move_task(task_id, 1)


def test_start_requires_first_task(env):
    env.service.add_task(make_config(env.tmp_path), name="first")
    second_id = env.service.add_task(make_config(env.tmp_path), name="second")

    with pytest.raises(RunServiceError) as excinfo:
        env.service.start(second_id)
    assert excinfo.value.code == "INVALID_CONFIG"
    assert env.service.active_run() is None

    env.service.promote_task(second_id)
    run_id = env.service.start(second_id)
    assert env.service.runs.get(run_id).job_id == second_id


def test_continue_requires_first_task(env):
    env.service.add_task(make_config(env.tmp_path), name="first")
    second_id = env.service.add_task(make_config(env.tmp_path), name="second")
    job = env.service.jobs.get(second_id)
    checkpoint = env.tmp_path / "second.pt"
    checkpoint.write_bytes(b"state")
    stopped = env.service.runs.create(
        Run(job_id=second_id, config=job.config, state=RunState.STOPPED, started_at=NOW)
    )
    env.service.checkpoints.add(
        stopped.id, CheckpointRef(path=str(checkpoint), global_step=5, complete=True, created_at=NOW)
    )

    with pytest.raises(RunServiceError) as excinfo:
        env.service.continue_job(second_id)
    assert excinfo.value.code == "INVALID_CONFIG"
    assert env.service.active_run() is None

    env.service.promote_task(second_id)
    run_id = env.service.continue_job(second_id)
    assert env.service.runs.get(run_id).parent_run_id == stopped.id


def test_move_and_promote_tasks(env):
    first_id = env.service.add_task(make_config(env.tmp_path), name="first")
    second_id = env.service.add_task(make_config(env.tmp_path), name="second")

    assert [job.id for job in env.service.move_task(second_id, -1)] == [second_id, first_id]
    assert [job.id for job in env.service.promote_task(first_id)] == [first_id, second_id]
    assert env.service.first_task().id == first_id


def test_update_task_rejects_job_outside_task_list(env):
    historical_id = env.service.create_job(make_config(env.tmp_path), name="history")
    with pytest.raises(RunServiceError) as excinfo:
        env.service.update_task(historical_id, make_config(env.tmp_path), name="renamed")
    assert excinfo.value.code == "INVALID_CONFIG"


def test_task_continue_eligible_requires_stopped_latest_run_and_existing_file(env):
    task_id = env.service.add_task(make_config(env.tmp_path), name="resumable")
    assert env.service.task_continue_eligible(task_id) is False

    job = env.service.jobs.get(task_id)
    checkpoint_path = env.tmp_path / "complete.pt"
    checkpoint_path.write_bytes(b"state")
    stopped = env.service.runs.create(
        Run(
            job_id=job.id,
            config=job.config,
            state=RunState.STOPPED,
            started_at=NOW,
        )
    )
    env.service.checkpoints.add(
        stopped.id,
        CheckpointRef(path=str(checkpoint_path), global_step=10, complete=True, created_at=NOW),
    )
    assert env.service.task_continue_eligible(task_id) is True

    env.service.runs.create(
        Run(
            job_id=job.id,
            config=job.config,
            state=RunState.FAILED,
            started_at=NOW + timedelta(seconds=5),
        )
    )
    assert env.service.task_continue_eligible(task_id) is False


# --- pause / resume -------------------------------------------------------


def test_pause_resume_and_duplicate_rejection(env):
    run_id, session, _ = bring_to_running(env)
    service = env.service

    service.pause(run_id)
    assert service.runs.get(run_id).state is RunState.PAUSING
    assert session.commands[-1].name == "pause"
    with pytest.raises(RunServiceError):
        service.pause(run_id)
    assert [command.name for command in session.commands].count("pause") == 1

    emit(session, "paused", 4, run_id)
    assert service.runs.get(run_id).state is RunState.PAUSED

    service.resume(run_id)
    assert service.runs.get(run_id).state is RunState.RESUMING
    assert session.commands[-1].name == "resume"

    emit(session, "resumed", 5, run_id, {"global_step": 10})
    assert service.runs.get(run_id).state is RunState.RUNNING


def test_pause_before_running_is_rejected(env):
    service = env.service
    job_id = new_job(env)
    run_id = service.start(job_id)
    with pytest.raises(RunServiceError) as exc:
        service.pause(run_id)
    assert exc.value.code == "INVALID_STATE"


# --- stop -----------------------------------------------------------------


def test_normal_stop_saves_complete_checkpoint(env):
    run_id, session, _ = bring_to_running(env)
    service = env.service

    service.stop(run_id, "user")
    assert service.runs.get(run_id).state is RunState.STOPPING
    assert session.commands[-1].name == "stop"
    assert session.commands[-1].payload["reason"] == "user"

    emit(session, "checkpoint", 4, run_id, {"path": "C:/tmp/ckpt.pt", "global_step": 10, "complete": True})
    emit(
        session,
        "stopped",
        5,
        run_id,
        {"global_step": 10, "checkpoint_path": "C:/tmp/ckpt.pt", "reason": "user"},
    )

    run = service.runs.get(run_id)
    assert run.state is RunState.STOPPED
    assert run.exit_reason == "user"
    assert run.ended_at is not None
    checkpoint = service.checkpoints.latest_complete(run_id)
    assert checkpoint.path == "C:/tmp/ckpt.pt"
    assert env.recorder.finished == [(run_id, RunState.STOPPED)]


def test_stop_timeout_is_visible_and_force_needs_explicit_call(env, qtbot):
    run_id, session, _ = bring_to_running(env)
    service = env.service

    service.stop(run_id, "user")
    qtbot.waitSignal(service.stop_timeout, timeout=4000).wait()
    assert service.runs.get(run_id).state is RunState.STOPPING
    assert session.terminated == 0

    service.force_terminate(run_id)
    run = service.runs.get(run_id)
    assert session.terminated == 1
    assert run.state is RunState.FAILED
    assert "force" in run.exit_reason.lower()
    assert (run_id, RunState.FAILED) in env.recorder.finished


def test_stop_in_invalid_state_is_rejected(env):
    run_id, session, _ = bring_to_running(env)
    env.service.stop(run_id, "user")
    with pytest.raises(RunServiceError):
        env.service.stop(run_id, "user")


# --- terminal events ------------------------------------------------------


def test_unexpected_exit_marks_failed(env):
    run_id, session, _ = bring_to_running(env)
    session.process_exited.emit(3)

    run = env.service.runs.get(run_id)
    assert run.state is RunState.FAILED
    assert "3" in run.exit_reason
    assert (run_id, RunState.FAILED) in env.recorder.finished


def test_completed_event_marks_completed(env):
    run_id, session, _ = bring_to_running(env)
    emit(session, "completed", 4, run_id, {"global_step": 100})

    run = env.service.runs.get(run_id)
    assert run.state is RunState.COMPLETED
    assert env.recorder.finished == [(run_id, RunState.COMPLETED)]


def test_error_event_marks_failed_and_reports(env):
    run_id, session, _ = bring_to_running(env)
    emit(session, "error", 4, run_id, {"code": "TRAINING_ERROR", "message": "boom", "retryable": False, "details": {}})

    run = env.service.runs.get(run_id)
    assert run.state is RunState.FAILED
    assert "boom" in run.exit_reason
    assert env.recorder.errors[0][1] == "TRAINING_ERROR"


def test_unsupported_protocol_fails_without_configure(env):
    service = env.service
    job_id = new_job(env)
    run_id = service.start(job_id)
    session = env.factory.sessions[-1]

    emit(session, "hello", 1, None, {**DEFAULT_PAYLOADS["hello"], "protocol_versions": ["tpcp/2.0"]})

    assert service.runs.get(run_id).state is RunState.FAILED
    assert session.commands == []
    assert env.recorder.errors[0][1] == "UNSUPPORTED_VERSION"


# --- isolation / duplicates ----------------------------------------------


def test_events_from_old_run_do_not_affect_new_run(env):
    service = env.service
    old_run, old_session, job_id = bring_to_running(env)
    service.stop(old_run, "user")
    emit(old_session, "stopped", 4, old_run, {"global_step": 5, "checkpoint_path": None, "reason": "user"})
    old_session.process_exited.emit(0)

    new_run = service.start(job_id)
    new_session = env.factory.sessions[-1]
    emit(new_session, "hello", 1, None)
    emit(new_session, "ready", 2, new_run)
    emit(new_session, "started", 3, new_run, {"global_step": 0})

    emit(old_session, "metric", 5, old_run)
    emit(new_session, "metric", 4, old_run)
    assert service.metrics.count(new_run, "loss") == 0

    emit(new_session, "metric", 4, new_run)
    assert service.metrics.count(new_run, "loss") == 1
    assert service.runs.get(new_run).state is RunState.RUNNING


def test_duplicate_seq_does_not_mutate_state_or_metrics(env):
    run_id, session, _ = bring_to_running(env)
    service = env.service

    emit(session, "metric", 4, run_id)
    emit(session, "metric", 4, run_id)
    assert service.metrics.count(run_id, "loss") == 1

    service.pause(run_id)
    assert service.runs.get(run_id).state is RunState.PAUSING
    emit(session, "paused", 5, run_id)
    assert service.runs.get(run_id).state is RunState.PAUSED
    emit(session, "paused", 5, run_id)
    assert service.runs.get(run_id).state is RunState.PAUSED


def test_metric_and_progress_signals_are_forwarded(env):
    run_id, session, _ = bring_to_running(env)
    emit(session, "metric", 4, run_id, {"global_step": 7, "epoch": 1, "metrics": {"loss": 0.25}})
    emit(session, "progress", 5, run_id, {"global_step": 7, "total_steps": 100, "epoch": 1, "total_epochs": 5})

    assert env.recorder.metrics[-1] == (run_id, 7, {"loss": 0.25})
    assert env.recorder.progress[-1][1]["total_steps"] == 100


# --- resume ---------------------------------------------------------------


def test_continue_job_requires_checkpoint(env):
    job_id = new_job(env)
    with pytest.raises(RunServiceError) as exc:
        env.service.continue_job(job_id)
    assert exc.value.code == "CHECKPOINT_NOT_FOUND"


def test_continue_job_requires_existing_checkpoint_file(env):
    service = env.service
    job_id = new_job(env)
    job = service.jobs.get(job_id)
    old_run = service.runs.create(
        Run(job_id=job_id, config=job.config, state=RunState.STOPPED, started_at=NOW)
    )
    service.checkpoints.add(
        old_run.id,
        CheckpointRef(path=str(env.tmp_path / "missing.pt"), global_step=40, complete=True, created_at=NOW),
    )
    with pytest.raises(RunServiceError) as exc:
        service.continue_job(job_id)
    assert exc.value.code == "CHECKPOINT_NOT_FOUND"


def test_continue_job_creates_child_run_from_complete_checkpoint(env):
    service = env.service
    job_id = new_job(env)
    job = service.jobs.get(job_id)
    ckpt_path = env.tmp_path / "complete.pt"
    ckpt_path.write_bytes(b"checkpoint")
    old_run = service.runs.create(
        Run(job_id=job_id, config=job.config, state=RunState.STOPPED, started_at=NOW)
    )
    service.checkpoints.add(
        old_run.id, CheckpointRef(path=str(ckpt_path), global_step=40, complete=True, created_at=NOW)
    )

    new_run_id = service.continue_job(job_id)
    assert new_run_id != old_run.id
    run = service.runs.get(new_run_id)
    assert run.parent_run_id == old_run.id
    assert run.resume_from == str(ckpt_path)

    session = env.factory.sessions[-1]
    emit(session, "hello", 1, None)
    configure = session.commands[-1]
    assert configure.payload["resume_from"] == str(ckpt_path)
    assert session.commands[-1].name == "configure"

    emit(session, "ready", 2, new_run_id)
    emit(session, "started", 3, new_run_id, {"global_step": 40})
    assert service.runs.get(new_run_id).state is RunState.RUNNING


def test_continue_rejects_step_below_checkpoint(env):
    service = env.service
    job_id = new_job(env)
    job = service.jobs.get(job_id)
    ckpt_path = env.tmp_path / "complete.pt"
    ckpt_path.write_bytes(b"checkpoint")
    old_run = service.runs.create(
        Run(job_id=job_id, config=job.config, state=RunState.STOPPED, started_at=NOW)
    )
    service.checkpoints.add(
        old_run.id, CheckpointRef(path=str(ckpt_path), global_step=40, complete=True, created_at=NOW)
    )

    new_run_id = service.continue_job(job_id)
    session = env.factory.sessions[-1]
    emit(session, "hello", 1, None)
    emit(session, "ready", 2, new_run_id)
    emit(session, "started", 3, new_run_id, {"global_step": 12})

    run = service.runs.get(new_run_id)
    assert run.state is RunState.FAILED
    assert "CHECKPOINT_INVALID" in run.exit_reason or "checkpoint" in run.exit_reason.lower()
    assert any(code == "CHECKPOINT_INVALID" for _, code, _ in env.recorder.errors)


# --- protocol log ---------------------------------------------------------


def test_protocol_messages_are_logged(env):
    run_id, session, _ = bring_to_running(env)
    messages = [json.loads(text) for text in env.service.protocol.list_messages(run_id)]
    names = {message["name"] for message in messages}
    assert {"hello", "ready", "started", "configure", "start"} <= names


def test_rejected_ack_reports_error_without_state_change(env):
    run_id, session, _ = bring_to_running(env)
    env.service.pause(run_id)
    pause_command = session.commands[-1]
    emit(
        session,
        "ack",
        4,
        run_id,
        {"accepted": False, "command": "pause", "reason": "not supported"},
        reply_to=pause_command.id,
    )
    assert env.service.runs.get(run_id).state is RunState.PAUSING
    assert any("not supported" in message for _, _, message in env.recorder.errors)
