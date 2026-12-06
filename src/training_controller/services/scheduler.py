"""One-shot start/stop schedules; APScheduler triggers, RunService executes."""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any

from apscheduler.schedulers.background import BackgroundScheduler
from PySide6.QtCore import QObject, Qt, Signal

from training_controller.domain.models import Schedule, ensure_utc, utc_now
from training_controller.domain.states import RunState
from training_controller.protocol.messages import ERROR_INVALID_CONFIG, ERROR_INVALID_STATE
from training_controller.services.run_service import RunService, RunServiceError
from training_controller.storage.database import Database
from training_controller.storage.repositories import (
    JobRepository,
    RunRepository,
    ScheduleRepository,
)


class ScheduleServiceError(Exception):
    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None):
        self.code = code
        self.message = message
        self.details = details or {}
        super().__init__(f"{code}: {message}")


class ScheduleService(QObject):
    dispatch_requested = Signal(str)
    schedule_changed = Signal(str, object)
    force_terminated = Signal(str, str)
    stop_timeout = Signal(str, str)

    def __init__(
        self,
        db: Database,
        run_service: RunService,
        *,
        scheduler: Any | None = None,
        clock=utc_now,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.run_service = run_service
        self.schedules = ScheduleRepository(db)
        self.jobs = JobRepository(db)
        self.runs = RunRepository(db)
        self._clock = clock
        self._lock = threading.RLock()
        self._stop_requests: dict[str, str] = {}

        self._owns_scheduler = scheduler is None
        self._scheduler = scheduler if scheduler is not None else BackgroundScheduler(timezone=timezone.utc)
        self._shutdown = False
        if self._owns_scheduler:
            self._scheduler.start()

        self.dispatch_requested.connect(self._deliver, Qt.ConnectionType.QueuedConnection)
        run_service.stop_timeout.connect(self._on_stop_timeout)
        run_service.run_finished.connect(self._on_run_finished)

    # --- creation, cancellation, restore ----------------------------------

    def create(self, schedule: Schedule) -> str:
        if schedule.status != "pending":
            raise ScheduleServiceError(ERROR_INVALID_CONFIG, "new schedules must start as pending")
        if not self.run_service.task_exists(schedule.job_id):
            raise ScheduleServiceError(
                ERROR_INVALID_CONFIG,
                f"job {schedule.job_id!r} is not in the current task list",
                {"job_id": schedule.job_id},
            )

        with self._lock:
            self.schedules.create(schedule)
            if ensure_utc(schedule.run_at) <= self._clock():
                self._finish(
                    schedule.id,
                    "missed",
                    "missed: scheduled time had already passed",
                    fired_at=self._clock(),
                )
            else:
                self._schedule_job(schedule)
                self._emit(schedule.id)
        return schedule.id

    def cancel(self, schedule_id: str) -> Schedule:
        with self._lock:
            schedule = self.schedules.get(schedule_id)
            if schedule is None:
                raise ScheduleServiceError(ERROR_INVALID_STATE, f"unknown schedule {schedule_id!r}")
            if schedule.status != "pending":
                raise ScheduleServiceError(
                    ERROR_INVALID_STATE,
                    f"cannot cancel a {schedule.status} schedule",
                )
            self._remove_job(schedule_id)
            return self._finish(schedule_id, "cancelled", "cancelled by user")

    def restore_pending(self) -> list[str]:
        restored: list[str] = []
        now = self._clock()
        with self._lock:
            for schedule in self.schedules.list_pending():
                if ensure_utc(schedule.run_at) <= now:
                    self._finish(
                        schedule.id,
                        "missed",
                        "missed: scheduled time passed while the controller was not running",
                        fired_at=now,
                    )
                else:
                    self._schedule_job(schedule)
                    restored.append(schedule.id)
        return restored

    # --- execution --------------------------------------------------------

    def dispatch(self, schedule_id: str) -> Schedule:
        with self._lock:
            schedule = self.schedules.get(schedule_id)
            if schedule is None:
                raise ScheduleServiceError(ERROR_INVALID_STATE, f"unknown schedule {schedule_id!r}")
            if schedule.status != "pending":
                return schedule

            self.schedules.update_status(schedule_id, "running", fired_at=self._clock())
            self._emit(schedule_id)
            if schedule.kind == "start":
                return self._dispatch_start(schedule)
            return self._dispatch_stop(schedule)

    def _dispatch_start(self, schedule: Schedule) -> Schedule:
        active = self.run_service.active_run()
        if active is not None:
            return self._finish(
                schedule.id,
                "skipped",
                f"another active run exists: {active.id}",
            )
        if not self.run_service.task_exists(schedule.job_id):
            return self._finish(
                schedule.id,
                "skipped",
                "target job is not in the current task list",
            )
        try:
            self.run_service.promote_task(schedule.job_id)
        except RunServiceError as exc:
            return self._finish(schedule.id, "failed", f"{exc.code}: {exc.message}")
        except Exception as exc:
            return self._finish(schedule.id, "failed", f"failed to promote task: {exc}")
        try:
            run_id = self.run_service.start(schedule.job_id)
        except RunServiceError as exc:
            return self._finish(schedule.id, "failed", f"{exc.code}: {exc.message}")
        except Exception as exc:
            return self._finish(schedule.id, "failed", f"failed to start: {exc}")
        return self._finish(schedule.id, "succeeded", f"started run {run_id}")

    def _dispatch_stop(self, schedule: Schedule) -> Schedule:
        if not self.run_service.task_exists(schedule.job_id):
            return self._finish(
                schedule.id,
                "skipped",
                "target job is not in the current task list",
            )
        active = self.run_service.active_run()
        if active is not None and active.job_id == schedule.job_id:
            try:
                self.run_service.stop(active.id, reason="scheduled stop")
            except RunServiceError as exc:
                return self._finish(schedule.id, "failed", f"{exc.code}: {exc.message}")
            self._stop_requests[active.id] = schedule.id
            return self._finish(schedule.id, "succeeded", f"stop requested for run {active.id}")

        if self.jobs.get(schedule.job_id) is None:
            return self._finish(schedule.id, "failed", "job no longer exists")

        runs = self.runs.list_by_job(schedule.job_id)
        if not runs:
            return self._finish(schedule.id, "failed", "job has no runs to stop")
        latest = runs[0]
        if latest.state is RunState.FAILED:
            return self._finish(
                schedule.id,
                "failed",
                f"latest run failed: {latest.exit_reason or 'unknown reason'}",
            )
        return self._finish(
            schedule.id,
            "skipped",
            f"no active run for job (latest state {latest.state.value})",
        )

    # --- stop timeout and force authorization -----------------------------

    def _on_stop_timeout(self, run_id: str) -> None:
        with self._lock:
            schedule_id = self._stop_requests.pop(run_id, None)
            if schedule_id is None:
                return
            schedule = self.schedules.get(schedule_id)
            if schedule is None:
                return

            if schedule.force_terminate_on_timeout:
                try:
                    self.run_service.force_terminate(run_id)
                except RunServiceError as exc:
                    updated = self.schedules.update_status(
                        schedule_id,
                        "failed",
                        result_message=f"force terminate failed: {exc.message}",
                    )
                    self.schedule_changed.emit(schedule_id, updated)
                    return
                updated = self.schedules.update_status(
                    schedule_id,
                    "succeeded",
                    result_message=f"stop requested; force terminated after timeout (run {run_id})",
                )
                self.force_terminated.emit(schedule_id, run_id)
            else:
                updated = self.schedules.update_status(
                    schedule_id,
                    "succeeded",
                    result_message=f"stop requested; timed out waiting for cooperative stop (run {run_id})",
                )
                self.stop_timeout.emit(schedule_id, run_id)
            self.schedule_changed.emit(schedule_id, updated)

    def _on_run_finished(self, run_id: str, state: object) -> None:
        with self._lock:
            self._stop_requests.pop(run_id, None)

    # --- internals --------------------------------------------------------

    def _schedule_job(self, schedule: Schedule) -> None:
        self._scheduler.add_job(
            self._fire_schedule,
            "date",
            run_date=schedule.run_at,
            id=schedule.id,
            kwargs={"schedule_id": schedule.id},
            replace_existing=True,
            name=f"training-schedule:{schedule.id}",
        )

    def _remove_job(self, schedule_id: str) -> None:
        try:
            self._scheduler.remove_job(schedule_id)
        except Exception:
            pass

    def _fire_schedule(self, schedule_id: str) -> None:
        self.dispatch_requested.emit(schedule_id)

    def _deliver(self, schedule_id: str) -> None:
        try:
            self.dispatch(schedule_id)
        except Exception as exc:
            # A queued slot must not raise into the Qt event loop; persist the failure instead.
            try:
                self._finish(schedule_id, "failed", f"dispatch error: {exc}")
            except Exception:
                pass

    def _finish(
        self,
        schedule_id: str,
        status: str,
        message: str,
        *,
        fired_at: datetime | None = None,
    ) -> Schedule:
        updated = self.schedules.update_status(
            schedule_id,
            status,
            result_message=message,
            fired_at=fired_at,
        )
        self.schedule_changed.emit(schedule_id, updated)
        return updated

    def _emit(self, schedule_id: str) -> None:
        schedule = self.schedules.get(schedule_id)
        if schedule is not None:
            self.schedule_changed.emit(schedule_id, schedule)

    def dispose(self) -> None:
        if self._owns_scheduler and not self._shutdown:
            self._shutdown = True
            try:
                self._scheduler.shutdown(wait=False)
            except Exception:
                pass
