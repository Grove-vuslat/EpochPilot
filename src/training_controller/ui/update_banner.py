"""Non-blocking banner that announces a newer release."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QWidget

from training_controller.services.update_service import UpdateInfo


class UpdateBanner(QWidget):
    open_requested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._url = ""
        self.label = QLabel("")
        self.action = QPushButton("查看")
        self.action.clicked.connect(lambda: self.open_requested.emit(self._url))

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.addWidget(self.label, 1)
        layout.addWidget(self.action)
        self.setVisible(False)

    def show_update(self, info: UpdateInfo) -> None:
        self._url = info.url
        self.label.setText(f"有新版本 {info.latest}（当前 {info.current}）")
        self.setVisible(True)

    def clear(self) -> None:
        self._url = ""
        self.label.clear()
        self.setVisible(False)
