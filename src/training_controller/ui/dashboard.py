"""Loss chart, status readout and lifecycle controls."""

from __future__ import annotations

import bisect
from datetime import datetime
from typing import Iterable

import pyqtgraph as pg
from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from training_controller.domain.states import RunState, is_terminal
from training_controller.services.estimator import Estimate

STOPPABLE = frozenset(
    {
        RunState.STARTING,
        RunState.RUNNING,
        RunState.PAUSING,
        RunState.PAUSED,
        RunState.RESUMING,
    }
)

STATE_TEXT = {
    RunState.CONNECTING: "连接中",
    RunState.CONFIGURING: "配置中",
    RunState.READY: "就绪",
    RunState.STARTING: "启动中",
    RunState.RUNNING: "训练中",
    RunState.PAUSING: "暂停中",
    RunState.PAUSED: "已暂停",
    RunState.RESUMING: "继续中",
    RunState.STOPPING: "停止中",
    RunState.STOPPED: "已停止",
    RunState.COMPLETED: "已完成",
    RunState.FAILED: "失败",
}


class LossChart(QWidget):
    """Step-sorted loss curve; out-of-order updates never reorder the series."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.plot = pg.PlotWidget(background="w")
        self.plot.setLabel("left", "Loss")
        self.plot.setLabel("bottom", "Global Step")
        self.plot.showGrid(x=True, y=True, alpha=0.25)
        self.plot.setMinimumHeight(240)
        self._curve = self.plot.plot([], [], pen=pg.mkPen("#1f77b4", width=2))
        self._steps: list[int] = []
        self._losses: list[float] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.plot)

    def steps(self) -> list[int]:
        return list(self._steps)

    def losses(self) -> list[float]:
        return list(self._losses)

    def add_point(self, step: int, loss: float) -> None:
        step = int(step)
        loss = float(loss)
        index = bisect.bisect_left(self._steps, step)
        if index < len(self._steps) and self._steps[index] == step:
            self._losses[index] = loss
        else:
            self._steps.insert(index, step)
            self._losses.insert(index, loss)
        self._refresh()

    def set_series(self, points: Iterable[object]) -> None:
        by_step: dict[int, float] = {}
        for point in points:
            if isinstance(point, tuple):
                step, loss = point
            else:
                step, loss = point.global_step, point.value
            by_step[int(step)] = float(loss)
        self._steps = sorted(by_step)
        self._losses = [by_step[step] for step in self._steps]
        self._refresh()

    def clear(self) -> None:
        self._steps = []
        self._losses = []
        self._refresh()

    def _refresh(self) -> None:
        self._curve.setData(self._steps, self._losses)


class Dashboard(QWidget):
    start_requested = Signal()
    continue_requested = Signal()
    pause_requested = Signal()
    resume_requested = Signal()
    stop_requested = Signal()
    force_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.target_label = QLabel("控制对象: 无任务")
        self.target_label.setStyleSheet("font-weight: bold;")
        self.view_notice = QLabel()
        self.view_notice.setStyleSheet("color: #555;")
        self.view_notice.setWordWrap(True)
        self.view_notice.hide()
        self.state_label = QLabel("状态: 空闲")
        self.step_label = QLabel("Step: -")
        self.epoch_label = QLabel("Epoch: -")
        self.eta_label = QLabel("预计剩余: 数据不足")
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)

        self.unresponsive_label = QLabel()
        self.unresponsive_label.setStyleSheet("color: #b36b00; font-weight: bold;")
        self.unresponsive_label.setWordWrap(True)
        self.unresponsive_label.hide()
        self.error_label = QLabel()
        self.error_label.setStyleSheet("color: #b00020;")
        self.error_label.setWordWrap(True)
        self.error_label.hide()

        self.start_button = QPushButton("开始训练")
        self.continue_button = QPushButton("从检查点继续")
        self.pause_button = QPushButton("暂停")
        self.resume_button = QPushButton("继续")
        self.stop_button = QPushButton("停止")
        self.force_button = QPushButton("强制终止")
        self.force_button.setStyleSheet("color: #b00020;")
        self.force_button.hide()
        self.start_button.clicked.connect(self.start_requested)
        self.continue_button.clicked.connect(self.continue_requested)
        self.pause_button.clicked.connect(self.pause_requested)
        self.resume_button.clicked.connect(self.resume_requested)
        self.stop_button.clicked.connect(self.stop_requested)
        self.force_button.clicked.connect(self.force_requested)

        status_row = QHBoxLayout()
        status_row.addWidget(self.state_label)
        status_row.addWidget(self.step_label)
        status_row.addWidget(self.epoch_label)
        status_row.addStretch(1)
        status_row.addWidget(self.eta_label)

        button_row = QHBoxLayout()
        for button in (
            self.start_button,
            self.continue_button,
            self.pause_button,
            self.resume_button,
            self.stop_button,
            self.force_button,
        ):
            button_row.addWidget(button)
        button_row.addStretch(1)

        self.chart = LossChart()

        layout = QVBoxLayout(self)
        layout.addWidget(self.target_label)
        layout.addWidget(self.view_notice)
        layout.addLayout(status_row)
        layout.addWidget(self.progress_bar)
        layout.addLayout(button_row)
        layout.addWidget(self.chart, 1)
        layout.addWidget(self.unresponsive_label)
        layout.addWidget(self.error_label)

        self.set_state(None, has_config=False, can_continue=False)

    # --- display updates --------------------------------------------------

    def set_target(self, name: str | None) -> None:
        if name:
            self.target_label.setText(f"控制对象: #1 {name}")
        else:
            self.target_label.setText("控制对象: 无任务")

    def set_view_notice(self, text: str | None) -> None:
        if text:
            self.view_notice.setText(text)
            self.view_notice.show()
        else:
            self.view_notice.clear()
            self.view_notice.hide()

    def set_state(
        self,
        state: RunState | None,
        *,
        has_config: bool,
        can_continue: bool,
        session_active: bool = False,
    ) -> None:
        text = "空闲" if state is None else STATE_TEXT.get(state, state.value)
        self.state_label.setText(f"状态: {text}")
        idle = (state is None or is_terminal(state)) and not session_active
        self.start_button.setEnabled(idle and has_config)
        self.continue_button.setEnabled(idle and can_continue)
        self.pause_button.setEnabled(state is RunState.RUNNING)
        self.resume_button.setEnabled(state is RunState.PAUSED)
        self.stop_button.setEnabled(state in STOPPABLE)
        if state is not RunState.STOPPING:
            self.force_button.hide()

    def set_step(
        self,
        step: int,
        *,
        total_steps: int | None = None,
        epoch: int | None = None,
        total_epochs: int | None = None,
    ) -> None:
        if total_steps and total_steps > 0:
            self.step_label.setText(f"Step: {step} / {total_steps}")
            percent = max(0, min(100, int(step * 100 / total_steps)))
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(percent)
        else:
            self.step_label.setText(f"Step: {step}")
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(0)
        if epoch is not None:
            if total_epochs:
                self.epoch_label.setText(f"Epoch: {epoch} / {total_epochs}")
            else:
                self.epoch_label.setText(f"Epoch: {epoch}")

    def set_estimate(self, estimate: Estimate | None, *, paused: bool = False) -> None:
        if paused:
            self.eta_label.setText("预计剩余: 已暂停")
            return
        if estimate is None:
            self.eta_label.setText("预计剩余: 数据不足")
            return
        self.eta_label.setText(
            f"预计剩余: {_format_duration(estimate.remaining_seconds)}"
            f"（预计结束 {estimate.eta.astimezone().strftime('%H:%M:%S')}）"
        )

    def show_error(self, message: str) -> None:
        self.error_label.setText(message)
        self.error_label.show()

    def clear_error(self) -> None:
        self.error_label.clear()
        self.error_label.hide()

    def show_unresponsive(self, message: str) -> None:
        self.unresponsive_label.setText(message)
        self.unresponsive_label.show()

    def clear_unresponsive(self) -> None:
        self.unresponsive_label.clear()
        self.unresponsive_label.hide()

    def show_force(self) -> None:
        self.force_button.show()


def _format_duration(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}小时{minutes}分"
    if minutes:
        return f"{minutes}分{secs}秒"
    return f"{secs}秒"
