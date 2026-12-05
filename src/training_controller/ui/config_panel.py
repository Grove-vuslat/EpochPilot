"""Training configuration form."""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from training_controller.domain.models import JobConfig, RunConfig

STANDARD_KEYS = frozenset(
    {"learning_rate", "loss_function", "batch_size", "epochs", "max_steps", "seed", "extra"}
)


class ConfigPanel(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("可选，默认使用脚本名")
        self.interpreter_edit = QLineEdit(sys.executable)
        self.script_edit = QLineEdit()
        self.script_edit.setPlaceholderText("train.py")
        self.working_dir_edit = QLineEdit(str(Path.cwd()))

        interpreter_row = self._with_browse(self.interpreter_edit, self._browse_interpreter)
        script_row = self._with_browse(self.script_edit, self._browse_script)
        workdir_row = self._with_browse(self.working_dir_edit, self._browse_working_dir)

        self.learning_rate_spin = QDoubleSpinBox()
        self.learning_rate_spin.setDecimals(6)
        self.learning_rate_spin.setRange(0.000001, 1_000_000.0)
        self.learning_rate_spin.setSingleStep(0.001)
        self.learning_rate_spin.setValue(0.01)

        self.loss_combo = QComboBox()
        self.loss_combo.setEditable(True)
        self.loss_combo.addItems(["mse", "mae"])

        self.batch_size_spin = QSpinBox()
        self.batch_size_spin.setRange(1, 1_000_000)
        self.batch_size_spin.setValue(4)

        self.epochs_spin = QSpinBox()
        self.epochs_spin.setRange(1, 1_000_000)
        self.epochs_spin.setValue(1)

        self.max_steps_check = QCheckBox("限制最大步数")
        self.max_steps_spin = QSpinBox()
        self.max_steps_spin.setRange(1, 1_000_000_000)
        self.max_steps_spin.setValue(100)
        self.max_steps_spin.setEnabled(False)
        self.max_steps_check.toggled.connect(self.max_steps_spin.setEnabled)
        max_steps_row = QHBoxLayout()
        max_steps_row.addWidget(self.max_steps_check)
        max_steps_row.addWidget(self.max_steps_spin)

        self.seed_edit = QLineEdit()
        self.seed_edit.setPlaceholderText("可选，整数")

        self.extra_edit = QPlainTextEdit()
        self.extra_edit.setPlainText("{}")
        self.extra_edit.setPlaceholderText('{"hidden": 16}')
        self.extra_edit.setFixedHeight(90)

        process_box = QGroupBox("进程与脚本")
        process_form = QFormLayout(process_box)
        process_form.addRow("任务名称", self.name_edit)
        process_form.addRow("Python 解释器", interpreter_row)
        process_form.addRow("训练脚本", script_row)
        process_form.addRow("工作目录", workdir_row)

        params_box = QGroupBox("训练参数")
        params_form = QFormLayout(params_box)
        params_form.addRow("学习率", self.learning_rate_spin)
        params_form.addRow("损失函数", self.loss_combo)
        params_form.addRow("Batch Size", self.batch_size_spin)
        params_form.addRow("Epoch", self.epochs_spin)
        params_form.addRow("最大步数", max_steps_row)
        params_form.addRow("随机种子", self.seed_edit)
        params_form.addRow("自定义参数 (JSON)", self.extra_edit)

        layout = QVBoxLayout(self)
        layout.addWidget(process_box)
        layout.addWidget(params_box)
        layout.addStretch(1)

    # --- public API -------------------------------------------------------

    def job_name(self) -> str:
        name = self.name_edit.text().strip()
        if name:
            return name
        stem = Path(self.script_edit.text().strip()).stem
        return stem or "job"

    def config(self) -> JobConfig:
        interpreter = self._required(self.interpreter_edit.text(), "Python 解释器")
        script = self._required(self.script_edit.text(), "训练脚本")
        working_dir = self._required(self.working_dir_edit.text(), "工作目录")
        loss_function = self.loss_combo.currentText().strip()
        if not loss_function:
            raise ValueError("损失函数不能为空")

        seed_text = self.seed_edit.text().strip()
        if seed_text:
            try:
                seed: int | None = int(seed_text)
            except ValueError:
                raise ValueError("随机种子必须是整数") from None
        else:
            seed = None

        extra = self._parse_extra(self.extra_edit.toPlainText())
        max_steps = self.max_steps_spin.value() if self.max_steps_check.isChecked() else None
        try:
            run = RunConfig(
                learning_rate=self.learning_rate_spin.value(),
                loss_function=loss_function,
                batch_size=self.batch_size_spin.value(),
                epochs=self.epochs_spin.value(),
                max_steps=max_steps,
                seed=seed,
                extra=extra,
            )
            return JobConfig(
                interpreter=interpreter,
                script=script,
                working_dir=working_dir,
                run=run,
            )
        except ValidationError as exc:
            raise ValueError(f"训练参数不合法: {exc.errors()[0]['msg']}") from None

    def load_config(self, config: JobConfig) -> None:
        self.interpreter_edit.setText(config.interpreter)
        self.script_edit.setText(config.script)
        self.working_dir_edit.setText(config.working_dir)
        run = config.run
        self.learning_rate_spin.setValue(run.learning_rate)
        self.loss_combo.setCurrentText(run.loss_function)
        self.batch_size_spin.setValue(run.batch_size)
        self.epochs_spin.setValue(run.epochs)
        self.max_steps_check.setChecked(run.max_steps is not None)
        if run.max_steps is not None:
            self.max_steps_spin.setValue(run.max_steps)
        self.seed_edit.setText("" if run.seed is None else str(run.seed))
        self.extra_edit.setPlainText(json.dumps(run.extra, ensure_ascii=False, indent=2))

    # --- helpers ----------------------------------------------------------

    @staticmethod
    def _required(value: str, label: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError(f"{label}不能为空")
        return text

    @staticmethod
    def _parse_extra(text: str) -> dict[str, Any]:
        def reject_constant(token: str) -> Any:
            raise ValueError(f"extra 数值必须是有限值（收到 {token}）")

        try:
            value = json.loads(text or "{}", parse_constant=reject_constant)
        except ValueError as exc:
            if "有限" in str(exc):
                raise
            raise ValueError(f"extra JSON 解析失败: {exc}") from None
        if not isinstance(value, dict):
            raise ValueError("extra 必须是 JSON 对象")
        standard = sorted(STANDARD_KEYS.intersection(value))
        if standard:
            raise ValueError(f"extra 不得包含标准参数: {', '.join(standard)}")
        _check_finite(value)
        return value

    @staticmethod
    def _with_browse(edit: QLineEdit, handler) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(edit, 1)
        button = QPushButton("…")
        button.setFixedWidth(28)
        button.clicked.connect(handler)
        layout.addWidget(button)
        row.edit = edit  # type: ignore[attr-defined]
        return row

    def _browse_interpreter(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择 Python 解释器", self.interpreter_edit.text())
        if path:
            self.interpreter_edit.setText(path)

    def _browse_script(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择训练脚本", self.working_dir_edit.text(), "Python (*.py);;所有文件 (*)"
        )
        if path:
            self.script_edit.setText(path)

    def _browse_working_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择工作目录", self.working_dir_edit.text())
        if path:
            self.working_dir_edit.setText(path)


def _check_finite(value: Any) -> None:
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("extra 数值必须是有限值")
    if isinstance(value, dict):
        for item in value.values():
            _check_finite(item)
    elif isinstance(value, list):
        for item in value:
            _check_finite(item)
