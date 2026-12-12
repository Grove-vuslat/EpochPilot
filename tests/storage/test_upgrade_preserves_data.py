"""Overwriting an install must keep the existing database content intact."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from training_controller.domain.models import JobConfig, RunConfig
from training_controller.services.run_service import RunService
from training_controller.storage.database import SCHEMA_SQL, SCHEMA_VERSION, Database

JOB_ID = "job-1"
RUN_ID = "run-1"
STARTED = "2026-12-01T00:00:00.000000+00:00"
CONFIG = JobConfig(
    interpreter="python",
    script="train.py",
    working_dir="D:/work",
    run=RunConfig(
        learning_rate=0.001,
        loss_function="mse",
        batch_size=8,
        epochs=2,
    ),
)


def _build_db(path: Path, user_version: int) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA_SQL)
    conn.execute(f"PRAGMA user_version = {user_version}")
    conn.execute(
        "INSERT INTO jobs (id, name, config_json, created_at) VALUES (?, ?, ?, ?)",
        (JOB_ID, "control task", CONFIG.model_dump_json(), STARTED),
    )
    conn.execute(
        "INSERT INTO runs (id, job_id, config_json, state, started_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (RUN_ID, JOB_ID, CONFIG.model_dump_json(), "running", STARTED),
    )
    conn.execute(
        "INSERT INTO metrics (run_id, global_step, metric_name, value, epoch, recorded_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (RUN_ID, 1, "loss", 0.5, 1, STARTED),
    )
    conn.execute(
        "INSERT INTO checkpoints (run_id, path, global_step, complete, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (RUN_ID, "D:/ckpt/step-1.pt", 1, 1, STARTED),
    )
    conn.execute(
        "INSERT INTO task_list (job_id, position, added_at) VALUES (?, ?, ?)",
        (JOB_ID, 0, STARTED),
    )
    conn.commit()
    conn.close()


def test_initialize_preserves_rows_and_task_order(tmp_path: Path) -> None:
    path = tmp_path / "controller.db"
    _build_db(path, SCHEMA_VERSION)

    db = Database(path)
    try:
        db.initialize()

        assert db.schema_version == SCHEMA_VERSION
        for table in ("jobs", "runs", "metrics", "checkpoints", "task_list"):
            row = db.query_one(f"SELECT COUNT(*) AS n FROM {table}")
            assert row["n"] == 1, table

        job = db.query_one("SELECT name, created_at FROM jobs WHERE id = ?", (JOB_ID,))
        assert job["name"] == "control task"
        assert job["created_at"] == STARTED

        run = db.query_one("SELECT state, started_at FROM runs WHERE id = ?", (RUN_ID,))
        assert run["state"] == "running"
        assert run["started_at"] == STARTED

        metric = db.query_one("SELECT value, epoch FROM metrics WHERE run_id = ?", (RUN_ID,))
        assert metric["value"] == pytest.approx(0.5)
        assert metric["epoch"] == 1

        checkpoint = db.query_one("SELECT path FROM checkpoints WHERE run_id = ?", (RUN_ID,))
        assert checkpoint["path"] == "D:/ckpt/step-1.pt"

        task = db.query_one("SELECT position FROM task_list WHERE job_id = ?", (JOB_ID,))
        assert task["position"] == 0

        tasks = RunService(db).list_tasks()
        assert [t.id for t in tasks] == [JOB_ID]
    finally:
        db.close()


def test_newer_schema_is_still_refused(tmp_path: Path) -> None:
    path = tmp_path / "future.db"
    _build_db(path, SCHEMA_VERSION + 1)

    db = Database(path)
    try:
        with pytest.raises(RuntimeError):
            db.initialize()
    finally:
        db.close()
