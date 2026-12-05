from __future__ import annotations

import sys

import pytest

from training_controller.domain.models import JobConfig, RunConfig
from training_controller.ui.config_panel import ConfigPanel


def panel(qtbot) -> ConfigPanel:
    widget = ConfigPanel()
    qtbot.addWidget(widget)
    return widget


def fill_valid(widget: ConfigPanel, tmp_path) -> None:
    widget.name_edit.setText("demo")
    widget.interpreter_edit.setText("python")
    widget.script_edit.setText("train.py")
    widget.working_dir_edit.setText(str(tmp_path))


def test_defaults_are_usable(qtbot):
    widget = panel(qtbot)
    assert widget.interpreter_edit.text() == sys.executable
    assert widget.working_dir_edit.text()
    assert widget.learning_rate_spin.minimum() > 0
    assert widget.batch_size_spin.minimum() == 1
    assert widget.epochs_spin.minimum() == 1
    assert widget.max_steps_spin.minimum() == 1
    assert widget.max_steps_check.isChecked() is False
    assert widget.max_steps_spin.isEnabled() is False


def test_builds_job_config_with_extra(qtbot, tmp_path):
    widget = panel(qtbot)
    fill_valid(widget, tmp_path)
    widget.learning_rate_spin.setValue(0.05)
    widget.loss_combo.setCurrentText("mae")
    widget.batch_size_spin.setValue(8)
    widget.epochs_spin.setValue(3)
    widget.max_steps_check.setChecked(True)
    widget.max_steps_spin.setValue(50)
    widget.seed_edit.setText("7")
    widget.extra_edit.setPlainText('{"hidden": 16, "dropout": 0.1}')

    config = widget.config()
    assert isinstance(config, JobConfig)
    assert config.interpreter == "python"
    assert config.script == "train.py"
    assert config.working_dir == str(tmp_path)
    assert config.env == {}
    assert config.run.learning_rate == 0.05
    assert config.run.loss_function == "mae"
    assert config.run.batch_size == 8
    assert config.run.epochs == 3
    assert config.run.max_steps == 50
    assert config.run.seed == 7
    assert config.run.extra == {"hidden": 16, "dropout": 0.1}
    assert widget.job_name() == "demo"


def test_max_steps_optional_when_unchecked(qtbot, tmp_path):
    widget = panel(qtbot)
    fill_valid(widget, tmp_path)
    assert widget.config().run.max_steps is None


def test_seed_can_be_empty(qtbot, tmp_path):
    widget = panel(qtbot)
    fill_valid(widget, tmp_path)
    widget.seed_edit.setText("  ")
    assert widget.config().run.seed is None


@pytest.mark.parametrize("field", ["interpreter_edit", "script_edit", "working_dir_edit"])
def test_required_text_fields(qtbot, tmp_path, field):
    widget = panel(qtbot)
    fill_valid(widget, tmp_path)
    getattr(widget, field).setText("   ")
    with pytest.raises(ValueError):
        widget.config()


def test_loss_function_must_not_be_empty(qtbot, tmp_path):
    widget = panel(qtbot)
    fill_valid(widget, tmp_path)
    widget.loss_combo.setCurrentText("   ")
    with pytest.raises(ValueError):
        widget.config()


@pytest.mark.parametrize("bad", ["{", "[]", '"text"', "null"])
def test_extra_must_be_a_json_object(qtbot, tmp_path, bad):
    widget = panel(qtbot)
    fill_valid(widget, tmp_path)
    widget.extra_edit.setPlainText(bad)
    with pytest.raises(ValueError):
        widget.config()


def test_extra_rejects_standard_keys(qtbot, tmp_path):
    widget = panel(qtbot)
    fill_valid(widget, tmp_path)
    widget.extra_edit.setPlainText('{"learning_rate": 0.1}')
    with pytest.raises(ValueError) as excinfo:
        widget.config()
    assert "标准" in str(excinfo.value)


def test_extra_rejects_non_finite_numbers(qtbot, tmp_path):
    widget = panel(qtbot)
    fill_valid(widget, tmp_path)
    widget.extra_edit.setPlainText('{"weight": NaN}')
    with pytest.raises(ValueError) as excinfo:
        widget.config()
    assert "有限" in str(excinfo.value)


def test_load_config_roundtrip(qtbot, tmp_path):
    widget = panel(qtbot)
    config = JobConfig(
        interpreter="py",
        script="other.py",
        working_dir=str(tmp_path),
        env={"A": "1"},
        run=RunConfig(
            learning_rate=0.2,
            loss_function="mae",
            batch_size=2,
            epochs=4,
            max_steps=None,
            seed=None,
            extra={"depth": 3},
        ),
    )
    widget.load_config(config)
    assert widget.script_edit.text() == "other.py"
    assert widget.loss_combo.currentText() == "mae"
    assert widget.seed_edit.text() == ""
    assert widget.max_steps_check.isChecked() is False
    assert widget.extra_edit.toPlainText() == '{\n  "depth": 3\n}'
    loaded = widget.config()
    assert loaded.run.extra == {"depth": 3}
    assert loaded.run.max_steps is None
