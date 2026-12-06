from __future__ import annotations

import json
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from training_controller.domain.models import (
    CheckpointRef,
    Job,
    JobConfig,
    MetricPoint,
    Run,
    RunConfig,
    Schedule,
)
from training_controller.domain.states import RunState
from training_controller.storage.database import SCHEMA_VERSION, Database
from training_controller.storage.repositories import (
    CheckpointRepository,
    JobRepository,
    MetricRepository,
    ProtocolLogRepository,
    RunRepository,
    ScheduleRepository,
    TaskRepository,
)

NOW = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "controller.db")
    database.initialize()
    yield database
    database.close()


@pytest.fixture
def repos(db):
    return SimpleNamespace(
        jobs=JobRepository(db),
        runs=RunRepository(db),
        metrics=MetricRepository(db),
        checkpoints=CheckpointRepository(db),
        schedules=ScheduleRepository(db),
        protocol=ProtocolLogRepository(db),
        tasks=TaskRepository(db),
    )


def make_job(name: str = "demo", learning_rate: float = 0.01) -> Job:
    return Job(
        name=name,
        config=JobConfig(
            interpreter=sys.executable,
            script="train.py",
            working_dir="C:/work",
            env={"EXTRA_ENV": "1"},
            run=RunConfig(
                learning_rate=learning_rate,
                loss_function="mse",
                batch_size=4,
                epochs=3,
                max_steps=100,
                seed=11,
                extra={"hidden": 8},
            ),
        ),
    )


def make_run(job: Job, *, parent: Run | None = None, started_at: datetime = NOW, state=RunState.CONNECTING) -> Run:
    return Run(
        job_id=job.id,
        parent_run_id=parent.id if parent else None,
        config=job.config,
        state=state,
        started_at=started_at,
    )


# --- database -------------------------------------------------------------


def test_initialize_is_idempotent_and_sets_schema_version(db):
    db.initialize()
    assert db.schema_version == SCHEMA_VERSION


def test_data_survives_reopen(tmp_path):
    path = tmp_path / "persistent.db"
    first = Database(path)
    first.initialize()
    job = JobRepository(first).create(make_job())
    first.close()

    second = Database(path)
    second.initialize()
    loaded = JobRepository(second).get(job.id)
    second.close()

    assert loaded is not None
    assert loaded.name == "demo"
    assert loaded.config.run.extra == {"hidden": 8}


def test_initialize_migrates_v1_database_without_importing_jobs(tmp_path):
    path = tmp_path / "v1.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE jobs (id TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '',"
        " config_json TEXT NOT NULL, created_at TEXT NOT NULL);"
        "PRAGMA user_version = 1;"
    )
    conn.close()

    upgraded = Database(path)
    upgraded.initialize()
    job = JobRepository(upgraded).create(make_job("legacy"))
    assert upgraded.schema_version == 2
    assert TaskRepository(upgraded).list_all() == []
    assert TaskRepository(upgraded).get(job.id) is None
    upgraded.close()


# --- jobs -----------------------------------------------------------------


def test_job_config_round_trip(repos):
    job = repos.jobs.create(make_job())
    loaded = repos.jobs.get(job.id)
    assert loaded == job
    assert repos.jobs.list_all() == [job]
    assert repos.jobs.get("missing") is None


# --- runs -----------------------------------------------------------------


def test_run_parent_relationship_and_listing(repos):
    job = repos.jobs.create(make_job())
    parent = repos.runs.create(make_run(job, started_at=NOW))
    child = repos.runs.create(make_run(job, parent=parent, started_at=NOW + timedelta(seconds=5)))

    loaded = repos.runs.get(child.id)
    assert loaded.parent_run_id == parent.id
    assert loaded.config == job.config
    assert loaded.started_at == NOW + timedelta(seconds=5)
    assert [run.id for run in repos.runs.list_by_job(job.id)] == [child.id, parent.id]
    assert repos.runs.latest_by_job(job.id).id == child.id


def test_state_history_records_each_update(repos):
    job = repos.jobs.create(make_job())
    run = repos.runs.create(make_run(job))
    repos.runs.update_state(run.id, RunState.READY)
    updated = repos.runs.update_state(run.id, RunState.RUNNING)

    assert updated.state is RunState.RUNNING
    assert [state for state, _ in repos.runs.state_history(run.id)] == [
        RunState.CONNECTING,
        RunState.READY,
        RunState.RUNNING,
    ]


def test_update_state_rejects_unknown_run(repos):
    with pytest.raises(KeyError):
        repos.runs.update_state("missing", RunState.RUNNING)


def test_save_state_with_checkpoint_in_one_transaction(repos):
    job = repos.jobs.create(make_job())
    run = repos.runs.create(make_run(job))
    checkpoint = CheckpointRef(path="C:/ckpt/run.pt", global_step=50, complete=True, created_at=NOW)

    updated = repos.runs.save_state_with_checkpoint(
        run.id,
        RunState.STOPPED,
        checkpoint,
        exit_reason="user stop",
        ended_at=NOW + timedelta(minutes=1),
    )

    assert updated.state is RunState.STOPPED
    assert updated.exit_reason == "user stop"
    assert updated.ended_at == NOW + timedelta(minutes=1)
    saved = repos.checkpoints.latest_complete(run.id)
    assert saved is not None
    assert saved.path == "C:/ckpt/run.pt"
    assert saved.run_id == run.id
    assert repos.runs.state_history(run.id)[-1][0] is RunState.STOPPED


def test_active_run_tracks_non_terminal_only(repos):
    job = repos.jobs.create(make_job())
    running = repos.runs.create(make_run(job, started_at=NOW, state=RunState.RUNNING))
    repos.runs.create(make_run(job, started_at=NOW + timedelta(seconds=1), state=RunState.STOPPED))
    assert repos.runs.active().id == running.id

    repos.runs.update_state(running.id, RunState.FAILED)
    assert repos.runs.active() is None


def test_updating_one_run_does_not_touch_another(repos):
    job = repos.jobs.create(make_job())
    first = repos.runs.create(make_run(job, state=RunState.RUNNING))
    second = repos.runs.create(make_run(job, state=RunState.RUNNING))

    repos.runs.update_state(first.id, RunState.FAILED, exit_reason="crash")

    assert repos.runs.get(second.id).state is RunState.RUNNING
    assert repos.runs.get(second.id).exit_reason is None


# --- metrics --------------------------------------------------------------


def test_metrics_series_ordered_and_deduped(repos):
    job = repos.jobs.create(make_job())
    run = repos.runs.create(make_run(job))
    repos.metrics.add_many(run.id, 2, {"loss": 0.2}, epoch=0)
    repos.metrics.add_many(run.id, 1, {"loss": 0.1}, epoch=0)
    repos.metrics.add_many(run.id, 1, {"loss": 999.0}, epoch=0)

    series = repos.metrics.series(run.id, "loss")
    assert [(point.global_step, point.value) for point in series] == [(1, 0.1), (2, 0.2)]
    assert repos.metrics.count(run.id, "loss") == 2


def test_task_list_preserves_order_and_updates_job(repos):
    first = repos.tasks.create(make_job("first", 0.01))
    second = repos.tasks.create(make_job("second", 0.02))
    assert [job.id for job in repos.tasks.list_all()] == [first.id, second.id]

    updated = repos.tasks.update(
        second.id,
        name="second-updated",
        config=make_job("ignored", 0.03).config,
    )
    assert updated.name == "second-updated"
    assert updated.config.run.learning_rate == 0.03
    assert [job.id for job in repos.tasks.list_all()] == [first.id, second.id]


def test_task_list_move_and_promote(repos):
    first = repos.tasks.create(make_job("first"))
    second = repos.tasks.create(make_job("second"))
    third = repos.tasks.create(make_job("third"))

    assert [job.id for job in repos.tasks.move(second.id, -1)] == [second.id, first.id, third.id]
    assert [job.id for job in repos.tasks.move(second.id, 1)] == [first.id, second.id, third.id]
    assert [job.id for job in repos.tasks.promote(third.id)] == [third.id, first.id, second.id]


def test_task_list_remove_keeps_job_and_history(repos):
    job = repos.tasks.create(make_job("kept"))
    run = repos.runs.create(make_run(job))
    repos.metrics.add_many(run.id, 1, {"loss": 1.0})

    repos.tasks.remove(job.id)

    assert repos.tasks.list_all() == []
    assert repos.jobs.get(job.id) is not None
    assert repos.runs.get(run.id) is not None
    assert repos.metrics.count(run.id) == 1


def test_task_list_detects_pending_schedule(repos):
    job = repos.tasks.create(make_job("scheduled"))
    assert repos.tasks.has_pending_schedule(job.id) is False
    repos.schedules.create(
        Schedule(job_id=job.id, kind="start", run_at=NOW + timedelta(hours=1))
    )
    assert repos.tasks.has_pending_schedule(job.id) is True


def test_metrics_are_scoped_by_run(repos):
    job = repos.jobs.create(make_job())
    old_run = repos.runs.create(make_run(job, started_at=NOW))
    new_run = repos.runs.create(make_run(job, started_at=NOW + timedelta(seconds=1)))
    repos.metrics.add_many(old_run.id, 5, {"loss": 0.9})
    repos.metrics.add_many(new_run.id, 5, {"loss": 0.1})

    assert repos.metrics.latest(old_run.id, "loss").value == 0.9
    assert repos.metrics.latest(new_run.id, "loss").value == 0.1
    assert repos.metrics.series(new_run.id, "loss")[0].value == 0.1


def test_metric_names_and_latest(repos):
    job = repos.jobs.create(make_job())
    run = repos.runs.create(make_run(job))
    repos.metrics.add_many(run.id, 1, {"loss": 1.0, "val_loss": 1.2}, epoch=0)
    repos.metrics.add_many(run.id, 2, {"loss": 0.8, "val_loss": 1.1}, epoch=0)

    assert repos.metrics.metric_names(run.id) == ["loss", "val_loss"]
    latest = repos.metrics.latest(run.id, "val_loss")
    assert latest.global_step == 2
    assert latest.value == pytest.approx(1.1)
    assert isinstance(latest, MetricPoint)


def test_metrics_require_existing_run(repos):
    with pytest.raises(sqlite3.IntegrityError):
        repos.metrics.add_many("missing-run", 1, {"loss": 0.5})


# --- checkpoints ----------------------------------------------------------


def test_checkpoint_upsert_and_latest_complete(repos):
    job = repos.jobs.create(make_job())
    run = repos.runs.create(make_run(job))
    repos.checkpoints.add(run.id, CheckpointRef(path="C:/ckpt/a.pt", global_step=30, complete=False, created_at=NOW))
    repos.checkpoints.add(run.id, CheckpointRef(path="C:/ckpt/b.pt", global_step=10, complete=True, created_at=NOW))
    repos.checkpoints.add(run.id, CheckpointRef(path="C:/ckpt/c.pt", global_step=20, complete=True, created_at=NOW + timedelta(seconds=1)))

    latest = repos.checkpoints.latest_complete(run.id)
    assert latest is not None
    assert latest.path == "C:/ckpt/c.pt"
    assert latest.global_step == 20

    repos.checkpoints.add(run.id, CheckpointRef(path="C:/ckpt/c.pt", global_step=20, complete=False, created_at=NOW))
    latest = repos.checkpoints.latest_complete(run.id)
    assert latest.path == "C:/ckpt/b.pt"
    assert len(repos.checkpoints.list_for_run(run.id)) == 3


def test_latest_complete_checkpoint_is_scoped_to_job_and_uses_newest_run(repos):
    job = repos.jobs.create(make_job())
    older = repos.runs.create(make_run(job, started_at=NOW))
    newer = repos.runs.create(make_run(job, started_at=NOW + timedelta(seconds=10)))
    repos.checkpoints.add(older.id, CheckpointRef(path="C:/ckpt/old.pt", global_step=100, complete=True, created_at=NOW))
    repos.checkpoints.add(newer.id, CheckpointRef(path="C:/ckpt/new.pt", global_step=40, complete=True, created_at=NOW + timedelta(seconds=10)))

    latest = repos.checkpoints.latest_complete_for_job(job.id)
    assert latest.path == "C:/ckpt/new.pt"
    assert latest.run_id == newer.id


def test_checkpoint_requires_existing_run(repos):
    with pytest.raises(sqlite3.IntegrityError):
        repos.checkpoints.add("missing-run", CheckpointRef(path="C:/x.pt", global_step=1))


# --- schedules ------------------------------------------------------------


def test_schedule_pending_restore_and_status_updates(repos):
    job = repos.jobs.create(make_job())
    later = repos.schedules.create(
        Schedule(
            job_id=job.id,
            kind="start",
            run_at=NOW + timedelta(minutes=10),
            created_at=NOW,
            force_terminate_on_timeout=True,
        )
    )
    sooner = repos.schedules.create(Schedule(job_id=job.id, kind="stop", run_at=NOW + timedelta(minutes=5), created_at=NOW))
    repos.schedules.create(
        Schedule(job_id=job.id, kind="start", run_at=NOW - timedelta(minutes=5), status="succeeded", created_at=NOW)
    )

    assert [schedule.id for schedule in repos.schedules.list_pending()] == [sooner.id, later.id]

    updated = repos.schedules.update_status(
        sooner.id,
        "missed",
        result_message="app was closed",
        fired_at=NOW + timedelta(minutes=6),
    )
    assert updated.status == "missed"
    assert updated.result_message == "app was closed"
    assert updated.fired_at == NOW + timedelta(minutes=6)
    assert later.force_terminate_on_timeout is True
    assert [schedule.id for schedule in repos.schedules.list_pending()] == [later.id]
    assert len(repos.schedules.list_all()) == 3


def test_schedule_update_rejects_unknown_id(repos):
    with pytest.raises(KeyError):
        repos.schedules.update_status("missing", "cancelled")


# --- protocol log ---------------------------------------------------------


def test_protocol_log_is_unique_per_run_direction_seq(repos):
    job = repos.jobs.create(make_job())
    run = repos.runs.create(make_run(job))
    assert repos.protocol.append(run.id, "in", 1, {"name": "hello"}) is True
    assert repos.protocol.append(run.id, "in", 1, {"name": "duplicate"}) is False
    assert repos.protocol.append(run.id, "out", 1, {"name": "configure"}) is True

    messages = [json.loads(text) for text in repos.protocol.list_messages(run.id)]
    assert messages == [{"name": "hello"}, {"name": "configure"}]


def test_protocol_log_is_scoped_by_run(repos):
    job = repos.jobs.create(make_job())
    old_run = repos.runs.create(make_run(job))
    new_run = repos.runs.create(make_run(job))
    repos.protocol.append(old_run.id, "in", 1, {"name": "old"})
    repos.protocol.append(new_run.id, "in", 1, {"name": "new"})

    assert [json.loads(text) for text in repos.protocol.list_messages(old_run.id)] == [{"name": "old"}]
    assert [json.loads(text) for text in repos.protocol.list_messages(new_run.id)] == [{"name": "new"}]


# --- timezones ------------------------------------------------------------


def test_timestamps_round_trip_as_utc(repos):
    job = repos.jobs.create(make_job())
    plus_eight = timezone(timedelta(hours=8))
    run = repos.runs.create(make_run(job, started_at=datetime(2026, 12, 5, 18, 0, tzinfo=plus_eight)))
    loaded = repos.runs.get(run.id)
    assert loaded.started_at == NOW
    assert loaded.started_at.tzinfo == timezone.utc

    schedule = repos.schedules.create(
        Schedule(job_id=job.id, kind="start", run_at=datetime(2026, 12, 5, 18, 30, tzinfo=plus_eight))
    )
    assert repos.schedules.get(schedule.id).run_at == NOW + timedelta(minutes=30)
