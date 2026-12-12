"""End-to-end workflows using real QProcess transports, the SDK and SQLite."""

from __future__ import annotations

import math
import sys
import uuid
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from training_controller.domain.models import CheckpointRef, JobConfig, Run, RunConfig, Schedule
from training_controller.domain.states import RunState
from training_controller.process.session import ProcessSession
from training_controller.protocol.messages import (
    ERROR_HEARTBEAT_TIMEOUT,
    ERROR_PROTOCOL,
    ERROR_TRAINING_ERROR,
)
from training_controller.services.run_service import RunService
from training_controller.services.scheduler import ScheduleService
from training_controller.storage.database import Database, utc_now
from training_controller.ui.main_window import MainWindow

pytestmark = pytest.mark.e2e

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLE_SCRIPT = REPO_ROOT / "examples" / "linear_regression" / "train.py"
FAKE_SCRIPT = REPO_ROOT / "tests" / "fakes" / "training_script.py"


class FakeScheduler:
    """Records jobs without starting APScheduler threads."""

    def __init__(self) -> None:
        self.jobs: dict[str, SimpleNamespace] = {}

    def add_job(self, func, trigger, *, run_date=None, id=None, kwargs=None, replace_existing=False, name=None):
        self.jobs[id] = SimpleNamespace(func=func, kwargs=dict(kwargs or {}), run_date=run_date, trigger=trigger)

    def remove_job(self, job_id):
        self.jobs.pop(job_id, None)


def make_job(
    script: Path,
    working_dir: Path,
    *,
    env: dict[str, str] | None = None,
    max_steps: int = 60,
    step_delay: float = 0.0,
    checkpoint_every: int = 5,
) -> JobConfig:
    return JobConfig(
        interpreter=sys.executable,
        script=str(script),
        working_dir=str(working_dir),
        env=dict(env or {}),
        run=RunConfig(
            learning_rate=0.05,
            loss_function="mse",
            batch_size=8,
            epochs=1,
            max_steps=max_steps,
            seed=7,
            extra={"step_delay": step_delay, "checkpoint_every": checkpoint_every},
        ),
    )


def wait_state(qtbot, service: RunService, run_id: str, state: RunState, timeout: int = 30_000) -> None:
    qtbot.waitUntil(
        lambda: (run := service.runs.get(run_id)) is not None and run.state == state,
        timeout=timeout,
    )


def wait_active_gone(qtbot, service: RunService, timeout: int = 10_000) -> None:
    qtbot.waitUntil(lambda: service.active_run() is None, timeout=timeout)


@pytest.fixture
def env(tmp_path, qtbot):
    db = Database(tmp_path / "controller.db")
    db.initialize()
    service = RunService(db, stop_timeout_ms=3_000)
    scheduler = FakeScheduler()
    schedules = ScheduleService(db, service, scheduler=scheduler)
    yield SimpleNamespace(
        db=db,
        service=service,
        scheduler=scheduler,
        schedules=schedules,
        tmp_path=tmp_path,
    )
    schedules.dispose()
    service.dispose()
    db.close()


def test_full_training_lifecycle_with_scheduled_stop_and_resume(env, qtbot):
    errors: list[tuple[str, str, str]] = []
    env.service.error_occurred.connect(lambda rid, code, message: errors.append((rid, code, message)))

    job_id = env.service.add_task(
        make_job(EXAMPLE_SCRIPT, env.tmp_path, max_steps=60, step_delay=0.02, checkpoint_every=5),
        name="e2e linear regression",
    )
    run_id = env.service.start(job_id)
    wait_state(qtbot, env.service, run_id, RunState.RUNNING)
    qtbot.waitUntil(lambda: env.service.metrics.count(run_id) >= 6, timeout=15_000)

    first_losses = [point.value for point in env.service.metrics.series(run_id)]
    assert first_losses and all(isinstance(value, float) for value in first_losses)
    assert env.service.estimate(run_id) is not None

    env.service.pause(run_id)
    wait_state(qtbot, env.service, run_id, RunState.PAUSED)
    paused_count = env.service.metrics.count(run_id)
    qtbot.wait(150)
    assert env.service.metrics.count(run_id) == paused_count

    env.service.resume(run_id)
    wait_state(qtbot, env.service, run_id, RunState.RUNNING)
    qtbot.waitUntil(lambda: env.service.metrics.count(run_id) > paused_count, timeout=15_000)

    schedule_id = env.schedules.create(
        Schedule(job_id=job_id, kind="stop", run_at=utc_now() + timedelta(minutes=5))
    )
    job = env.scheduler.jobs[schedule_id]
    job.func(**job.kwargs)
    qtbot.waitUntil(lambda: env.schedules.schedules.get(schedule_id).status == "succeeded", timeout=15_000)
    wait_state(qtbot, env.service, run_id, RunState.STOPPED)
    wait_active_gone(qtbot, env.service)

    stopped_run = env.service.runs.get(run_id)
    assert stopped_run is not None
    assert stopped_run.exit_reason == "scheduled stop"
    checkpoint = env.service.checkpoints.latest_complete(run_id)
    assert checkpoint is not None
    assert checkpoint.global_step >= 1
    assert Path(checkpoint.path).is_file()
    stopped_metrics = env.service.metrics.count(run_id)

    resumed_run_id = env.service.continue_job(job_id)
    wait_state(qtbot, env.service, resumed_run_id, RunState.RUNNING)
    resumed_run = env.service.runs.get(resumed_run_id)
    assert resumed_run is not None
    assert resumed_run.parent_run_id == run_id
    assert resumed_run.resume_from == checkpoint.path

    wait_state(qtbot, env.service, resumed_run_id, RunState.COMPLETED, timeout=20_000)
    wait_active_gone(qtbot, env.service)

    final_series = env.service.metrics.series(resumed_run_id)
    assert final_series
    assert final_series[-1].global_step == 60
    assert math.isfinite(final_series[-1].value)
    assert env.service.metrics.count(run_id) == stopped_metrics

    protocol_log = env.service.protocol.list_messages(run_id)
    assert any('"name":"started"' in message for message in protocol_log)
    assert any('"name":"stopped"' in message for message in protocol_log)
    assert not [item for item in errors if item[1] in (ERROR_PROTOCOL, ERROR_TRAINING_ERROR)]


def test_twenty_short_cycles_leave_no_live_session(env, qtbot):
    for cycle in range(20):
        job_id = env.service.add_task(
            make_job(EXAMPLE_SCRIPT, env.tmp_path, max_steps=20, step_delay=0.01, checkpoint_every=2),
            name=f"cycle {cycle}",
        )
        env.service.promote_task(job_id)
        run_id = env.service.start(job_id)
        wait_state(qtbot, env.service, run_id, RunState.RUNNING)
        qtbot.waitUntil(lambda: env.service.metrics.count(run_id) >= 1, timeout=10_000)
        env.service.pause(run_id)
        wait_state(qtbot, env.service, run_id, RunState.PAUSED)
        env.service.resume(run_id)
        wait_state(qtbot, env.service, run_id, RunState.RUNNING)
        qtbot.waitUntil(lambda: env.service.metrics.count(run_id) >= 2, timeout=10_000)
        env.service.stop(run_id, "cycle stop")
        wait_state(qtbot, env.service, run_id, RunState.STOPPED)
        wait_active_gone(qtbot, env.service)
        checkpoint = env.service.checkpoints.latest_complete(run_id)
        assert checkpoint is not None and Path(checkpoint.path).is_file()

        resumed_run_id = env.service.continue_job(job_id)
        wait_state(qtbot, env.service, resumed_run_id, RunState.COMPLETED, timeout=30_000)
        wait_active_gone(qtbot, env.service)
        assert env.service.metrics.series(resumed_run_id)[-1].global_step == 20

    assert env.service.active_run() is None


def test_main_window_accepts_real_training_run(env, qtbot):
    window = MainWindow(env.service, env.schedules)
    qtbot.addWidget(window)
    window.show()
    window.config_panel.load_config(
        make_job(EXAMPLE_SCRIPT, env.tmp_path, max_steps=40, step_delay=0.02, checkpoint_every=5)
    )
    window.config_panel.name_edit.setText("UI acceptance")
    window.task_list.add_button.click()
    assert len(env.service.list_tasks()) == 1

    window.start_button.click()
    qtbot.waitUntil(
        lambda: (active := env.service.active_run()) is not None and active.state == RunState.RUNNING,
        timeout=15_000,
    )
    qtbot.waitUntil(lambda: len(window.chart.steps()) >= 6, timeout=15_000)
    assert window.dashboard.eta_label.text() not in ("数据不足", "已暂停")
    qtbot.waitUntil(lambda: "linear-regression" in window.log_view.toPlainText(), timeout=10_000)
    running_shot = env.tmp_path / "ui-running.png"
    assert window.grab().save(str(running_shot))

    window.pause_button.click()
    qtbot.waitUntil(lambda: env.service.active_run().state == RunState.PAUSED, timeout=10_000)
    assert "已暂停" in window.dashboard.eta_label.text()
    paused_shot = env.tmp_path / "ui-paused.png"
    assert window.grab().save(str(paused_shot))

    window.resume_button.click()
    qtbot.waitUntil(lambda: env.service.active_run().state == RunState.RUNNING, timeout=10_000)
    window.stop_button.click()
    qtbot.waitUntil(lambda: env.service.active_run() is None, timeout=15_000)
    qtbot.waitUntil(lambda: window.continue_button.isEnabled(), timeout=10_000)

    finished: list[tuple[str, RunState]] = []
    env.service.run_finished.connect(lambda run_id, state: finished.append((run_id, state)))
    window.continue_button.click()
    qtbot.waitUntil(
        lambda: any(state == RunState.COMPLETED for _, state in finished),
        timeout=20_000,
    )
    qtbot.waitUntil(lambda: env.service.active_run() is None, timeout=10_000)
    assert window.chart.steps()
    assert window.chart.steps()[-1] == 40
    final_shot = env.tmp_path / "ui-completed.png"
    assert window.grab().save(str(final_shot))
    print(f"screenshots: {running_shot}, {paused_shot}, {final_shot}")


def test_non_protocol_stdout_is_reported_diagnostically(env, qtbot):
    errors: list[tuple[str, str, str]] = []
    env.service.error_occurred.connect(lambda rid, code, message: errors.append((rid, code, message)))

    job_id = env.service.add_task(
        make_job(FAKE_SCRIPT, env.tmp_path, env={"FAKE_MODE": "garbage_stdout"}),
        name="garbage stdout",
    )
    run_id = env.service.start(job_id)
    wait_state(qtbot, env.service, run_id, RunState.RUNNING)
    qtbot.waitUntil(lambda: any(code == ERROR_PROTOCOL for _, code, _ in errors), timeout=10_000)

    env.service.stop(run_id, "test cleanup")
    wait_state(qtbot, env.service, run_id, RunState.STOPPED)
    wait_active_gone(qtbot, env.service)


def test_unresponsive_training_reports_heartbeat_timeout_without_killing(env, qtbot):
    errors: list[tuple[str, str, str]] = []
    service = RunService(
        env.db,
        stop_timeout_ms=3_000,
        session_factory=lambda run_id: ProcessSession(
            run_id, handshake_timeout_ms=5_000, heartbeat_timeout_ms=250
        ),
    )
    service.error_occurred.connect(lambda rid, code, message: errors.append((rid, code, message)))
    try:
        job_id = service.add_task(
            make_job(FAKE_SCRIPT, env.tmp_path, env={"FAKE_MODE": "silent_after_hello"}),
            name="silent training",
        )
        run_id = service.start(job_id)
        qtbot.waitUntil(
            lambda: any(code == ERROR_HEARTBEAT_TIMEOUT for _, code, _ in errors),
            timeout=10_000,
        )
        assert service.runs.get(run_id).state is RunState.CONFIGURING
        assert service.active_run() is not None
    finally:
        service.dispose()


def test_corrupt_checkpoint_fails_continuation(env, qtbot):
    errors: list[tuple[str, str, str]] = []
    env.service.error_occurred.connect(lambda rid, code, message: errors.append((rid, code, message)))

    job_id = env.service.add_task(
        make_job(EXAMPLE_SCRIPT, env.tmp_path, max_steps=20, checkpoint_every=5),
        name="corrupt checkpoint",
    )
    job = env.service.jobs.get(job_id)
    assert job is not None
    parent = Run(
        job_id=job_id,
        config=job.config,
        state=RunState.STOPPED,
        ended_at=utc_now(),
        exit_reason="user",
    )
    env.service.runs.create(parent)
    corrupt = env.tmp_path / "corrupt-checkpoint.json"
    corrupt.write_text("{not valid json", encoding="utf-8")
    env.service.checkpoints.add(
        parent.id,
        CheckpointRef(
            run_id=parent.id,
            path=str(corrupt),
            global_step=5,
            complete=True,
        ),
    )

    resumed_run_id = env.service.continue_job(job_id)
    wait_state(qtbot, env.service, resumed_run_id, RunState.FAILED)
    wait_active_gone(qtbot, env.service)

    failed = env.service.runs.get(resumed_run_id)
    assert failed is not None
    assert failed.exit_reason is not None
    assert failed.exit_reason.startswith(ERROR_TRAINING_ERROR)
    assert any(code == ERROR_TRAINING_ERROR for _, code, _ in errors)


def test_events_from_an_old_run_are_ignored(env, qtbot):
    errors: list[tuple[str, str, str]] = []
    env.service.error_occurred.connect(lambda rid, code, message: errors.append((rid, code, message)))
    old_run_id = str(uuid.uuid4())

    job_id = env.service.add_task(
        make_job(
            FAKE_SCRIPT,
            env.tmp_path,
            env={"FAKE_MODE": "spoof_run", "FAKE_SPOOF_RUN_ID": old_run_id},
        ),
        name="old run events",
    )
    run_id = env.service.start(job_id)
    wait_state(qtbot, env.service, run_id, RunState.RUNNING)
    qtbot.waitUntil(
        lambda: any(
            code == ERROR_PROTOCOL and old_run_id in message for _, code, message in errors
        ),
        timeout=10_000,
    )
    assert env.service.runs.get(run_id).state is RunState.RUNNING

    env.service.stop(run_id, "test cleanup")
    wait_state(qtbot, env.service, run_id, RunState.STOPPED)
    wait_active_gone(qtbot, env.service)
