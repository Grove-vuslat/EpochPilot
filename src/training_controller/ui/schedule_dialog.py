"""Create one-shot start/stop schedules in local time, persisted as UTC."""

from __future__ import annotations

from datetime import datetime, timezone

from PySide6.QtCore import QDateTime
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from training_controller.domain.models import Job, Schedule


class ScheduleDialog(QDialog):
    def __init__(self, jobs: list[Job], *, now: datetime | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._now = now or datetime.now().astimezone()
        self._created: Schedule | None = None
        self.setWindowTitle("新建定时任务")
        self.setMinimumWidth(460)

        self.job_combo = QComboBox()
        for index, job in enumerate(jobs, start=1):
            label = job.name or job.id[:8]
            self.job_combo.addItem(f"#{index} {label} ({job.config.script})", job.id)
        self.kind_combo = QComboBox()
        self.kind_combo.addItem("定时开始", "start")
        self.kind_combo.addItem("定时停止", "stop")
        self.run_at_edit = QDateTimeEdit(
            QDateTime.fromSecsSinceEpoch(int(self._now.timestamp()) + 300)
        )
        self.run_at_edit.setCalendarPopup(True)
        self.run_at_edit.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        self.force_check = QCheckBox("停止超时后强制终止（需二次确认）")
        self.force_check.setEnabled(False)
        self.kind_combo.currentIndexChanged.connect(self._sync_force)
        self.tz_label = QLabel(self._timezone_text())

        form = QFormLayout()
        form.addRow("任务", self.job_combo)
        form.addRow("类型", self.kind_combo)
        form.addRow("本地时间", self.run_at_edit)
        form.addRow("", self.tz_label)
        form.addRow("", self.force_check)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(buttons)

    @property
    def created_schedule(self) -> Schedule | None:
        return self._created

    def schedule(self, now: datetime | None = None) -> Schedule:
        job_id = self.job_combo.currentData()
        if not job_id:
            raise ValueError("请先创建并选择一个任务")
        kind = self.kind_combo.currentData()
        run_at = self._run_at_utc()
        reference = (now or self._now).astimezone(timezone.utc)
        if run_at <= reference:
            raise ValueError("定时时间必须晚于当前时间")
        force = kind == "stop" and self.force_check.isChecked()
        return Schedule(
            job_id=job_id,
            kind=kind,
            run_at=run_at,
            status="pending",
            force_terminate_on_timeout=force,
        )

    def accept(self) -> None:
        try:
            schedule = self.schedule()
        except ValueError as exc:
            QMessageBox.warning(self, "无法创建定时任务", str(exc))
            return
        if schedule.force_terminate_on_timeout:
            answer = QMessageBox.question(
                self,
                "确认强制终止",
                "到达停止时间后若训练未在超时时间内退出，将强制终止进程。\n"
                "强制终止可能丢失未保存进度，且该运行不能直接续训。是否继续？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        self._created = schedule
        super().accept()

    # --- helpers ----------------------------------------------------------

    def _sync_force(self) -> None:
        stop = self.kind_combo.currentData() == "stop"
        self.force_check.setEnabled(stop)
        if not stop:
            self.force_check.setChecked(False)

    def _run_at_utc(self) -> datetime:
        value = self.run_at_edit.dateTime().toPython()
        if value.tzinfo is None:
            value = value.astimezone()
        return value.astimezone(timezone.utc)

    def _timezone_text(self) -> str:
        local = self._now.astimezone()
        offset = local.utcoffset() or local.astimezone().utcoffset()
        return f"时区：{local.tzname() or '本地时间'} ({_format_offset(offset)})"


def _format_offset(offset) -> str:
    total = int(offset.total_seconds()) if offset is not None else 0
    sign = "+" if total >= 0 else "-"
    total = abs(total)
    hours, remainder = divmod(total, 3600)
    minutes = remainder // 60
    return f"UTC{sign}{hours:02d}:{minutes:02d}"
