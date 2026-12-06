from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, Signal

from training_controller.domain.models import JobConfig, RunConfig, Schedule
from training_controller.domain.states import RunState
from training_controller.protocol.messages import PROTOCOL_VERSION, Event
from training_controller.services.run_service import RunService, RunServiceError
from training_controller.services.scheduler import ScheduleService, ScheduleServiceError
from training_controller.storage.database import Database

NOW = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
CST = timezone(timedelta(hours=8))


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

    @property
    def forced(self) -> bool:
        return self.terminated > 0

    def start(self, interpreter, script, cwd, env=None):
        self.started = (interpreter, script, cwd, env)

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


class FakeScheduler:
    def __init__(self):
        self.jobs: dict[str, SimpleNamespace] = {}
        self.removed: list[str] = []
        self.add_calls: list[dict] = []
        self.started = False

    def add_job(self, func, trigger, *, run_date=None, id=None, kwargs=None, replace_existing=False, name=None):
        self.add_calls.append({"run_date": run_date, "id": id, "replace_existing": replace_existing})
        self.jobs[id] = SimpleNamespace(
            id=id,
            func=func,
            kwargs=dict(kwargs or {}),
            run_date=run_date,
            trigger=trigger,
            name=name,
        )

    def remove_job(self, job_id):
        self.removed.append(job_id)
        self.jobs.pop(job_id, None)

    def get_job(self, job_id):
        return self.jobs.get(job_id)

    def get_jobs(self):
        return list(self.jobs.values())

    def start(self):
        self.started = True

    def shutdown(self, wait=False):
        self.started = False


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
def env(tmp_path, qapp):
    db = Database(tmp_path / "controller.db")
    db.initialize()
    factory = FakeFactory()
    clock = {"now": NOW}
    run_service = RunService(
        db,
        session_factory=factory,
        stop_timeout_ms=150,
        clock=lambda: clock["now"],
    )
    job_id = run_service.add_task(make_config(tmp_path), name="demo")
    fake_scheduler = FakeScheduler()
    service = ScheduleService(
        db,
        run_service,
        scheduler=fake_scheduler,
        clock=lambda: clock["now"],
    )
    changes = []
    forced = []
    timed_out = []
    service.schedule_changed.connect(lambda sid, schedule: changes.append((sid, schedule)))
    service.force_terminated.connect(lambda sid, rid: forced.append((sid, rid)))
    service.stop_timeout.connect(lambda sid, rid: timed_out.append((sid, rid)))

    yield SimpleNamespace(
        db=db,
        run_service=run_service,
        service=service,
        factory=factory,
        fake=fake_scheduler,
        clock=clock,
        job_id=job_id,
        schedules=service.schedules,
        changes=changes,
        forced=forced,
        timed_out=timed_out,
        tmp_path=tmp_path,
    )

    service.dispose()
    run_service.dispose()
    db.close()


def bring_running(env, job_id: str | None = None) -> tuple[str, str, FakeSession]:
    job_id = job_id or env.job_id
    run_id = env.run_service.start(job_id)
    session = env.factory.sessions[-1]
    emit(session, "hello", 1, None, {"protocol_versions": ["tpcp/1.0"]})
    emit(session, "ready", 2, run_id, {"parameters": {}})
    emit(session, "started", 3, run_id, {"global_step": 0})
    assert env.run_service.runs.get(run_id).state is RunState.RUNNING
    return job_id, run_id, session


def make_schedule(
    env,
    kind: str = "start",
    *,
    run_at: datetime | None = None,
    job_id: str | None = None,
    force: bool = False,
) -> Schedule:
    return Schedule(
        job_id=job_id or env.job_id,
        kind=kind,
        run_at=run_at or NOW + timedelta(hours=1),
        force_terminate_on_timeout=force,
    )


# --- creation / restore ---------------------------------------------------


def test_create_persists_utc_and_schedules_job(env):
    run_at = (NOW + timedelta(hours=2)).astimezone(CST)
    schedule = make_schedule(env, run_at=run_at)
    schedule_id = env.service.create(schedule)

    stored = env.schedules.get(schedule_id)
    assert stored is not None
    assert stored.status == "pending"
    assert stored.run_at == NOW + timedelta(hours=2)

    scheduled = env.fake.jobs[schedule_id]
    assert scheduled.run_date == NOW + timedelta(hours=2)
    assert scheduled.kwargs == {"schedule_id": schedule_id}
    assert env.changes[-1][0] == schedule_id


def test_create_past_schedule_is_missed_without_scheduler_job(env):
    schedule = make_schedule(env, run_at=NOW - timedelta(minutes=5))
    schedule_id = env.service.create(schedule)

    stored = env.schedules.get(schedule_id)
    assert stored.status == "missed"
    assert "missed" in stored.result_message
    assert stored.fired_at == NOW
    assert schedule_id not in env.fake.jobs


def test_create_rejects_unknown_job(env):
    schedule = make_schedule(env, job_id="missing-job")
    with pytest.raises(ScheduleServiceError) as excinfo:
        env.service.create(schedule)
    assert excinfo.value.code == "INVALID_CONFIG"


def test_create_rejects_known_job_outside_task_list(env):
    historical_id = env.run_service.create_job(make_config(env.tmp_path), name="history")
    with pytest.raises(ScheduleServiceError) as excinfo:
        env.service.create(make_schedule(env, job_id=historical_id))
    assert excinfo.value.code == "INVALID_CONFIG"


def test_cancel_pending_removes_job(env):
    schedule_id = env.service.create(make_schedule(env))
    env.service.cancel(schedule_id)

    stored = env.schedules.get(schedule_id)
    assert stored.status == "cancelled"
    assert "cancelled" in stored.result_message
    assert schedule_id in env.fake.removed
    assert schedule_id not in env.fake.jobs


def test_cancel_non_pending_is_rejected(env):
    schedule_id = env.service.create(make_schedule(env))
    env.schedules.update_status(schedule_id, "running")
    with pytest.raises(ScheduleServiceError) as excinfo:
        env.service.cancel(schedule_id)
    assert excinfo.value.code == "INVALID_STATE"


def test_restore_pending_restores_future_and_misses_past(env):
    past = make_schedule(env, run_at=NOW - timedelta(hours=1))
    future = make_schedule(env, run_at=NOW + timedelta(hours=1))
    env.schedules.create(past)
    env.schedules.create(future)

    restored = env.service.restore_pending()

    assert restored == [future.id]
    assert env.schedules.get(past.id).status == "missed"
    assert "missed" in env.schedules.get(past.id).result_message
    assert env.fake.jobs[future.id].run_date == future.run_at

    assert env.service.restore_pending() == [future.id]
    assert len(env.fake.jobs) == 1


# --- dispatch: start ------------------------------------------------------


def test_dispatch_start_creates_run_with_job_config(env):
    schedule_id = env.service.create(make_schedule(env))
    result = env.service.dispatch(schedule_id)

    assert result.status == "succeeded"
    assert result.fired_at == NOW
    run = env.run_service.runs.latest_by_job(env.job_id)
    assert run is not None
    assert result.result_message == f"started run {run.id}"
    assert run.config == env.run_service.jobs.get(env.job_id).config
    assert env.fake.jobs[schedule_id].run_date is not None


def test_dispatch_start_conflict_marks_skipped(env):
    bring_running(env)
    schedule_id = env.service.create(make_schedule(env))
    sessions_before = len(env.factory.sessions)

    result = env.service.dispatch(schedule_id)

    assert result.status == "skipped"
    assert "active run" in result.result_message
    assert len(env.factory.sessions) == sessions_before
    assert len(env.run_service.runs.list_by_job(env.job_id)) == 1


def test_dispatch_start_failure_marks_failed(env, monkeypatch):
    schedule_id = env.service.create(make_schedule(env))

    def boom(job_id):
        raise RunServiceError("INTERNAL_ERROR", "spawn exploded")

    monkeypatch.setattr(env.run_service, "start", boom)
    result = env.service.dispatch(schedule_id)

    assert result.status == "failed"
    assert "spawn exploded" in result.result_message


def test_dispatch_is_idempotent_after_completion(env):
    schedule_id = env.service.create(make_schedule(env))
    env.service.dispatch(schedule_id)
    runs_before = len(env.run_service.runs.list_by_job(env.job_id))

    again = env.service.dispatch(schedule_id)

    assert again.status == "succeeded"
    assert len(env.run_service.runs.list_by_job(env.job_id)) == runs_before


# --- dispatch: stop -------------------------------------------------------


def test_start_schedule_promotes_non_first_task(env):
    second_id = env.run_service.add_task(make_config(env.tmp_path), name="second")
    assert env.run_service.first_task().id == env.job_id

    schedule_id = env.service.create(make_schedule(env, job_id=second_id))
    result = env.service.dispatch(schedule_id)

    assert result.status == "succeeded"
    assert env.run_service.first_task().id == second_id
    assert env.run_service.active_run().job_id == second_id


def test_promotion_survives_start_failure(env, monkeypatch):
    second_id = env.run_service.add_task(make_config(env.tmp_path), name="second")
    schedule_id = env.service.create(make_schedule(env, job_id=second_id))
    monkeypatch.setattr(
        env.run_service,
        "start",
        lambda job_id: (_ for _ in ()).throw(RunServiceError("INTERNAL_ERROR", "boom")),
    )

    result = env.service.dispatch(schedule_id)

    assert result.status == "failed"
    assert env.run_service.first_task().id == second_id


def test_legacy_schedule_for_non_listed_job_is_skipped(env):
    historical_id = env.run_service.create_job(make_config(env.tmp_path), name="history")
    schedule = Schedule(
        job_id=historical_id,
        kind="start",
        run_at=NOW + timedelta(hours=1),
    )
    env.schedules.create(schedule)

    result = env.service.dispatch(schedule.id)

    assert result.status == "skipped"
    assert "task list" in result.result_message
    assert env.run_service.active_run() is None


def test_dispatch_stop_requests_active_run(env):
    _, run_id, session = bring_running(env)
    schedule_id = env.service.create(make_schedule(env, kind="stop"))

    result = env.service.dispatch(schedule_id)

    assert result.status == "succeeded"
    assert run_id in result.result_message
    assert env.run_service.runs.get(run_id).state is RunState.STOPPING
    assert session.commands[-1].name == "stop"
    assert session.commands[-1].payload["reason"] == "scheduled stop"


def test_dispatch_stop_without_active_run_is_skipped(env):
    _, run_id, session = bring_running(env)
    env.run_service.stop(run_id)
    emit(session, "stopped", 4, run_id, {"global_step": 0, "checkpoint_path": None, "reason": "user"})
    session.process_exited.emit(0)
    assert env.run_service.runs.get(run_id).state is RunState.STOPPED

    schedule_id = env.service.create(make_schedule(env, kind="stop"))
    result = env.service.dispatch(schedule_id)

    assert result.status == "skipped"
    assert "no active run" in result.result_message


def test_dispatch_stop_after_failed_run_reports_failed(env):
    _, run_id, session = bring_running(env)
    emit(session, "error", 4, run_id, {"code": "TRAINING_ERROR", "message": "boom", "retryable": False, "details": {}})
    session.process_exited.emit(1)
    assert env.run_service.runs.get(run_id).state is RunState.FAILED

    schedule_id = env.service.create(make_schedule(env, kind="stop"))
    result = env.service.dispatch(schedule_id)

    assert result.status == "failed"
    assert "failed" in result.result_message


def test_dispatch_stop_without_any_run_reports_failed(env):
    schedule_id = env.service.create(make_schedule(env, kind="stop"))
    result = env.service.dispatch(schedule_id)

    assert result.status == "failed"
    assert "no runs" in result.result_message


# --- trigger glue and stop timeout ----------------------------------------


def test_scheduler_trigger_dispatches_start(env, qtbot):
    schedule_id = env.service.create(make_schedule(env))
    job = env.fake.jobs[schedule_id]

    job.func(**job.kwargs)
    qtbot.wait(50)

    assert env.schedules.get(schedule_id).status == "succeeded"
    assert env.run_service.runs.latest_by_job(env.job_id) is not None


def test_scheduled_stop_timeout_without_force_waits_for_user(env, qtbot):
    _, run_id, session = bring_running(env)
    schedule_id = env.service.create(make_schedule(env, kind="stop", force=False))
    env.service.dispatch(schedule_id)

    qtbot.wait(400)

    assert session.terminated == 0
    assert env.run_service.runs.get(run_id).state is RunState.STOPPING
    stored = env.schedules.get(schedule_id)
    assert stored.status == "succeeded"
    assert "timed out" in stored.result_message
    assert env.timed_out == [(schedule_id, run_id)]
    assert env.forced == []


def test_scheduled_stop_timeout_with_force_terminates(env, qtbot):
    _, run_id, session = bring_running(env)
    schedule_id = env.service.create(make_schedule(env, kind="stop", force=True))
    env.service.dispatch(schedule_id)

    qtbot.wait(400)

    assert session.terminated == 1
    run = env.run_service.runs.get(run_id)
    assert run.state is RunState.FAILED
    assert "force terminated" in run.exit_reason
    stored = env.schedules.get(schedule_id)
    assert stored.status == "succeeded"
    assert "force terminated" in stored.result_message
    assert env.forced == [(schedule_id, run_id)]
    assert env.timed_out == []
