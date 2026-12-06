"""Ordered task list: membership management and the fixed control target."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from training_controller.domain.models import Job


class TaskListWidget(QWidget):
    add_requested = Signal()
    load_requested = Signal(str)
    update_requested = Signal(str)
    delete_requested = Signal(str)
    move_requested = Signal(str, int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._jobs: list[Job] = []
        self._active_task_id: str | None = None
        self._order_locked = False
        self._updating = False

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["#", "任务名称", "训练脚本", "最近状态"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setMinimumHeight(160)

        self.empty_label = QLabel("暂无任务，请先将当前配置添加为任务")
        self.empty_label.setStyleSheet("color: #666;")
        self.empty_label.hide()

        self.add_button = QPushButton("添加任务")
        self.load_button = QPushButton("载入选中")
        self.update_button = QPushButton("更新选中任务")
        self.delete_button = QPushButton("删除")
        self.up_button = QPushButton("上移")
        self.down_button = QPushButton("下移")

        first_row = QHBoxLayout()
        first_row.addWidget(self.add_button)
        first_row.addWidget(self.load_button)
        first_row.addWidget(self.update_button)
        second_row = QHBoxLayout()
        second_row.addWidget(self.delete_button)
        second_row.addWidget(self.up_button)
        second_row.addWidget(self.down_button)
        second_row.addStretch(1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        title = QLabel("任务列表")
        title.setStyleSheet("font-weight: bold;")
        layout.addWidget(title)
        layout.addWidget(self.empty_label)
        layout.addWidget(self.table, 1)
        layout.addLayout(first_row)
        layout.addLayout(second_row)

        self.add_button.clicked.connect(self.add_requested)
        self.load_button.clicked.connect(self._emit_load)
        self.update_button.clicked.connect(self._emit_update)
        self.delete_button.clicked.connect(self._emit_delete)
        self.up_button.clicked.connect(lambda: self._emit_move(-1))
        self.down_button.clicked.connect(lambda: self._emit_move(1))
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        self.table.cellDoubleClicked.connect(self._on_double_clicked)

        self._sync_buttons()

    def set_tasks(
        self,
        jobs: list[Job],
        *,
        statuses: dict[str, str],
        active_task_id: str | None,
        order_locked: bool,
    ) -> None:
        previous = self.selected_task_id()
        self._jobs = list(jobs)
        self._active_task_id = active_task_id
        self._order_locked = order_locked

        self._updating = True
        try:
            self.table.setRowCount(len(jobs))
            bold = QFont()
            bold.setBold(True)
            highlight = QColor("#e8f1ff")
            for row, job in enumerate(jobs):
                order_item = QTableWidgetItem(
                    f"#{row + 1} · 当前控制" if row == 0 else f"#{row + 1}"
                )
                order_item.setData(Qt.ItemDataRole.UserRole, job.id)
                name_item = QTableWidgetItem(job.name or job.id[:8])
                script_item = QTableWidgetItem(Path(job.config.script).name)
                script_item.setToolTip(job.config.script)
                status_item = QTableWidgetItem(statuses.get(job.id, "未运行"))
                if row == 0:
                    for item in (order_item, name_item, script_item, status_item):
                        item.setFont(bold)
                        item.setBackground(highlight)
                self.table.setItem(row, 0, order_item)
                self.table.setItem(row, 1, name_item)
                self.table.setItem(row, 2, script_item)
                self.table.setItem(row, 3, status_item)
            self.empty_label.setVisible(not jobs)
        finally:
            self._updating = False

        if jobs:
            target = previous if any(job.id == previous for job in jobs) else jobs[0].id
            self.select_task(target)
        else:
            self.table.clearSelection()
        self._sync_buttons()

    def selected_task_id(self) -> str | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        item = self.table.item(row, 0)
        return None if item is None else item.data(Qt.ItemDataRole.UserRole)

    def select_task(self, task_id: str) -> None:
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item is not None and item.data(Qt.ItemDataRole.UserRole) == task_id:
                self.table.selectRow(row)
                return
        self._sync_buttons()

    # --- internals --------------------------------------------------------

    def _on_selection_changed(self) -> None:
        if not self._updating:
            self._sync_buttons()

    def _on_double_clicked(self, row: int, _column: int) -> None:
        item = self.table.item(row, 0)
        if item is not None:
            self.table.selectRow(row)
            self.load_requested.emit(item.data(Qt.ItemDataRole.UserRole))

    def _emit_load(self) -> None:
        task_id = self.selected_task_id()
        if task_id is not None:
            self.load_requested.emit(task_id)

    def _emit_update(self) -> None:
        task_id = self.selected_task_id()
        if task_id is not None:
            self.update_requested.emit(task_id)

    def _emit_delete(self) -> None:
        task_id = self.selected_task_id()
        if task_id is not None:
            self.delete_requested.emit(task_id)

    def _emit_move(self, offset: int) -> None:
        task_id = self.selected_task_id()
        if task_id is not None:
            self.move_requested.emit(task_id, offset)

    def _sync_buttons(self) -> None:
        task_id = self.selected_task_id()
        row = self.table.currentRow()
        has_selection = task_id is not None
        is_active = has_selection and task_id == self._active_task_id
        self.load_button.setEnabled(has_selection)
        self.update_button.setEnabled(has_selection and not is_active)
        self.delete_button.setEnabled(has_selection and not is_active)
        self.up_button.setEnabled(
            has_selection and not self._order_locked and row > 0
        )
        self.down_button.setEnabled(
            has_selection
            and not self._order_locked
            and 0 <= row < self.table.rowCount() - 1
        )
