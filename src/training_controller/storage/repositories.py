"""Repositories for jobs, runs, metrics, checkpoints, schedules and protocol logs."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Any

from training_controller.domain.models import (
    CheckpointRef,
    Job,
    JobConfig,
    MetricPoint,
    Run,
    Schedule,
    ScheduleStatus,
)
from training_controller.domain.states import RunState
from training_controller.storage.database import Database, from_db, to_db, utc_now

TERMINAL_STATE_VALUES = (RunState.STOPPED.value, RunState.COMPLETED.value, RunState.FAILED.value)


def _state_value(state: RunState | str) -> str:
    return state.value if isinstance(state, RunState) else str(state)


def _run_from_row(row: sqlite3.Row) -> Run:
    return Run(
        id=row["id"],
        job_id=row["job_id"],
        parent_run_id=row["parent_run_id"],
        config=JobConfig.model_validate_json(row["config_json"]),
        state=RunState(row["state"]),
        resume_from=row["resume_from"],
        started_at=from_db(row["started_at"]),
        ended_at=from_db(row["ended_at"]) if row["ended_at"] else None,
        exit_reason=row["exit_reason"],
    )


def _job_from_row(row: sqlite3.Row) -> Job:
    return Job(
        id=row["id"],
        name=row["name"],
        config=JobConfig.model_validate_json(row["config_json"]),
        created_at=from_db(row["created_at"]),
    )


def _metric_from_row(row: sqlite3.Row) -> MetricPoint:
    return MetricPoint(
        run_id=row["run_id"],
        global_step=row["global_step"],
        metric_name=row["metric_name"],
        value=row["value"],
        epoch=row["epoch"],
        recorded_at=from_db(row["recorded_at"]),
    )


def _checkpoint_from_row(row: sqlite3.Row) -> CheckpointRef:
    return CheckpointRef(
        run_id=row["run_id"],
        path=row["path"],
        global_step=row["global_step"],
        complete=bool(row["complete"]),
        created_at=from_db(row["created_at"]),
    )


def _schedule_from_row(row: sqlite3.Row) -> Schedule:
    return Schedule(
        id=row["id"],
        job_id=row["job_id"],
        kind=row["kind"],
        run_at=from_db(row["run_at"]),
        status=row["status"],
        force_terminate_on_timeout=bool(row["force_terminate_on_timeout"]),
        result_message=row["result_message"],
        created_at=from_db(row["created_at"]),
        fired_at=from_db(row["fired_at"]) if row["fired_at"] else None,
    )


class JobRepository:
    def __init__(self, db: Database):
        self.db = db

    def create(self, job: Job) -> Job:
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO jobs (id, name, config_json, created_at) VALUES (?, ?, ?, ?)",
                (job.id, job.name, job.config.model_dump_json(), to_db(job.created_at)),
            )
        return job

    def get(self, job_id: str) -> Job | None:
        row = self.db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))
        return _job_from_row(row) if row else None

    def list_all(self) -> list[Job]:
        rows = self.db.query("SELECT * FROM jobs ORDER BY created_at ASC, id ASC")
        return [_job_from_row(row) for row in rows]


class RunRepository:
    def __init__(self, db: Database):
        self.db = db

    def create(self, run: Run) -> Run:
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO runs
                    (id, job_id, parent_run_id, config_json, state, resume_from, started_at, ended_at, exit_reason)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run.id,
                    run.job_id,
                    run.parent_run_id,
                    run.config.model_dump_json(),
                    _state_value(run.state),
                    run.resume_from,
                    to_db(run.started_at),
                    to_db(run.ended_at) if run.ended_at else None,
                    run.exit_reason,
                ),
            )
            self._append_history(conn, run.id, run.state)
        return run

    def get(self, run_id: str) -> Run | None:
        row = self.db.query_one("SELECT * FROM runs WHERE id = ?", (run_id,))
        return _run_from_row(row) if row else None

    def list_by_job(self, job_id: str) -> list[Run]:
        rows = self.db.query(
            "SELECT * FROM runs WHERE job_id = ? ORDER BY started_at DESC, id DESC",
            (job_id,),
        )
        return [_run_from_row(row) for row in rows]

    def latest_by_job(self, job_id: str) -> Run | None:
        row = self.db.query_one(
            "SELECT * FROM runs WHERE job_id = ? ORDER BY started_at DESC, id DESC LIMIT 1",
            (job_id,),
        )
        return _run_from_row(row) if row else None

    def list_all(self, limit: int = 200) -> list[Run]:
        rows = self.db.query(
            "SELECT * FROM runs ORDER BY started_at DESC, id DESC LIMIT ?",
            (limit,),
        )
        return [_run_from_row(row) for row in rows]

    def active(self) -> Run | None:
        placeholders = ",".join("?" for _ in TERMINAL_STATE_VALUES)
        row = self.db.query_one(
            f"SELECT * FROM runs WHERE state NOT IN ({placeholders}) ORDER BY started_at DESC, id DESC LIMIT 1",
            TERMINAL_STATE_VALUES,
        )
        return _run_from_row(row) if row else None

    def update_state(
        self,
        run_id: str,
        state: RunState | str,
        *,
        exit_reason: str | None = None,
        ended_at: datetime | None = None,
    ) -> Run:
        with self.db.transaction() as conn:
            self._apply_state(conn, run_id, state, exit_reason=exit_reason, ended_at=ended_at)
        updated = self.get(run_id)
        assert updated is not None
        return updated

    def save_state_with_checkpoint(
        self,
        run_id: str,
        state: RunState | str,
        checkpoint: CheckpointRef | None = None,
        *,
        exit_reason: str | None = None,
        ended_at: datetime | None = None,
    ) -> Run:
        with self.db.transaction() as conn:
            self._apply_state(conn, run_id, state, exit_reason=exit_reason, ended_at=ended_at)
            if checkpoint is not None:
                self._upsert_checkpoint(conn, run_id, checkpoint)
        updated = self.get(run_id)
        assert updated is not None
        return updated

    def state_history(self, run_id: str) -> list[tuple[RunState, datetime]]:
        rows = self.db.query(
            "SELECT state, recorded_at FROM run_state_history WHERE run_id = ? ORDER BY id ASC",
            (run_id,),
        )
        return [(RunState(row["state"]), from_db(row["recorded_at"])) for row in rows]

    def _apply_state(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        state: RunState | str,
        *,
        exit_reason: str | None,
        ended_at: datetime | None,
    ) -> None:
        cursor = conn.execute(
            """
            UPDATE runs
               SET state = ?,
                   exit_reason = COALESCE(?, exit_reason),
                   ended_at = COALESCE(?, ended_at)
             WHERE id = ?
            """,
            (
                _state_value(state),
                exit_reason,
                to_db(ended_at) if ended_at else None,
                run_id,
            ),
        )
        if cursor.rowcount == 0:
            raise KeyError(run_id)
        self._append_history(conn, run_id, state)

    def _append_history(self, conn: sqlite3.Connection, run_id: str, state: RunState | str) -> None:
        conn.execute(
            "INSERT INTO run_state_history (run_id, state, recorded_at) VALUES (?, ?, ?)",
            (run_id, _state_value(state), to_db(utc_now())),
        )

    def _upsert_checkpoint(self, conn: sqlite3.Connection, run_id: str, checkpoint: CheckpointRef) -> None:
        conn.execute(
            """
            INSERT INTO checkpoints (run_id, path, global_step, complete, created_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(run_id, path) DO UPDATE SET
                global_step = excluded.global_step,
                complete = excluded.complete,
                created_at = excluded.created_at
            """,
            (
                run_id,
                checkpoint.path,
                checkpoint.global_step,
                1 if checkpoint.complete else 0,
                to_db(checkpoint.created_at),
            ),
        )


class MetricRepository:
    def __init__(self, db: Database):
        self.db = db

    def add_many(
        self,
        run_id: str,
        global_step: int,
        metrics: dict[str, float],
        *,
        epoch: int | None = None,
        recorded_at: datetime | None = None,
    ) -> int:
        recorded = to_db(recorded_at or utc_now())
        inserted = 0
        with self.db.transaction() as conn:
            for name, value in metrics.items():
                cursor = conn.execute(
                    """
                    INSERT OR IGNORE INTO metrics (run_id, global_step, metric_name, value, epoch, recorded_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (run_id, global_step, name, float(value), epoch, recorded),
                )
                inserted += cursor.rowcount
        return inserted

    def series(self, run_id: str, metric_name: str = "loss") -> list[MetricPoint]:
        rows = self.db.query(
            """
            SELECT * FROM metrics
             WHERE run_id = ? AND metric_name = ?
             ORDER BY global_step ASC
            """,
            (run_id, metric_name),
        )
        return [_metric_from_row(row) for row in rows]

    def latest(self, run_id: str, metric_name: str = "loss") -> MetricPoint | None:
        row = self.db.query_one(
            """
            SELECT * FROM metrics
             WHERE run_id = ? AND metric_name = ?
             ORDER BY global_step DESC
             LIMIT 1
            """,
            (run_id, metric_name),
        )
        return _metric_from_row(row) if row else None

    def count(self, run_id: str, metric_name: str = "loss") -> int:
        row = self.db.query_one(
            "SELECT COUNT(*) AS total FROM metrics WHERE run_id = ? AND metric_name = ?",
            (run_id, metric_name),
        )
        return int(row["total"]) if row else 0

    def metric_names(self, run_id: str) -> list[str]:
        rows = self.db.query(
            "SELECT DISTINCT metric_name FROM metrics WHERE run_id = ? ORDER BY metric_name ASC",
            (run_id,),
        )
        return [row["metric_name"] for row in rows]


class CheckpointRepository:
    def __init__(self, db: Database):
        self.db = db

    def add(self, run_id: str, checkpoint: CheckpointRef) -> CheckpointRef:
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO checkpoints (run_id, path, global_step, complete, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(run_id, path) DO UPDATE SET
                    global_step = excluded.global_step,
                    complete = excluded.complete,
                    created_at = excluded.created_at
                """,
                (
                    run_id,
                    checkpoint.path,
                    checkpoint.global_step,
                    1 if checkpoint.complete else 0,
                    to_db(checkpoint.created_at),
                ),
            )
        return CheckpointRef(
            run_id=run_id,
            path=checkpoint.path,
            global_step=checkpoint.global_step,
            complete=checkpoint.complete,
            created_at=checkpoint.created_at,
        )

    def latest_complete(self, run_id: str) -> CheckpointRef | None:
        row = self.db.query_one(
            """
            SELECT * FROM checkpoints
             WHERE run_id = ? AND complete = 1
             ORDER BY global_step DESC, created_at DESC
             LIMIT 1
            """,
            (run_id,),
        )
        return _checkpoint_from_row(row) if row else None

    def latest_complete_for_job(self, job_id: str) -> CheckpointRef | None:
        row = self.db.query_one(
            """
            SELECT c.* FROM checkpoints c
              JOIN runs r ON r.id = c.run_id
             WHERE r.job_id = ? AND c.complete = 1
             ORDER BY r.started_at DESC, c.created_at DESC, c.global_step DESC
             LIMIT 1
            """,
            (job_id,),
        )
        return _checkpoint_from_row(row) if row else None

    def list_for_run(self, run_id: str) -> list[CheckpointRef]:
        rows = self.db.query(
            "SELECT * FROM checkpoints WHERE run_id = ? ORDER BY global_step ASC, created_at ASC",
            (run_id,),
        )
        return [_checkpoint_from_row(row) for row in rows]


class ScheduleRepository:
    def __init__(self, db: Database):
        self.db = db

    def create(self, schedule: Schedule) -> Schedule:
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO schedules
                    (id, job_id, kind, run_at, status, force_terminate_on_timeout,
                     result_message, created_at, fired_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    schedule.id,
                    schedule.job_id,
                    schedule.kind,
                    to_db(schedule.run_at),
                    schedule.status,
                    1 if schedule.force_terminate_on_timeout else 0,
                    schedule.result_message,
                    to_db(schedule.created_at),
                    to_db(schedule.fired_at) if schedule.fired_at else None,
                ),
            )
        return schedule

    def get(self, schedule_id: str) -> Schedule | None:
        row = self.db.query_one("SELECT * FROM schedules WHERE id = ?", (schedule_id,))
        return _schedule_from_row(row) if row else None

    def list_pending(self) -> list[Schedule]:
        rows = self.db.query("SELECT * FROM schedules WHERE status = 'pending' ORDER BY run_at ASC, id ASC")
        return [_schedule_from_row(row) for row in rows]

    def list_by_job(self, job_id: str) -> list[Schedule]:
        rows = self.db.query(
            "SELECT * FROM schedules WHERE job_id = ? ORDER BY run_at DESC, id ASC",
            (job_id,),
        )
        return [_schedule_from_row(row) for row in rows]

    def list_all(self, limit: int = 100) -> list[Schedule]:
        rows = self.db.query(
            "SELECT * FROM schedules ORDER BY created_at DESC, id ASC LIMIT ?",
            (limit,),
        )
        return [_schedule_from_row(row) for row in rows]

    def update_status(
        self,
        schedule_id: str,
        status: ScheduleStatus,
        *,
        result_message: str | None = None,
        fired_at: datetime | None = None,
    ) -> Schedule:
        with self.db.transaction() as conn:
            cursor = conn.execute(
                """
                UPDATE schedules
                   SET status = ?,
                       result_message = COALESCE(?, result_message),
                       fired_at = COALESCE(?, fired_at)
                 WHERE id = ?
                """,
                (status, result_message, to_db(fired_at) if fired_at else None, schedule_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(schedule_id)
        updated = self.get(schedule_id)
        assert updated is not None
        return updated


class TaskRepository:
    """Membership and order of the current, user-managed task list."""

    _POSITION_OFFSET = 1_000_000

    def __init__(self, db: Database):
        self.db = db

    def create(self, job: Job) -> Job:
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO jobs (id, name, config_json, created_at) VALUES (?, ?, ?, ?)",
                (job.id, job.name, job.config.model_dump_json(), to_db(job.created_at)),
            )
            row = conn.execute(
                "SELECT COALESCE(MAX(position), -1) + 1 AS next_position FROM task_list"
            ).fetchone()
            conn.execute(
                "INSERT INTO task_list (job_id, position, added_at) VALUES (?, ?, ?)",
                (job.id, int(row["next_position"]), to_db(utc_now())),
            )
        return job

    def list_all(self) -> list[Job]:
        rows = self.db.query(
            """
            SELECT j.* FROM task_list t
              JOIN jobs j ON j.id = t.job_id
             ORDER BY t.position ASC
            """
        )
        return [_job_from_row(row) for row in rows]

    def get(self, task_id: str) -> Job | None:
        row = self.db.query_one(
            """
            SELECT j.* FROM task_list t
              JOIN jobs j ON j.id = t.job_id
             WHERE t.job_id = ?
            """,
            (task_id,),
        )
        return _job_from_row(row) if row else None

    def contains(self, task_id: str) -> bool:
        return (
            self.db.query_one("SELECT 1 FROM task_list WHERE job_id = ?", (task_id,)) is not None
        )

    def update(self, task_id: str, *, name: str, config: JobConfig) -> Job:
        with self.db.transaction() as conn:
            cursor = conn.execute(
                "UPDATE jobs SET name = ?, config_json = ? WHERE id = ?",
                (name, config.model_dump_json(), task_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(task_id)
        updated = self.db.query_one("SELECT * FROM jobs WHERE id = ?", (task_id,))
        assert updated is not None
        return _job_from_row(updated)

    def remove(self, task_id: str) -> None:
        with self.db.transaction() as conn:
            cursor = conn.execute("DELETE FROM task_list WHERE job_id = ?", (task_id,))
            if cursor.rowcount == 0:
                raise KeyError(task_id)

    def move(self, task_id: str, offset: int) -> list[Job]:
        if offset not in (-1, 1):
            raise ValueError("offset must be -1 or 1")
        with self.db.transaction() as conn:
            order = self._ordered_ids(conn)
            try:
                index = order.index(task_id)
            except ValueError:
                raise KeyError(task_id) from None
            target = index + offset
            if target < 0 or target >= len(order):
                raise IndexError(task_id)
            order[index], order[target] = order[target], order[index]
            self._rewrite_order(conn, order)
        return self.list_all()

    def promote(self, task_id: str) -> list[Job]:
        with self.db.transaction() as conn:
            order = self._ordered_ids(conn)
            if task_id not in order:
                raise KeyError(task_id)
            reordered = [task_id] + [item for item in order if item != task_id]
            self._rewrite_order(conn, reordered)
        return self.list_all()

    def has_pending_schedule(self, task_id: str) -> bool:
        row = self.db.query_one(
            "SELECT 1 FROM schedules WHERE job_id = ? AND status = 'pending' LIMIT 1",
            (task_id,),
        )
        return row is not None

    @staticmethod
    def _ordered_ids(conn: sqlite3.Connection) -> list[str]:
        rows = conn.execute("SELECT job_id FROM task_list ORDER BY position ASC").fetchall()
        return [row["job_id"] for row in rows]

    def _rewrite_order(self, conn: sqlite3.Connection, order: list[str]) -> None:
        conn.execute(
            "UPDATE task_list SET position = position + ?",
            (self._POSITION_OFFSET,),
        )
        for position, job_id in enumerate(order):
            conn.execute(
                "UPDATE task_list SET position = ? WHERE job_id = ?",
                (position, job_id),
            )


class ProtocolLogRepository:
    def __init__(self, db: Database):
        self.db = db

    def append(
        self,
        run_id: str,
        direction: str,
        seq: int,
        message: dict[str, Any],
        *,
        logged_at: datetime | None = None,
    ) -> bool:
        with self.db.transaction() as conn:
            cursor = conn.execute(
                """
                INSERT OR IGNORE INTO protocol_log
                    (run_id, direction, seq, message_json, logged_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    direction,
                    seq,
                    json.dumps(message, ensure_ascii=False, separators=(",", ":")),
                    to_db(logged_at or utc_now()),
                ),
            )
            return cursor.rowcount > 0

    def list_messages(self, run_id: str) -> list[str]:
        rows = self.db.query(
            "SELECT message_json FROM protocol_log WHERE run_id = ? ORDER BY id ASC",
            (run_id,),
        )
        return [row["message_json"] for row in rows]
