from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QDateTime
from PySide6.QtWidgets import QDialog, QMessageBox

from training_controller.domain.models import CheckpointRef, Run, Schedule
from training_controller.domain.states import RunState
from training_controller.services.scheduler import ScheduleService
from training_controller.ui.main_window import MainWindow
from training_controller.ui.schedule_dialog import ScheduleDialog

NOW = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)


class FakeScheduler:
    def __init__(self):
        self.jobs: dict[str, SimpleNamespace] = {}

    def add_job(self, func, trigger, *, run_date=None, id=None, kwargs=None, replace_existing=False, name=None):
        self.jobs[id] = SimpleNamespace(id=id, func=func, kwargs=dict(kwargs or {}), run_date=run_date)

    def remove_job(self, job_id):
        self.jobs.pop(job_id, None)

    def get_job(self, job_id):
        return self.jobs.get(job_id)

    def start(self):
        pass

    def shutdown(self, wait=False):
        self.jobs.clear()


def make_job(ui_env, name="demo"):
    config = ui_env.make_config(ui_env.tmp_path)
    job_id = ui_env.service.add_task(config, name=name)
    return ui_env.service.jobs.get(job_id)


def set_future(dialog: ScheduleDialog, *, seconds: int = 3600, now: datetime = NOW) -> None:
    dialog.run_at_edit.setDateTime(QDateTime.fromSecsSinceEpoch(int(now.timestamp()) + seconds))


def test_dialog_defaults_show_timezone(qtbot, ui_env):
    job = make_job(ui_env)
    dialog = ScheduleDialog([job], now=NOW)
    qtbot.addWidget(dialog)

    assert dialog.job_combo.currentData() == job.id
    assert dialog.kind_combo.currentData() == "start"
    assert dialog.force_check.isEnabled() is False
    assert "UTC" in dialog.tz_label.text()


def test_start_schedule_returns_aware_utc(qtbot, ui_env):
    job = make_job(ui_env)
    dialog = ScheduleDialog([job], now=NOW)
    qtbot.addWidget(dialog)
    set_future(dialog)

    schedule = dialog.schedule()
    assert schedule.job_id == job.id
    assert schedule.kind == "start"
    assert schedule.status == "pending"
    assert schedule.run_at.tzinfo is not None
    assert schedule.run_at.utcoffset() == timedelta(0)
    assert schedule.force_terminate_on_timeout is False


def test_stop_schedule_force_flag(qtbot, ui_env):
    job = make_job(ui_env)
    dialog = ScheduleDialog([job], now=NOW)
    qtbot.addWidget(dialog)
    dialog.kind_combo.setCurrentIndex(dialog.kind_combo.findData("stop"))
    assert dialog.force_check.isEnabled() is True
    dialog.force_check.setChecked(True)
    set_future(dialog)

    schedule = dialog.schedule()
    assert schedule.kind == "stop"
    assert schedule.force_terminate_on_timeout is True


def test_past_time_is_rejected(qtbot, ui_env, monkeypatch):
    job = make_job(ui_env)
    dialog = ScheduleDialog([job], now=NOW)
    qtbot.addWidget(dialog)
    warnings = []
    monkeypatch.setattr(
        "training_controller.ui.schedule_dialog.QMessageBox.warning",
        lambda parent, title, text, *args, **kwargs: warnings.append(text),
    )
    dialog.run_at_edit.setDateTime(QDateTime.fromSecsSinceEpoch(int(NOW.timestamp()) - 3600))

    dialog.accept()

    assert warnings
    assert dialog.created_schedule is None
    assert dialog.result() != QDialog.DialogCode.Accepted


def test_force_termination_needs_confirmation(qtbot, ui_env, monkeypatch):
    job = make_job(ui_env)
    dialog = ScheduleDialog([job], now=NOW)
    qtbot.addWidget(dialog)
    dialog.kind_combo.setCurrentIndex(dialog.kind_combo.findData("stop"))
    dialog.force_check.setChecked(True)
    set_future(dialog)
    monkeypatch.setattr(
        "training_controller.ui.schedule_dialog.QMessageBox.question",
        lambda *args, **kwargs: QMessageBox.StandardButton.No,
    )
    dialog.accept()
    assert dialog.created_schedule is None
    assert dialog.result() != QDialog.DialogCode.Accepted

    monkeypatch.setattr(
        "training_controller.ui.schedule_dialog.QMessageBox.question",
        lambda *args, **kwargs: QMessageBox.StandardButton.Yes,
    )
    dialog.accept()
    assert dialog.created_schedule is not None
    assert dialog.created_schedule.force_terminate_on_timeout is True
    assert dialog.result() == QDialog.DialogCode.Accepted


def test_schedule_dialog_shows_task_order(qtbot, ui_env):
    first = make_job(ui_env, "first")
    second = make_job(ui_env, "second")
    dialog = ScheduleDialog(ui_env.service.list_tasks(), now=NOW)
    qtbot.addWidget(dialog)

    assert dialog.job_combo.count() == 2
    assert dialog.job_combo.itemText(0).startswith("#1")
    assert dialog.job_combo.itemText(1).startswith("#2")
    assert dialog.job_combo.itemData(0) == first.id
    assert dialog.job_combo.itemData(1) == second.id


def test_job_is_required(qtbot, monkeypatch):
    warnings = []
    monkeypatch.setattr(
        "training_controller.ui.schedule_dialog.QMessageBox.warning",
        lambda parent, title, text, *args, **kwargs: warnings.append(text),
    )
    dialog = ScheduleDialog([], now=NOW)
    qtbot.addWidget(dialog)
    dialog.accept()
    assert warnings
    assert dialog.created_schedule is None


# --- main window schedule/history ---------------------------------------


def make_window(qtbot, ui_env, schedule_service) -> MainWindow:
    window = MainWindow(ui_env.service, schedule_service)
    qtbot.addWidget(window)
    window.show()
    return window


def test_new_schedule_uses_task_list_only(qtbot, ui_env, monkeypatch):
    task_id = ui_env.service.add_task(ui_env.make_config(ui_env.tmp_path), name="listed")
    ui_env.service.create_job(ui_env.make_config(ui_env.tmp_path), name="history")
    schedules = ScheduleService(ui_env.db, ui_env.service, scheduler=FakeScheduler(), clock=lambda: NOW)
    window = make_window(qtbot, ui_env, schedules)
    captured: dict[str, list] = {}

    class FakeDialog:
        created_schedule = None

        def __init__(self, jobs, *, parent=None):
            captured["jobs"] = jobs

        def exec(self):
            return QDialog.DialogCode.Rejected

    monkeypatch.setattr("training_controller.ui.main_window.ScheduleDialog", FakeDialog)
    window.new_schedule_button.click()

    assert [job.id for job in captured["jobs"]] == [task_id]
    schedules.dispose()


def test_new_schedule_requires_task_list(qtbot, ui_env):
    schedules = ScheduleService(ui_env.db, ui_env.service, scheduler=FakeScheduler(), clock=lambda: NOW)
    window = make_window(qtbot, ui_env, schedules)

    window.new_schedule_button.click()

    assert "任务列表" in window.dashboard.error_label.text()
    schedules.dispose()


def test_scheduled_start_switches_view_to_new_run(qtbot, ui_env):
    job = make_job(ui_env)
    old = ui_env.service.runs.create(
        Run(job_id=job.id, config=job.config, state=RunState.STOPPED, started_at=NOW)
    )
    ui_env.service.metrics.add_many(old.id, 1, {"loss": 5.0})
    schedules = ScheduleService(ui_env.db, ui_env.service, scheduler=FakeScheduler(), clock=lambda: NOW)
    window = make_window(qtbot, ui_env, schedules)
    window.refresh_history()
    window._view_run(old.id)
    assert window._viewed_run_id == old.id

    schedule = Schedule(job_id=job.id, kind="start", run_at=NOW + timedelta(hours=1))
    schedules.create(schedule)
    schedules.dispatch(schedule.id)

    active = ui_env.service.active_run()
    assert active is not None
    assert window._viewed_run_id == active.id
    assert window.chart.steps() == []
    schedules.dispose()


def test_schedule_table_next_trigger_and_cancel(qtbot, ui_env):
    job = make_job(ui_env)
    scheduler = FakeScheduler()
    schedules = ScheduleService(ui_env.db, ui_env.service, scheduler=scheduler, clock=lambda: NOW)
    window = make_window(qtbot, ui_env, schedules)
    schedule = Schedule(job_id=job.id, kind="start", run_at=NOW + timedelta(hours=1))
    schedules.create(schedule)
    window.refresh_schedules()

    assert window.schedule_table.rowCount() == 1
    assert "下一次触发" in window.next_trigger_label.text()
    assert "无" not in window.next_trigger_label.text().replace("下一次触发", "")
    assert window.schedule_table.item(0, 2).text() == "待执行"

    window.schedule_table.selectRow(0)
    window.cancel_schedule_button.click()
    assert schedules.schedules.get(schedule.id).status == "cancelled"
    assert window.schedule_table.item(0, 2).text() == "已取消"
    assert "无" in window.next_trigger_label.text()
    schedules.dispose()


def test_missed_schedule_is_shown(qtbot, ui_env):
    job = make_job(ui_env)
    schedules = ScheduleService(ui_env.db, ui_env.service, scheduler=FakeScheduler(), clock=lambda: NOW)
    window = make_window(qtbot, ui_env, schedules)
    missed = Schedule(job_id=job.id, kind="start", run_at=NOW - timedelta(hours=1))
    schedules.create(missed)
    window.refresh_schedules()

    statuses = [window.schedule_table.item(row, 2).text() for row in range(window.schedule_table.rowCount())]
    assert "错过" in statuses
    assert "无" in window.next_trigger_label.text()
    schedules.dispose()


def test_conflict_result_is_visible(qtbot, ui_env):
    job = make_job(ui_env)
    schedules = ScheduleService(ui_env.db, ui_env.service, scheduler=FakeScheduler(), clock=lambda: NOW)
    window = make_window(qtbot, ui_env, schedules)
    run_id = ui_env.service.start(job.id)
    session = ui_env.factory.sessions[-1]
    ui_env.emit(session, "hello", 1, None)
    ui_env.emit(session, "ready", 2, run_id)
    ui_env.emit(session, "started", 3, run_id, {"global_step": 0})

    schedule = Schedule(job_id=job.id, kind="start", run_at=NOW + timedelta(hours=1))
    schedules.create(schedule)
    schedules.dispatch(schedule.id)
    window.refresh_schedules()

    statuses = [window.schedule_table.item(row, 2).text() for row in range(window.schedule_table.rowCount())]
    results = [window.schedule_table.item(row, 3).text() for row in range(window.schedule_table.rowCount())]
    assert "跳过" in statuses
    assert any("active run" in result for result in results)
    schedules.dispose()


def test_continue_follows_first_task_not_history_selection(qtbot, ui_env):
    first = make_job(ui_env, "first")
    second = make_job(ui_env, "second")
    checkpoint = ui_env.tmp_path / "complete.pt"
    checkpoint.write_bytes(b"state")

    stopped = ui_env.service.runs.create(
        Run(job_id=first.id, config=first.config, state=RunState.STOPPED, started_at=NOW)
    )
    ui_env.service.checkpoints.add(
        stopped.id, CheckpointRef(path=str(checkpoint), global_step=9, complete=True, created_at=NOW)
    )
    failed = ui_env.service.runs.create(
        Run(job_id=second.id, config=second.config, state=RunState.FAILED, started_at=NOW)
    )
    ui_env.service.checkpoints.add(
        failed.id, CheckpointRef(path=str(checkpoint), global_step=5, complete=True, created_at=NOW)
    )

    window = make_window(qtbot, ui_env, None)
    window.refresh_history()
    window.history_combo.setCurrentIndex(window.history_combo.findData(failed.id))

    assert window.continue_button.isEnabled() is True
    window.continue_button.click()
    active = ui_env.service.active_run()
    assert active is not None
    assert active.job_id == first.id
    assert active.parent_run_id == stopped.id
    assert active.resume_from == str(checkpoint)
