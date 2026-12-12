from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox

from training_controller.domain.models import CheckpointRef, Job, Run, Schedule
from training_controller.domain.states import RunState
from training_controller.services.estimator import Estimate
from training_controller.ui.dashboard import Dashboard
from training_controller.ui.main_window import MainWindow

NOW = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)


def make_window(qtbot, env) -> MainWindow:
    window = MainWindow(env.service)
    qtbot.addWidget(window)
    window.show()
    return window


def fill_panel(window: MainWindow, env) -> None:
    window.config_panel.script_edit.setText("train.py")
    window.config_panel.working_dir_edit.setText(str(env.tmp_path))
    window.config_panel.interpreter_edit.setText("python")


def add_task(window: MainWindow) -> None:
    window.task_list.add_button.click()


# --- config panel integration --------------------------------------------


def test_start_button_starts_first_task(qtbot, ui_env, monkeypatch):
    window = make_window(qtbot, ui_env)
    fill_panel(window, ui_env)
    add_task(window)

    qtbot.mouseClick(window.start_button, Qt.MouseButton.LeftButton)

    assert len(ui_env.service.list_tasks()) == 1
    active = ui_env.service.active_run()
    assert active is not None
    assert window.start_button.isEnabled() is False
    assert window.pause_button.isEnabled() is False

    run_id = active.id
    session = ui_env.factory.sessions[-1]
    ui_env.emit(session, "hello", 1, None)
    ui_env.emit(session, "ready", 2, run_id)
    ui_env.emit(session, "started", 3, run_id, {"global_step": 0})

    assert ui_env.service.runs.get(run_id).state is RunState.RUNNING
    assert window.pause_button.isEnabled() is True
    assert window.stop_button.isEnabled() is True
    assert window.start_button.isEnabled() is False
    assert window.continue_button.isEnabled() is False


def test_invalid_config_shows_warning_without_adding_task(qtbot, ui_env, monkeypatch):
    warnings = []
    monkeypatch.setattr(
        "training_controller.ui.main_window.QMessageBox.warning",
        lambda parent, title, text, *args, **kwargs: warnings.append(text),
    )
    window = make_window(qtbot, ui_env)
    window.config_panel.script_edit.setText("   ")

    add_task(window)

    assert warnings
    assert ui_env.service.jobs.list_all() == []
    assert window.dashboard.error_label.text()


# --- live dashboard -------------------------------------------------------


def test_metric_updates_chart_and_step(qtbot, ui_env):
    window = make_window(qtbot, ui_env)
    fill_panel(window, ui_env)
    add_task(window)
    window.start_button.click()
    run_id = ui_env.service.active_run().id
    session = ui_env.factory.sessions[-1]
    ui_env.emit(session, "hello", 1, None)
    ui_env.emit(session, "ready", 2, run_id)
    ui_env.emit(session, "started", 3, run_id, {"global_step": 0})

    ui_env.emit(session, "metric", 4, run_id, {"global_step": 2, "epoch": 1, "metrics": {"loss": 0.5}})
    ui_env.emit(session, "metric", 5, run_id, {"global_step": 1, "epoch": 1, "metrics": {"loss": 0.9}})
    ui_env.emit(session, "progress", 6, run_id, {"global_step": 2, "total_steps": 100, "epoch": 1, "total_epochs": 5})

    assert window.chart.steps() == [1, 2]
    assert window.chart.losses() == [0.9, 0.5]
    assert "2" in window.dashboard.step_label.text()
    assert window.dashboard.progress_bar.value() == 2


def test_switching_history_does_not_touch_active_run(qtbot, ui_env):
    window = make_window(qtbot, ui_env)
    fill_panel(window, ui_env)
    add_task(window)
    window.start_button.click()
    run_id = ui_env.service.active_run().id
    session = ui_env.factory.sessions[-1]
    ui_env.emit(session, "hello", 1, None)
    ui_env.emit(session, "ready", 2, run_id)
    ui_env.emit(session, "started", 3, run_id, {"global_step": 0})
    ui_env.emit(session, "metric", 4, run_id, {"global_step": 3, "epoch": 1, "metrics": {"loss": 0.3}})

    job_b = ui_env.service.jobs.create(Job(name="old", config=ui_env.make_config(ui_env.tmp_path)))
    old_run = ui_env.service.runs.create(
        Run(job_id=job_b.id, config=job_b.config, state=RunState.STOPPED, started_at=NOW)
    )
    ui_env.service.metrics.add_many(old_run.id, 1, {"loss": 9.0})
    window.refresh_history()
    index = window.history_combo.findData(old_run.id)
    assert index >= 0
    window.history_combo.setCurrentIndex(index)

    assert window.chart.steps() == [1]
    assert window.chart.losses() == [9.0]
    assert ui_env.service.active_run().id == run_id
    assert ui_env.service.runs.get(run_id).state is RunState.RUNNING

    ui_env.emit(session, "metric", 5, run_id, {"global_step": 4, "epoch": 1, "metrics": {"loss": 0.2}})
    assert window.chart.steps() == [1]
    assert window.chart.losses() == [9.0]

    active_index = window.history_combo.findData(run_id)
    assert active_index >= 0
    window.history_combo.setCurrentIndex(active_index)
    assert window.chart.steps() == [3, 4]


def test_start_targets_first_task_not_selected_task(qtbot, ui_env):
    window = make_window(qtbot, ui_env)
    fill_panel(window, ui_env)
    add_task(window)
    first_id = ui_env.service.first_task().id

    window.config_panel.name_edit.setText("second")
    window.config_panel.learning_rate_spin.setValue(0.02)
    add_task(window)
    second_id = ui_env.service.list_tasks()[1].id
    window.task_list.select_task(second_id)
    window.config_panel.learning_rate_spin.setValue(0.99)

    window.start_button.click()

    active = ui_env.service.active_run()
    assert active is not None
    assert active.job_id == first_id
    assert active.job_id != second_id
    assert active.config.run.learning_rate == 0.01
    assert "#1" in window.dashboard.target_label.text()


def test_history_selection_does_not_change_continue_target(qtbot, ui_env):
    first_id = ui_env.service.add_task(ui_env.make_config(ui_env.tmp_path), name="first")
    second_id = ui_env.service.add_task(ui_env.make_config(ui_env.tmp_path), name="second")
    checkpoint = ui_env.tmp_path / "first.pt"
    checkpoint.write_bytes(b"state")
    stopped = ui_env.service.runs.create(
        Run(
            job_id=first_id,
            config=ui_env.service.jobs.get(first_id).config,
            state=RunState.STOPPED,
            started_at=NOW,
        )
    )
    ui_env.service.checkpoints.add(
        stopped.id,
        CheckpointRef(path=str(checkpoint), global_step=3, complete=True, created_at=NOW),
    )
    other = ui_env.service.runs.create(
        Run(
            job_id=second_id,
            config=ui_env.service.jobs.get(second_id).config,
            state=RunState.FAILED,
            started_at=NOW,
        )
    )
    window = make_window(qtbot, ui_env)
    window.refresh_history()
    window.history_combo.setCurrentIndex(window.history_combo.findData(other.id))

    assert window.continue_button.isEnabled()
    window.continue_button.click()
    assert ui_env.service.active_run().job_id == first_id


def test_empty_task_list_disables_controls_until_a_task_is_added(qtbot, ui_env):
    window = make_window(qtbot, ui_env)

    assert not window.start_button.isEnabled()
    assert not window.continue_button.isEnabled()
    assert not window.pause_button.isEnabled()
    assert not window.resume_button.isEnabled()
    assert not window.stop_button.isEnabled()
    assert window.task_list.add_button.isEnabled()

    fill_panel(window, ui_env)
    add_task(window)

    assert ui_env.service.active_run() is None
    assert window.start_button.isEnabled()
    assert window.task_list.table.rowCount() == 1


def test_delete_task_with_pending_schedule_reports_error_and_keeps_list(
    qtbot, ui_env, monkeypatch
):
    task_id = ui_env.service.add_task(ui_env.make_config(ui_env.tmp_path), name="scheduled")
    ui_env.service.schedules.create(
        Schedule(job_id=task_id, kind="start", run_at=NOW + timedelta(hours=1))
    )
    window = make_window(qtbot, ui_env)
    window.task_list.select_task(task_id)
    monkeypatch.setattr(
        "training_controller.ui.main_window.QMessageBox.question",
        lambda *args, **kwargs: QMessageBox.StandardButton.Yes,
    )

    window.task_list.delete_button.click()

    assert "cancel pending schedules" in window.dashboard.error_label.text()
    assert [task.id for task in ui_env.service.list_tasks()] == [task_id]


def test_dashboard_eta_states(qtbot):
    dashboard = Dashboard()
    qtbot.addWidget(dashboard)

    dashboard.set_estimate(None)
    assert "数据不足" in dashboard.eta_label.text()

    dashboard.set_estimate(Estimate(remaining_seconds=90.0, eta=datetime.now(timezone.utc), sample_count=6))
    assert "剩余" in dashboard.eta_label.text()
    assert "1分30秒" in dashboard.eta_label.text() or "1 分 30 秒" in dashboard.eta_label.text()

    dashboard.set_estimate(
        Estimate(remaining_seconds=90.0, eta=datetime.now(timezone.utc), sample_count=6), paused=True
    )
    assert "已暂停" in dashboard.eta_label.text()


def test_dashboard_buttons_follow_state(qtbot):
    dashboard = Dashboard()
    qtbot.addWidget(dashboard)

    dashboard.set_state(None, has_config=True, can_continue=True)
    assert dashboard.start_button.isEnabled()
    assert dashboard.continue_button.isEnabled()
    assert not dashboard.pause_button.isEnabled()
    assert not dashboard.stop_button.isEnabled()

    dashboard.set_state(RunState.RUNNING, has_config=True, can_continue=False)
    assert not dashboard.start_button.isEnabled()
    assert dashboard.pause_button.isEnabled()
    assert dashboard.stop_button.isEnabled()
    assert not dashboard.resume_button.isEnabled()

    dashboard.set_state(RunState.PAUSED, has_config=True, can_continue=False)
    assert dashboard.resume_button.isEnabled()
    assert not dashboard.pause_button.isEnabled()
    assert dashboard.stop_button.isEnabled()

    dashboard.set_state(RunState.STOPPING, has_config=True, can_continue=False)
    assert not dashboard.pause_button.isEnabled()
    assert not dashboard.stop_button.isEnabled()
    assert not dashboard.force_button.isVisible()

    dashboard.set_state(RunState.FAILED, has_config=True, can_continue=False)
    assert dashboard.start_button.isEnabled()
    assert not dashboard.continue_button.isEnabled()

    dashboard.set_state(
        RunState.STOPPED,
        has_config=True,
        can_continue=True,
        session_active=True,
    )
    assert not dashboard.start_button.isEnabled()
    assert not dashboard.continue_button.isEnabled()


def test_error_log_and_unresponsive_hint(qtbot, ui_env):
    window = make_window(qtbot, ui_env)
    fill_panel(window, ui_env)
    add_task(window)
    window.start_button.click()
    run_id = ui_env.service.active_run().id

    ui_env.service.log_received.emit(run_id, "first log line\n")
    ui_env.service.log_received.emit(run_id, "second log line\n")
    assert "first log line" in window.log_view.toPlainText()
    assert "second log line" in window.log_view.toPlainText()
    assert window.log_view.maximumBlockCount() == 5000

    ui_env.service.error_occurred.emit(run_id, "HEARTBEAT_TIMEOUT", "no heartbeat within 15000 ms")
    assert not window.dashboard.unresponsive_label.isHidden()
    assert "无响应" in window.dashboard.unresponsive_label.text()

    ui_env.service.error_occurred.emit(run_id, "TRAINING_ERROR", "loss became nan")
    assert "loss became nan" in window.dashboard.error_label.text()
    assert "TRAINING_ERROR" in window.log_view.toPlainText()


def test_stop_timeout_reveals_force_and_requires_confirmation(qtbot, ui_env, monkeypatch):
    window = make_window(qtbot, ui_env)
    fill_panel(window, ui_env)
    add_task(window)
    window.start_button.click()
    run_id = ui_env.service.active_run().id
    session = ui_env.factory.sessions[-1]
    ui_env.emit(session, "hello", 1, None)
    ui_env.emit(session, "ready", 2, run_id)
    ui_env.emit(session, "started", 3, run_id, {"global_step": 0})
    ui_env.service.stop(run_id, "user")
    ui_env.service.stop_timeout.emit(run_id)

    assert not window.dashboard.force_button.isHidden()

    monkeypatch.setattr(
        "training_controller.ui.main_window.QMessageBox.question",
        lambda *args, **kwargs: QMessageBox.StandardButton.No,
    )
    window.force_button.click()
    assert session.terminated == 0

    monkeypatch.setattr(
        "training_controller.ui.main_window.QMessageBox.question",
        lambda *args, **kwargs: QMessageBox.StandardButton.Yes,
    )
    window.force_button.click()
    assert session.terminated == 1
    assert ui_env.service.runs.get(run_id).state is RunState.FAILED


# --- update banner --------------------------------------------------------


class _FakeUpdateService:
    def __init__(self, info) -> None:
        self.info = info
        self.calls = 0

    def check(self):
        self.calls += 1
        return self.info


def test_update_banner_shows_new_version_without_touching_controls(qtbot, ui_env):
    from training_controller.services.update_service import UpdateInfo

    info = UpdateInfo(current="1.1.0", latest="1.2.0", url="https://example/r")
    window = MainWindow(ui_env.service, update_service=_FakeUpdateService(info))
    qtbot.addWidget(window)
    window.show()

    controls = (
        "start_button",
        "continue_button",
        "pause_button",
        "resume_button",
        "stop_button",
        "force_button",
    )
    before = {name: getattr(window, name).isEnabled() for name in controls}

    window.update_checked.emit(None)
    assert window.update_banner.isHidden() is True

    window.update_checked.emit(info)
    assert "1.2.0" in window.update_banner.label.text()
    assert window.update_banner.isHidden() is False

    after = {name: getattr(window, name).isEnabled() for name in controls}
    assert after == before
