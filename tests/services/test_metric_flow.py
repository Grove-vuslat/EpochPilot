from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, Signal

from training_controller.domain.models import JobConfig, RunConfig
from training_controller.domain.states import RunState
from training_controller.protocol.messages import PROTOCOL_VERSION, Event
from training_controller.services.estimator import Estimate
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
        self.commands = []
        self.terminated = 0
        self.disposed = 0

    def start(self, interpreter, script, cwd, env=None):
        self.started = (interpreter, script, cwd, env)

    @property
    def forced(self) -> bool:
        return self.terminated > 0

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
            extra={"hidden": 8},
        ),
    )


def event(name: str, seq: int, run_id: str | None, payload: dict) -> Event:
    return Event(
        protocol=PROTOCOL_VERSION,
        type="event",
        id=f"evt-{seq}-{name}",
        run_id=run_id,
        seq=seq,
        timestamp=NOW,
        name=name,
        payload=payload,
    )


def emit(session: FakeSession, name: str, seq: int, run_id: str | None, payload: dict) -> None:
    session.event_received.emit(event(name, seq, run_id, payload))


@pytest.fixture
def env(tmp_path):
    db = Database(tmp_path / "controller.db")
    db.initialize()
    factory = FakeFactory()
    monotonic = {"value": 0.0}
    service = RunService(
        db,
        session_factory=factory,
        clock=lambda: NOW,
        monotonic=lambda: monotonic["value"],
    )
    estimates: list[tuple[str, Estimate | None]] = []
    metrics: list[tuple[str, int, dict]] = []
    progress: list[tuple[str, dict]] = []
    service.estimate_changed.connect(lambda run_id, value: estimates.append((run_id, value)))
    service.metric_received.connect(
        lambda run_id, step, values: metrics.append((run_id, step, dict(values)))
    )
    service.progress_received.connect(lambda run_id, payload: progress.append((run_id, dict(payload))))

    yield SimpleNamespace(
        service=service,
        factory=factory,
        db=db,
        monotonic=monotonic,
        estimates=estimates,
        metrics=metrics,
        progress=progress,
        tmp_path=tmp_path,
    )
    service.dispose()
    db.close()


def bring_to_running(env) -> tuple[str, FakeSession]:
    service = env.service
    job_id = service.create_job(make_config(env.tmp_path), name="demo")
    run_id = service.start(job_id)
    session = env.factory.sessions[-1]
    emit(session, "hello", 1, None, {"protocol_versions": ["tpcp/1.0"]})
    emit(session, "ready", 2, run_id, {"parameters": {}})
    emit(session, "started", 3, run_id, {"global_step": 0})
    assert service.runs.get(run_id).state is RunState.RUNNING
    return run_id, session


def progress(step: int, total: int | None = 100) -> dict:
    return {
        "global_step": step,
        "total_steps": total,
        "epoch": 0,
        "total_epochs": 1,
    }


def advance_progress(env, session: FakeSession, run_id: str, *, from_seq: int, steps: list[int], start_time: float, interval: float):
    env.monotonic["value"] = start_time
    for offset, step in enumerate(steps):
        env.monotonic["value"] = start_time + offset * interval
        emit(session, "progress", from_seq + offset, run_id, progress(step))


def test_metric_duplicates_are_persisted_once_and_not_reemitted(env):
    run_id, session = bring_to_running(env)
    payload = {"global_step": 7, "epoch": 0, "metrics": {"loss": 0.5}}
    emit(session, "metric", 4, run_id, payload)
    emit(session, "metric", 5, run_id, payload)

    assert env.service.metrics.count(run_id, "loss") == 1
    assert len(env.metrics) == 1
    assert env.metrics[0][:2] == (run_id, 7)


def test_metric_series_for_chart_is_ordered_by_step(env):
    run_id, session = bring_to_running(env)
    emit(session, "metric", 4, run_id, {"global_step": 3, "epoch": 0, "metrics": {"loss": 0.3}})
    emit(session, "metric", 5, run_id, {"global_step": 1, "epoch": 0, "metrics": {"loss": 0.1}})
    emit(session, "metric", 6, run_id, {"global_step": 2, "epoch": 0, "metrics": {"loss": 0.2}})

    series = env.service.metrics.series(run_id, "loss")
    assert [point.global_step for point in series] == [1, 2, 3]
    assert [point.value for point in series] == pytest.approx([0.1, 0.2, 0.3])


def test_eta_requires_five_samples_and_uses_controlled_monotonic_clock(env):
    run_id, session = bring_to_running(env)
    advance_progress(env, session, run_id, from_seq=4, steps=[0, 1, 2, 3, 4, 5], start_time=0.0, interval=0.1)

    assert len(env.estimates) == 6
    assert [value for _, value in env.estimates[:-1]] == [None] * 5
    estimate = env.estimates[-1][1]
    assert estimate is not None
    assert estimate.sample_count == 5
    assert estimate.remaining_seconds == pytest.approx(95 * 0.1)
    assert env.service.estimate(run_id) == estimate
    assert env.service.estimator.sample_count(run_id) == 5


def test_duplicate_progress_step_does_not_add_eta_sample(env):
    run_id, session = bring_to_running(env)
    advance_progress(env, session, run_id, from_seq=4, steps=[0, 1, 2], start_time=0.0, interval=0.1)

    env.monotonic["value"] = 10.0
    emit(session, "progress", 7, run_id, progress(2))
    assert env.service.estimator.sample_count(run_id) == 2
    assert len(env.progress) == 4


def test_progress_rollback_resets_eta_to_insufficient(env):
    run_id, session = bring_to_running(env)
    advance_progress(env, session, run_id, from_seq=4, steps=[0, 1, 2, 3, 4, 5], start_time=0.0, interval=0.1)
    assert env.service.estimate(run_id) is not None

    env.monotonic["value"] = 20.0
    emit(session, "progress", 10, run_id, progress(2))
    assert env.service.estimator.sample_count(run_id) == 0
    assert env.service.estimate(run_id) is None
    assert env.estimates[-1] == (run_id, None)


def test_paused_gap_is_excluded_and_resume_reestimates(env):
    run_id, session = bring_to_running(env)
    advance_progress(env, session, run_id, from_seq=4, steps=[0, 1, 2, 3, 4, 5], start_time=0.0, interval=0.1)
    first = env.service.estimate(run_id)
    assert first is not None

    env.service.pause(run_id)
    emit(session, "paused", 10, run_id, {"global_step": 5})
    assert env.service.runs.get(run_id).state is RunState.PAUSED

    env.monotonic["value"] = 100.0
    emit(session, "progress", 11, run_id, progress(6))
    assert env.service.estimator.sample_count(run_id) == 5

    env.service.resume(run_id)
    emit(session, "resumed", 12, run_id, {"global_step": 6})

    env.monotonic["value"] = 100.1
    emit(session, "progress", 13, run_id, progress(6))
    env.monotonic["value"] = 100.2
    emit(session, "progress", 14, run_id, progress(7))

    assert env.service.estimator.sample_count(run_id) == 6
    estimate = env.service.estimate(run_id)
    assert estimate is not None
    assert estimate.remaining_seconds == pytest.approx((100 - 7) * 0.1)


def test_new_run_starts_with_its_own_estimator_state(env):
    run_id, session = bring_to_running(env)
    advance_progress(env, session, run_id, from_seq=4, steps=[0, 1, 2, 3, 4, 5], start_time=0.0, interval=0.1)
    assert env.service.estimate(run_id) is not None

    emit(session, "completed", 10, run_id, {"global_step": 100})
    assert env.service.runs.get(run_id).state is RunState.COMPLETED
    session.process_exited.emit(0)

    job_id = env.service.jobs.list_all()[0].id
    second = env.service.start(job_id)
    session2 = env.factory.sessions[-1]
    emit(session2, "hello", 1, None, {"protocol_versions": ["tpcp/1.0"]})
    emit(session2, "ready", 2, second, {"parameters": {}})
    emit(session2, "started", 3, second, {"global_step": 0})

    assert env.service.estimate(second) is None
    assert env.service.estimator.sample_count(second) == 0
    assert env.service.estimator.sample_count(run_id) == 5
