from __future__ import annotations

from pathlib import Path

from training_controller.domain.models import Job, JobConfig, RunConfig
from training_controller.ui.task_list import TaskListWidget


def make_job(name: str, script: str = "train.py") -> Job:
    return Job(
        name=name,
        config=JobConfig(
            interpreter="python",
            script=script,
            working_dir="C:/work",
            run=RunConfig(
                learning_rate=0.01,
                loss_function="mse",
                batch_size=4,
                epochs=1,
                max_steps=100,
                seed=1,
            ),
        ),
    )


def test_task_list_marks_first_and_tracks_selection(qtbot):
    jobs = [make_job("first"), make_job("second")]
    widget = TaskListWidget()
    qtbot.addWidget(widget)
    widget.set_tasks(
        jobs,
        statuses={jobs[0].id: "已停止"},
        active_task_id=None,
        order_locked=False,
    )

    assert widget.table.rowCount() == 2
    assert widget.table.item(0, 0).text().startswith("#1")
    assert widget.selected_task_id() == jobs[0].id
    widget.select_task(jobs[1].id)
    assert widget.selected_task_id() == jobs[1].id


def test_task_list_locks_active_order_and_mutations(qtbot):
    jobs = [make_job("first"), make_job("second")]
    widget = TaskListWidget()
    qtbot.addWidget(widget)
    widget.set_tasks(
        jobs,
        statuses={},
        active_task_id=jobs[0].id,
        order_locked=True,
    )
    widget.select_task(jobs[0].id)

    assert not widget.up_button.isEnabled()
    assert not widget.down_button.isEnabled()
    assert not widget.update_button.isEnabled()
    assert not widget.delete_button.isEnabled()


def test_task_list_emits_load_and_move_intents(qtbot):
    jobs = [make_job("first"), make_job("second")]
    widget = TaskListWidget()
    qtbot.addWidget(widget)
    widget.set_tasks(jobs, statuses={}, active_task_id=None, order_locked=False)

    loaded: list[str] = []
    moved: list[tuple[str, int]] = []
    widget.load_requested.connect(loaded.append)
    widget.move_requested.connect(lambda task_id, offset: moved.append((task_id, offset)))

    widget.select_task(jobs[1].id)
    widget.load_button.click()
    widget.up_button.click()

    assert loaded == [jobs[1].id]
    assert moved == [(jobs[1].id, -1)]


def test_task_list_shows_script_name_and_empty_state(qtbot):
    widget = TaskListWidget()
    qtbot.addWidget(widget)
    widget.set_tasks([], statuses={}, active_task_id=None, order_locked=False)
    assert widget.table.rowCount() == 0
    assert not widget.load_button.isEnabled()

    job = make_job("named", script="C:/work/custom_train.py")
    widget.set_tasks([job], statuses={}, active_task_id=None, order_locked=False)
    assert widget.table.item(0, 2).text() == Path(job.config.script).name
    assert widget.table.item(0, 2).toolTip() == job.config.script
