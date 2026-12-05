"""Single-window desktop shell: configuration, dashboard, history and logs."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import (
    QComboBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from training_controller.domain.models import Run
from training_controller.domain.states import RunState
from training_controller.protocol.messages import ERROR_HEARTBEAT_TIMEOUT
from training_controller.services.run_service import RunService, RunServiceError
from training_controller.services.scheduler import ScheduleService
from training_controller.ui.config_panel import ConfigPanel
from training_controller.ui.dashboard import STATE_TEXT, Dashboard

LOG_MAX_BLOCKS = 5000


class MainWindow(QMainWindow):
    def __init__(
        self,
        run_service: RunService,
        schedule_service: ScheduleService | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.run_service = run_service
        self.schedule_service = schedule_service
        self.setWindowTitle("Training Process Controller")
        self.resize(1200, 820)

        self.config_panel = ConfigPanel()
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

        right = QWidget()
        right_layout = QVBoxLayout(right)

        history_row = QHBoxLayout()
        history_row.addWidget(QLabel("历史运行"))
        history_row.addWidget(self.history_combo)
        history_row.addStretch(1)
        right_layout.addLayout(history_row)
        right_layout.addWidget(self.dashboard, 3)

        log_box = QGroupBox("原始日志")
        log_layout = QVBoxLayout(log_box)
        log_layout.addWidget(self.log_view)
        right_layout.addWidget(log_box, 1)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self.config_panel)
        splitter.addWidget(right)
        splitter.setSizes([360, 900])
        self.setCentralWidget(splitter)

        self.dashboard.start_requested.connect(self._on_start)
        self.dashboard.continue_requested.connect(self._on_continue)
        self.dashboard.pause_requested.connect(self._on_pause)
        self.dashboard.resume_requested.connect(self._on_resume)
        self.dashboard.stop_requested.connect(self._on_stop)
        self.dashboard.force_requested.connect(self._on_force)
        self.history_combo.currentIndexChanged.connect(self._on_history_selected)

        self.run_service.run_state_changed.connect(self._on_state_changed)
        self.run_service.run_finished.connect(self._on_run_finished)
        self.run_service.metric_received.connect(self._on_metric)
        self.run_service.progress_received.connect(self._on_progress)
        self.run_service.estimate_changed.connect(self._on_estimate)
        self.run_service.checkpoint_changed.connect(self._on_checkpoint)
        self.run_service.error_occurred.connect(self._on_error)
        self.run_service.log_received.connect(self._on_log)
        self.run_service.stop_timeout.connect(self._on_stop_timeout)

        self.refresh_history()
        self._refresh_dashboard()
        self.dashboard.set_estimate(None)

    # --- user intents -----------------------------------------------------

    def _on_start(self) -> None:
        try:
            config = self.config_panel.config()
            job_id = self.run_service.create_job(config, name=self.config_panel.job_name())
            run_id = self.run_service.start(job_id)
        except (ValueError, RunServiceError) as exc:
            self._show_error(str(exc), modal=True)
            return
        self._begin_view(run_id)

    def _on_continue(self) -> None:
        run = self._selected_run()
        if not self._continue_eligible(run):
            self._show_error("当前运行没有可用的完整检查点，或训练仍在进行")
            return
        try:
            run_id = self.run_service.continue_job(run.job_id)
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
        if active is None:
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
        if active is None:
            self._show_error("当前没有活动训练")
            return
        try:
            action(active.id)
        except RunServiceError as exc:
            self._show_error(str(exc))

    # --- service signals --------------------------------------------------

    def _on_state_changed(self, run_id: str, state: RunState) -> None:
        self._append_log(run_id, f"[state] {STATE_TEXT.get(state, state.value)}\n")
        if state not in (RunState.PAUSED, RunState.STOPPING):
            self.dashboard.clear_unresponsive()
        self.refresh_history()
        self._refresh_dashboard()

    def _on_run_finished(self, run_id: str, state: RunState) -> None:
        self._append_log(run_id, f"[finished] {STATE_TEXT.get(state, state.value)}\n")
        self.refresh_history()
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

    def _selected_run(self) -> Run | None:
        run_id = self.history_combo.currentData()
        if not run_id:
            return None
        return self.run_service.runs.get(run_id)

    def _continue_eligible(self, run: Run | None) -> bool:
        if run is None or self.run_service.active_run() is not None:
            return False
        if run.state not in (RunState.STOPPED, RunState.COMPLETED):
            return False
        checkpoint = self.run_service.checkpoints.latest_complete_for_job(run.job_id)
        if checkpoint is None:
            return False
        path = Path(checkpoint.path)
        return path.is_absolute() and path.exists()

    def _refresh_dashboard(self) -> None:
        active = self.run_service.active_run()
        selected = self._selected_run()
        state = active.state if active is not None else (selected.state if selected is not None else None)
        self.dashboard.set_state(
            state,
            has_config=True,
            can_continue=self._continue_eligible(selected),
        )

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
