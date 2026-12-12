"""Single-window desktop shell: configuration, dashboard, history and logs."""

from __future__ import annotations

import threading

from PySide6.QtCore import QUrl, Qt, Signal
from PySide6.QtGui import QDesktopServices, QTextCursor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from training_controller.domain.models import Run
from training_controller.domain.states import RunState
from training_controller.protocol.messages import ERROR_HEARTBEAT_TIMEOUT
from training_controller.services.run_service import RunService, RunServiceError
from training_controller.services.scheduler import ScheduleService, ScheduleServiceError
from training_controller.services.update_service import UpdateInfo, UpdateService
from training_controller.ui.config_panel import ConfigPanel
from training_controller.ui.dashboard import STATE_TEXT, Dashboard
from training_controller.ui.schedule_dialog import ScheduleDialog
from training_controller.ui.task_list import TaskListWidget
from training_controller.ui.update_banner import UpdateBanner

LOG_MAX_BLOCKS = 5000

SCHEDULE_STATUS_TEXT = {
    "pending": "待执行",
    "running": "执行中",
    "succeeded": "成功",
    "skipped": "跳过",
    "failed": "失败",
    "missed": "错过",
    "cancelled": "已取消",
}
SCHEDULE_KIND_TEXT = {"start": "开始", "stop": "停止"}


class MainWindow(QMainWindow):
    update_checked = Signal(object)

    def __init__(
        self,
        run_service: RunService,
        schedule_service: ScheduleService | None = None,
        parent: QWidget | None = None,
        *,
        update_service: UpdateService | None = None,
    ) -> None:
        super().__init__(parent)
        self.run_service = run_service
        self.schedule_service = schedule_service
        self.update_service = update_service
        self.setWindowTitle("Training Process Controller")
        self.resize(1200, 820)

        self.config_panel = ConfigPanel()
        self.task_list = TaskListWidget()
        self.dashboard = Dashboard()
        self.chart = self.dashboard.chart
        self.start_button = self.dashboard.start_button
        self.continue_button = self.dashboard.continue_button
        self.pause_button = self.dashboard.pause_button
        self.resume_button = self.dashboard.resume_button
        self.stop_button = self.dashboard.stop_button
        self.force_button = self.dashboard.force_button

        self.history_combo = QComboBox()
        self.history_combo.setMinimumWidth(260)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(LOG_MAX_BLOCKS)
        self.log_view.setPlaceholderText("训练日志（stderr）")

        self._viewed_run_id: str | None = None
        self._total_steps: int | None = None
        self._total_epochs: int | None = None
        self._last_epoch: int | None = None
        self._refreshing_history = False
        self._loading_form = False
        self._form_dirty = False
        self._wire_form_dirty_tracking()

        right = QWidget()
        right_layout = QVBoxLayout(right)

        history_row = QHBoxLayout()
        history_row.addWidget(QLabel("历史运行"))
        history_row.addWidget(self.history_combo)
        history_row.addStretch(1)
        right_layout.addLayout(history_row)
        right_layout.addWidget(self.dashboard, 3)
        if schedule_service is not None:
            right_layout.addWidget(self._build_schedule_box(), 2)

        log_box = QGroupBox("原始日志")
        log_layout = QVBoxLayout(log_box)
        log_layout.addWidget(self.log_view)
        right_layout.addWidget(log_box, 1)

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.addWidget(self.config_panel, 3)
        left_layout.addWidget(self.task_list, 2)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setSizes([360, 900])

        self.update_banner = UpdateBanner()
        central = QWidget()
        central_layout = QVBoxLayout(central)
        central_layout.setContentsMargins(0, 0, 0, 0)
        central_layout.addWidget(self.update_banner)
        central_layout.addWidget(splitter, 1)
        self.setCentralWidget(central)

        self.update_checked.connect(self._on_update_checked)
        self.update_banner.open_requested.connect(self._open_update_url)

        self.dashboard.start_requested.connect(self._on_start)
        self.dashboard.continue_requested.connect(self._on_continue)
        self.dashboard.pause_requested.connect(self._on_pause)
        self.dashboard.resume_requested.connect(self._on_resume)
        self.dashboard.stop_requested.connect(self._on_stop)
        self.dashboard.force_requested.connect(self._on_force)
        self.history_combo.currentIndexChanged.connect(self._on_history_selected)
        self.task_list.add_requested.connect(self._on_add_task)
        self.task_list.load_requested.connect(self._on_load_task)
        self.task_list.update_requested.connect(self._on_update_task)
        self.task_list.delete_requested.connect(self._on_delete_task)
        self.task_list.move_requested.connect(self._on_move_task)

        self.run_service.run_state_changed.connect(self._on_state_changed)
        self.run_service.run_finished.connect(self._on_run_finished)
        self.run_service.metric_received.connect(self._on_metric)
        self.run_service.progress_received.connect(self._on_progress)
        self.run_service.estimate_changed.connect(self._on_estimate)
        self.run_service.checkpoint_changed.connect(self._on_checkpoint)
        self.run_service.error_occurred.connect(self._on_error)
        self.run_service.log_received.connect(self._on_log)
        self.run_service.stop_timeout.connect(self._on_stop_timeout)
        self.run_service.run_session_closed.connect(self._on_session_closed)
        if self.schedule_service is not None:
            self.schedule_service.schedule_changed.connect(self._on_schedule_changed)

        self.refresh_tasks()
        self.refresh_history()
        self.refresh_schedules()
        self._refresh_dashboard()
        self.dashboard.set_estimate(None)

    # --- update check -----------------------------------------------------

    def start_update_check(self) -> None:
        if self.update_service is None:
            return
        threading.Thread(target=self._check_for_updates, daemon=True).start()

    def _check_for_updates(self) -> None:
        self.update_checked.emit(self.update_service.check())

    def _on_update_checked(self, info: UpdateInfo | None) -> None:
        if info is not None:
            self.update_banner.show_update(info)

    def _open_update_url(self, url: str) -> None:
        if url:
            QDesktopServices.openUrl(QUrl(url))

    # --- user intents -----------------------------------------------------

    def _on_start(self) -> None:
        task = self.run_service.first_task()
        if task is None:
            self._show_error("任务列表为空，请先将当前配置添加为任务", modal=True)
            return
        try:
            run_id = self.run_service.start(task.id)
        except RunServiceError as exc:
            self._show_error(str(exc), modal=True)
            return
        self._begin_view(run_id)

    def _on_continue(self) -> None:
        task = self.run_service.first_task()
        if task is None or not self.run_service.task_continue_eligible(task.id):
            self._show_error("当前控制任务没有可用的完整检查点，或训练仍在进行")
            return
        try:
            run_id = self.run_service.continue_job(task.id)
        except RunServiceError as exc:
            self._show_error(str(exc))
            return
        self._begin_view(run_id)

    def _on_pause(self) -> None:
        self._control(lambda run_id: self.run_service.pause(run_id))

    def _on_resume(self) -> None:
        self._control(lambda run_id: self.run_service.resume(run_id))

    def _on_stop(self) -> None:
        self._control(lambda run_id: self.run_service.stop(run_id, "user"))

    def _on_force(self) -> None:
        active = self.run_service.active_run()
        task = self.run_service.first_task()
        if active is None:
            return
        if task is None or active.job_id != task.id:
            self._show_error("活动训练不属于任务列表第一项，操作已拒绝")
            return
        answer = QMessageBox.question(
            self,
            "确认强制终止",
            "强制终止会丢失未保存的训练进度，且该运行不能直接续训。确定继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.run_service.force_terminate(active.id)
        except RunServiceError as exc:
            self._show_error(str(exc))
        self._append_log(active.id, "用户确认强制终止训练进程\n")

    def _control(self, action) -> None:
        active = self.run_service.active_run()
        task = self.run_service.first_task()
        if active is None:
            self._show_error("当前没有活动训练")
            return
        if task is None or active.job_id != task.id:
            self._show_error("活动训练不属于任务列表第一项，操作已拒绝")
            return
        try:
            action(active.id)
        except RunServiceError as exc:
            self._show_error(str(exc))

    # --- task list intents ------------------------------------------------

    def _on_add_task(self) -> None:
        try:
            config = self.config_panel.config()
        except ValueError as exc:
            self._show_error(str(exc), modal=True)
            return
        try:
            task_id = self.run_service.add_task(config, name=self.config_panel.job_name())
        except RunServiceError as exc:
            self._show_error(str(exc), modal=True)
            return
        self._clear_form_dirty()
        self.refresh_tasks()
        self.task_list.select_task(task_id)
        self._refresh_dashboard()

    def _on_load_task(self, task_id: str) -> None:
        task = self._find_task(task_id)
        if task is None:
            self._show_error("任务已不在当前任务列表中")
            return
        if not self._confirm_discard_changes():
            return
        self._load_task_into_form(task)

    def _on_update_task(self, task_id: str) -> None:
        if self._find_task(task_id) is None:
            self._show_error("任务已不在当前任务列表中")
            return
        try:
            config = self.config_panel.config()
        except ValueError as exc:
            self._show_error(str(exc), modal=True)
            return
        try:
            self.run_service.update_task(
                task_id,
                config,
                name=self.config_panel.job_name(),
            )
        except RunServiceError as exc:
            self._show_error(str(exc))
            return
        self._clear_form_dirty()
        self.refresh_tasks()
        self.task_list.select_task(task_id)
        self._refresh_dashboard()

    def _on_delete_task(self, task_id: str) -> None:
        task = self._find_task(task_id)
        if task is None:
            self._show_error("任务已不在当前任务列表中")
            return
        answer = QMessageBox.question(
            self,
            "删除任务",
            f"删除“{task.name}”只会从任务列表移除，历史运行和检查点仍会保留。确定删除？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.run_service.remove_task(task_id)
        except RunServiceError as exc:
            self._show_error(str(exc))
            return
        self.refresh_tasks()
        self._refresh_dashboard()

    def _on_move_task(self, task_id: str, offset: int) -> None:
        try:
            self.run_service.move_task(task_id, offset)
        except RunServiceError as exc:
            self._show_error(str(exc))
            return
        self.refresh_tasks()
        self.task_list.select_task(task_id)
        self._refresh_dashboard()

    def _find_task(self, task_id: str):
        return next(
            (task for task in self.run_service.list_tasks() if task.id == task_id),
            None,
        )

    def _load_task_into_form(self, task) -> None:
        self._loading_form = True
        try:
            self.config_panel.load_config(task.config)
            self.config_panel.name_edit.setText(task.name)
        finally:
            self._loading_form = False
        self._clear_form_dirty()

    def _wire_form_dirty_tracking(self) -> None:
        panel = self.config_panel
        for signal in (
            panel.name_edit.textEdited,
            panel.interpreter_edit.textEdited,
            panel.script_edit.textEdited,
            panel.working_dir_edit.textEdited,
            panel.learning_rate_spin.valueChanged,
            panel.loss_combo.currentTextChanged,
            panel.batch_size_spin.valueChanged,
            panel.epochs_spin.valueChanged,
            panel.max_steps_check.toggled,
            panel.max_steps_spin.valueChanged,
            panel.seed_edit.textEdited,
            panel.extra_edit.textChanged,
        ):
            signal.connect(self._mark_form_dirty)

    def _mark_form_dirty(self, *_args) -> None:
        if not self._loading_form:
            self._form_dirty = True

    def _clear_form_dirty(self) -> None:
        self._form_dirty = False

    def _confirm_discard_changes(self) -> bool:
        if not self._form_dirty:
            return True
        answer = QMessageBox.question(
            self,
            "放弃未保存修改",
            "当前表单有未保存修改，载入任务将放弃这些修改。是否继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def refresh_tasks(self) -> None:
        tasks = self.run_service.list_tasks()
        statuses: dict[str, str] = {}
        for task in tasks:
            latest = self.run_service.runs.latest_by_job(task.id)
            statuses[task.id] = (
                STATE_TEXT.get(latest.state, latest.state.value) if latest is not None else "未运行"
            )
        active = self.run_service.active_run()
        self.task_list.set_tasks(
            tasks,
            statuses=statuses,
            active_task_id=active.job_id if active is not None else None,
            order_locked=active is not None,
        )
        first = tasks[0] if tasks else None
        self.dashboard.set_target(first.name if first is not None else None)

    # --- service signals --------------------------------------------------

    def _on_state_changed(self, run_id: str, state: RunState) -> None:
        self._append_log(run_id, f"[state] {STATE_TEXT.get(state, state.value)}\n")
        if state not in (RunState.PAUSED, RunState.STOPPING):
            self.dashboard.clear_unresponsive()
        if run_id == self._viewed_run_id and state in (
            RunState.RUNNING,
            RunState.RESUMING,
            RunState.PAUSED,
            RunState.STOPPING,
        ):
            self.dashboard.set_estimate(
                self.run_service.estimate(run_id),
                paused=state in (RunState.PAUSED, RunState.STOPPING),
            )
        self.refresh_history()
        self.refresh_tasks()
        self._refresh_dashboard()

    def _on_run_finished(self, run_id: str, state: RunState) -> None:
        self._append_log(run_id, f"[finished] {STATE_TEXT.get(state, state.value)}\n")
        self.refresh_history()
        self.refresh_tasks()
        self._refresh_dashboard()

    def _on_session_closed(self, run_id: str) -> None:
        self.refresh_history()
        self.refresh_tasks()
        self._refresh_dashboard()

    def _on_metric(self, run_id: str, step: int, metrics: dict) -> None:
        self.dashboard.clear_unresponsive()
        if run_id != self._viewed_run_id:
            return
        loss = metrics.get("loss")
        if loss is not None:
            self.chart.add_point(step, float(loss))
        self.dashboard.set_step(
            step,
            total_steps=self._total_steps,
            epoch=self._last_epoch,
            total_epochs=self._total_epochs,
        )

    def _on_progress(self, run_id: str, payload: dict) -> None:
        self.dashboard.clear_unresponsive()
        if run_id != self._viewed_run_id:
            return
        self._total_steps = payload.get("total_steps")
        self._total_epochs = payload.get("total_epochs")
        self._last_epoch = payload.get("epoch")
        self.dashboard.set_step(
            int(payload.get("global_step", 0)),
            total_steps=self._total_steps,
            epoch=self._last_epoch,
            total_epochs=self._total_epochs,
        )

    def _on_estimate(self, run_id: str, estimate) -> None:
        if run_id != self._viewed_run_id:
            return
        active = self.run_service.active_run()
        paused = active is not None and active.state in (RunState.PAUSED, RunState.STOPPING)
        self.dashboard.set_estimate(estimate, paused=paused)

    def _on_checkpoint(self, run_id: str, checkpoint) -> None:
        self._append_log(run_id, f"[checkpoint] step {checkpoint.global_step}: {checkpoint.path}\n")
        self.refresh_history()
        self._refresh_dashboard()

    def _on_error(self, run_id: str, code: str, message: str) -> None:
        self._append_log(run_id, f"[error] {code}: {message}\n")
        if code == ERROR_HEARTBEAT_TIMEOUT:
            self.dashboard.show_unresponsive(
                "训练进程无响应（15 秒无心跳）；进程可能仍在运行，可继续等待或停止。"
            )
        else:
            self.dashboard.show_error(f"{code}: {message}")

    def _on_log(self, run_id: str, text: str) -> None:
        self._append_log(run_id, text)

    def _on_stop_timeout(self, run_id: str) -> None:
        self.dashboard.show_unresponsive("停止超时：进程未在限定时间内退出。可继续等待，或确认后强制终止。")
        self.dashboard.show_force()
        self._append_log(run_id, "[warning] stop timed out; explicit force termination requires confirmation\n")

    # --- schedules --------------------------------------------------------

    def _build_schedule_box(self) -> QGroupBox:
        box = QGroupBox("定时任务（一次性）")
        self.next_trigger_label = QLabel("下一次触发: 无")
        self.schedule_table = QTableWidget(0, 4)
        self.schedule_table.setHorizontalHeaderLabels(["类型", "计划时间(本地)", "状态", "结果"])
        self.schedule_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.schedule_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.schedule_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        header = self.schedule_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.schedule_table.setMinimumHeight(140)

        self.new_schedule_button = QPushButton("新建定时任务…")
        self.cancel_schedule_button = QPushButton("取消选中任务")
        self.new_schedule_button.clicked.connect(self._on_new_schedule)
        self.cancel_schedule_button.clicked.connect(self._on_cancel_schedule)

        buttons = QHBoxLayout()
        buttons.addWidget(self.new_schedule_button)
        buttons.addWidget(self.cancel_schedule_button)
        buttons.addStretch(1)

        layout = QVBoxLayout(box)
        layout.addWidget(self.next_trigger_label)
        layout.addWidget(self.schedule_table, 1)
        layout.addLayout(buttons)
        return box

    def refresh_schedules(self) -> None:
        if self.schedule_service is None or getattr(self, "schedule_table", None) is None:
            return
        schedules = self.schedule_service.schedules.list_all()
        selected = self._selected_schedule_id()
        self.schedule_table.setRowCount(len(schedules))
        for row, schedule in enumerate(schedules):
            kind_item = QTableWidgetItem(SCHEDULE_KIND_TEXT.get(schedule.kind, schedule.kind))
            kind_item.setData(Qt.ItemDataRole.UserRole, schedule.id)
            when_item = QTableWidgetItem(schedule.run_at.astimezone().strftime("%m-%d %H:%M:%S"))
            status_item = QTableWidgetItem(SCHEDULE_STATUS_TEXT.get(schedule.status, schedule.status))
            result_item = QTableWidgetItem(schedule.result_message or "")
            self.schedule_table.setItem(row, 0, kind_item)
            self.schedule_table.setItem(row, 1, when_item)
            self.schedule_table.setItem(row, 2, status_item)
            self.schedule_table.setItem(row, 3, result_item)
        if selected is not None:
            for row in range(self.schedule_table.rowCount()):
                if self.schedule_table.item(row, 0).data(Qt.ItemDataRole.UserRole) == selected:
                    self.schedule_table.selectRow(row)
                    break

        pending = [schedule for schedule in schedules if schedule.status == "pending"]
        if pending:
            next_run = min(pending, key=lambda schedule: schedule.run_at)
            self.next_trigger_label.setText(
                f"下一次触发: {next_run.run_at.astimezone().strftime('%m-%d %H:%M:%S')}"
                f"（{SCHEDULE_KIND_TEXT.get(next_run.kind, next_run.kind)}）"
            )
        else:
            self.next_trigger_label.setText("下一次触发: 无")

    def _selected_schedule_id(self) -> str | None:
        table = getattr(self, "schedule_table", None)
        if table is None or table.currentRow() < 0:
            return None
        item = table.item(table.currentRow(), 0)
        return None if item is None else item.data(Qt.ItemDataRole.UserRole)

    def _on_schedule_changed(self, schedule_id: str, schedule) -> None:
        if schedule is not None and schedule.kind == "start" and schedule.status == "succeeded":
            active = self.run_service.active_run()
            if active is not None and active.job_id == schedule.job_id:
                self._begin_view(active.id)
        self.refresh_schedules()
        self.refresh_tasks()
        self._refresh_dashboard()

    def _on_new_schedule(self) -> None:
        if self.schedule_service is None:
            return
        jobs = self.run_service.list_tasks()
        if not jobs:
            self._show_error("请先在左侧任务列表中添加任务")
            return
        dialog = ScheduleDialog(jobs, parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted or dialog.created_schedule is None:
            return
        try:
            self.schedule_service.create(dialog.created_schedule)
        except ScheduleServiceError as exc:
            self._show_error(str(exc))
        self.refresh_schedules()

    def _on_cancel_schedule(self) -> None:
        if self.schedule_service is None:
            return
        schedule_id = self._selected_schedule_id()
        if schedule_id is None:
            self._show_error("请先在列表中选择一个待执行的定时任务")
            return
        try:
            self.schedule_service.cancel(schedule_id)
        except ScheduleServiceError as exc:
            self._show_error(str(exc))
        self.refresh_schedules()

    # --- history ----------------------------------------------------------

    def refresh_history(self) -> None:
        runs = self.run_service.runs.list_all()
        selected = self.history_combo.currentData()
        self._refreshing_history = True
        try:
            self.history_combo.clear()
            for run in runs:
                job = self.run_service.jobs.get(run.job_id)
                name = job.name if job is not None and job.name else run.job_id[:8]
                local = run.started_at.astimezone().strftime("%m-%d %H:%M")
                label = f"{local} | {STATE_TEXT.get(run.state, run.state.value)} | {name}"
                self.history_combo.addItem(label, run.id)
            target = selected if selected is not None else self._viewed_run_id
            if target is not None:
                index = self.history_combo.findData(target)
                if index >= 0:
                    self.history_combo.setCurrentIndex(index)
        finally:
            self._refreshing_history = False
        self._refresh_dashboard()

    def _on_history_selected(self, index: int) -> None:
        if self._refreshing_history or index < 0:
            return
        run_id = self.history_combo.itemData(index)
        if run_id:
            self._view_run(run_id)

    def _view_run(self, run_id: str) -> None:
        run = self.run_service.runs.get(run_id)
        if run is None:
            return
        self._viewed_run_id = run_id
        points = self.run_service.metrics.series(run_id, "loss")
        self.chart.set_series(points)
        self._total_steps = None
        self._total_epochs = None
        self._last_epoch = points[-1].epoch if points else None
        self.dashboard.clear_error()
        self.dashboard.set_estimate(None)
        if points:
            self.dashboard.set_step(
                points[-1].global_step,
                epoch=points[-1].epoch,
            )
        else:
            self.dashboard.set_step(0)
        self._refresh_dashboard()

    def _begin_view(self, run_id: str) -> None:
        self.chart.clear()
        self.dashboard.clear_error()
        self.dashboard.clear_unresponsive()
        self.dashboard.set_estimate(None)
        self._total_steps = None
        self._total_epochs = None
        self._last_epoch = None
        self.dashboard.set_step(0)
        self._viewed_run_id = run_id
        self.refresh_history()
        index = self.history_combo.findData(run_id)
        if index >= 0:
            self._refreshing_history = True
            try:
                self.history_combo.setCurrentIndex(index)
            finally:
                self._refreshing_history = False
        self._refresh_dashboard()

    def _refresh_dashboard(self) -> None:
        active = self.run_service.active_run()
        task = self.run_service.first_task()
        state = active.state if active is not None else None
        can_continue = (
            task is not None and self.run_service.task_continue_eligible(task.id)
        )
        self.dashboard.set_state(
            state,
            has_config=task is not None,
            can_continue=can_continue,
            session_active=active is not None,
        )
        self.dashboard.set_target(task.name if task is not None else None)
        self._update_view_notice(task)

    def _update_view_notice(self, task) -> None:
        if task is None:
            self.dashboard.set_view_notice("任务列表为空；训练按钮不可用")
            return
        viewed = self.run_service.runs.get(self._viewed_run_id) if self._viewed_run_id else None
        if viewed is not None and viewed.job_id != task.id:
            self.dashboard.set_view_notice(
                f"正在查看历史运行；训练按钮仍控制 #1 {task.name}"
            )
        else:
            self.dashboard.set_view_notice(None)

    # --- helpers ----------------------------------------------------------

    def _append_log(self, run_id: str, text: str) -> None:
        if not text:
            return
        cursor = self.log_view.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self.log_view.setTextCursor(cursor)
        self.log_view.insertPlainText(text)

    def _show_error(self, message: str, *, modal: bool = False) -> None:
        self.dashboard.show_error(message)
        self._append_log("", f"[error] {message}\n")
        if modal:
            QMessageBox.warning(self, "无法开始训练", message)
