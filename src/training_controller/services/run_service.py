"""RunService: the single owner of training-run lifecycle transitions."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from PySide6.QtCore import QObject, QTimer, Signal

from training_controller.domain.models import CheckpointRef, Job, JobConfig, Run
from training_controller.domain.states import (
    SELF_EVENT_STATES,
    InvalidTransition,
    RunState,
    is_terminal,
    transition,
)
from training_controller.process.session import ProcessSession
from training_controller.protocol.messages import (
    ERROR_CHECKPOINT_INVALID,
    ERROR_CHECKPOINT_NOT_FOUND,
    ERROR_HEARTBEAT_TIMEOUT,
    ERROR_INTERNAL,
    ERROR_INVALID_CONFIG,
    ERROR_INVALID_STATE,
    ERROR_PROTOCOL,
    ERROR_TRAINING_ERROR,
    ERROR_UNSUPPORTED_VERSION,
    PROTOCOL_VERSION,
    SUPPORTED_PROTOCOL_VERSIONS,
    Command,
    Event,
)
from training_controller.services.estimator import Estimate, ProgressSample, TimeEstimator
from training_controller.storage.database import Database, utc_now
from training_controller.storage.repositories import (
    CheckpointRepository,
    JobRepository,
    MetricRepository,
    ProtocolLogRepository,
    RunRepository,
    ScheduleRepository,
    TaskRepository,
)

STOP_TIMEOUT_MS = 60_000
STOPPABLE_STATES = frozenset(
    {
        RunState.STARTING,
        RunState.RUNNING,
        RunState.PAUSING,
        RunState.PAUSED,
        RunState.RESUMING,
    }
)


class RunServiceError(Exception):
    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None):
        self.code = code
        self.message = message
        self.details = details or {}
        super().__init__(f"{code}: {message}")


@dataclass
class _ActiveRun:
    run_id: str
    job_id: str
    session: Any
    stop_timer: QTimer
    expected_min_step: int | None = None
    last_seq: dict[str | None, int] = field(default_factory=dict)


class RunService(QObject):
    run_state_changed = Signal(str, object)
    run_finished = Signal(str, object)
    error_occurred = Signal(str, str, str)
    checkpoint_changed = Signal(str, object)
    metric_received = Signal(str, int, object)
    progress_received = Signal(str, object)
    estimate_changed = Signal(str, object)
    log_received = Signal(str, str)
    stop_timeout = Signal(str)
    run_session_closed = Signal(str)

    def __init__(
        self,
        db: Database,
        *,
        session_factory: Callable[[str], ProcessSession] | None = None,
        stop_timeout_ms: int = STOP_TIMEOUT_MS,
        clock: Callable[[], datetime] = utc_now,
        estimator: TimeEstimator | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.jobs = JobRepository(db)
        self.runs = RunRepository(db)
        self.metrics = MetricRepository(db)
        self.checkpoints = CheckpointRepository(db)
        self.protocol = ProtocolLogRepository(db)
        self.tasks = TaskRepository(db)
        self.schedules = ScheduleRepository(db)
        self.estimator = estimator or TimeEstimator(clock=clock)
        self._session_factory = session_factory or (lambda run_id: ProcessSession(run_id))
        self._stop_timeout_ms = stop_timeout_ms
        self._clock = clock
        self._monotonic = monotonic
        self._active: _ActiveRun | None = None
        self._seq: dict[str, int] = {}
        self._pending: dict[str, str] = {}

    # --- public lifecycle -------------------------------------------------

    def create_job(self, config: JobConfig, name: str | None = None) -> str:
        job = Job(
            name=name if name is not None else (Path(config.script).stem or "job"),
            config=config,
        )
        self.jobs.create(job)
        return job.id

    def add_task(self, config: JobConfig, name: str | None = None) -> str:
        job = Job(
            name=name if name is not None else (Path(config.script).stem or "task"),
            config=config,
        )
        self.tasks.create(job)
        return job.id

    def list_tasks(self) -> list[Job]:
        return self.tasks.list_all()

    def first_task(self) -> Job | None:
        tasks = self.tasks.list_all()
        return tasks[0] if tasks else None

    def task_exists(self, task_id: str) -> bool:
        return self.tasks.contains(task_id)

    def update_task(
        self,
        task_id: str,
        config: JobConfig,
        name: str | None = None,
    ) -> Job:
        task = self.tasks.get(task_id)
        if task is None:
            raise RunServiceError(
                ERROR_INVALID_CONFIG,
                f"task {task_id!r} is not in the current task list",
            )
        if self._active is not None and self._active.job_id == task_id:
            raise RunServiceError(
                ERROR_INVALID_STATE,
                "cannot update the active task while its session is open",
            )
        return self.tasks.update(
            task_id,
            name=name if name is not None else task.name,
            config=config,
        )

    def remove_task(self, task_id: str) -> None:
        if not self.tasks.contains(task_id):
            raise RunServiceError(
                ERROR_INVALID_CONFIG,
                f"task {task_id!r} is not in the current task list",
            )
        if self._active is not None and self._active.job_id == task_id:
            raise RunServiceError(
                ERROR_INVALID_STATE,
                "cannot remove the active task while its session is open",
            )
        if self.tasks.has_pending_schedule(task_id):
            raise RunServiceError(
                ERROR_INVALID_STATE,
                "cancel pending schedules for this task before removing it",
            )
        self.tasks.remove(task_id)

    def move_task(self, task_id: str, offset: int) -> list[Job]:
        self._require_order_unlocked()
        if not self.tasks.contains(task_id):
            raise RunServiceError(
                ERROR_INVALID_CONFIG,
                f"task {task_id!r} is not in the current task list",
            )
        try:
            return self.tasks.move(task_id, offset)
        except IndexError:
            raise RunServiceError(
                ERROR_INVALID_STATE,
                "task cannot move beyond the list boundary",
            ) from None

    def promote_task(self, task_id: str) -> list[Job]:
        self._require_order_unlocked()
        if not self.tasks.contains(task_id):
            raise RunServiceError(
                ERROR_INVALID_CONFIG,
                f"task {task_id!r} is not in the current task list",
            )
        return self.tasks.promote(task_id)

    def task_continue_eligible(self, task_id: str) -> bool:
        if self._active is not None or not self.tasks.contains(task_id):
            return False
        latest = self.runs.latest_by_job(task_id)
        if latest is None or latest.state not in (RunState.STOPPED, RunState.COMPLETED):
            return False
        checkpoint = self.checkpoints.latest_complete_for_job(task_id)
        if checkpoint is None:
            return False
        path = Path(checkpoint.path)
        return path.is_absolute() and path.exists()

    def start(self, job_id: str) -> str:
        job = self.jobs.get(job_id)
        if job is None:
            raise RunServiceError(ERROR_INVALID_STATE, f"unknown job {job_id!r}")
        self._require_no_active_run()
        self._require_first_task(job_id)
        return self._start_run(job, resume_checkpoint=None)

    def continue_job(self, job_id: str) -> str:
        job = self.jobs.get(job_id)
        if job is None:
            raise RunServiceError(ERROR_INVALID_STATE, f"unknown job {job_id!r}")
        self._require_no_active_run()
        self._require_first_task(job_id)
        checkpoint = self.checkpoints.latest_complete_for_job(job_id)
        if checkpoint is None:
            raise RunServiceError(
                ERROR_CHECKPOINT_NOT_FOUND,
                "job has no complete checkpoint to resume from",
                {"job_id": job_id},
            )
        path = Path(checkpoint.path)
        if not path.is_absolute() or not path.exists():
            raise RunServiceError(
                ERROR_CHECKPOINT_NOT_FOUND,
                f"checkpoint file is missing: {path}",
                {"job_id": job_id, "path": str(path)},
            )
        return self._start_run(job, resume_checkpoint=checkpoint)

    def pause(self, run_id: str) -> None:
        active = self._require_active(run_id)
        run = self.runs.get(run_id)
        if run is None or run.state is not RunState.RUNNING:
            raise RunServiceError(ERROR_INVALID_STATE, f"cannot pause a run in state {run.state if run else 'missing'}")
        self._advance(run_id, "pause")
        self._send(run_id, "pause", {})

    def resume(self, run_id: str) -> None:
        self._require_active(run_id)
        run = self.runs.get(run_id)
        if run is None or run.state is not RunState.PAUSED:
            raise RunServiceError(ERROR_INVALID_STATE, f"cannot resume a run in state {run.state if run else 'missing'}")
        self._advance(run_id, "resume")
        self._send(run_id, "resume", {})

    def stop(self, run_id: str, reason: str = "user") -> None:
        active = self._require_active(run_id)
        run = self.runs.get(run_id)
        if run is None or run.state not in STOPPABLE_STATES:
            raise RunServiceError(ERROR_INVALID_STATE, f"cannot stop a run in state {run.state if run else 'missing'}")
        if not reason:
            raise RunServiceError(ERROR_INVALID_STATE, "stop reason must not be empty")
        self._advance(run_id, "stop")
        self._send(run_id, "stop", {"reason": reason})
        if self._stop_timeout_ms > 0:
            active.stop_timer.start(self._stop_timeout_ms)

    def estimate(self, run_id: str) -> Estimate | None:
        return self.estimator.estimate(run_id)

    def active_run(self) -> Run | None:
        if self._active is None:
            return None
        return self.runs.get(self._active.run_id)

    def force_terminate(self, run_id: str) -> None:
        """Forced kill, allowed only after explicit user or pre-authorized schedule consent."""
        active = self._require_active(run_id)
        active.stop_timer.stop()
        active.session.terminate_confirmed()
        run = self.runs.get(run_id)
        if run is not None and not is_terminal(run.state):
            self._fail(
                run_id,
                ERROR_INTERNAL,
                "training process was force terminated",
                exit_reason="force terminated (user authorized)",
            )

    def dispose(self) -> None:
        if self._active is not None:
            self._active.stop_timer.stop()
            try:
                self._active.session.dispose()
            finally:
                self._active = None

    # --- start plumbing ---------------------------------------------------

    def _require_no_active_run(self) -> None:
        if self._active is not None:
            raise RunServiceError(
                ERROR_INVALID_STATE,
                f"run {self._active.run_id} is still active; one run at a time in V1",
            )

    def _require_first_task(self, job_id: str) -> None:
        first = self.first_task()
        if first is None or first.id != job_id:
            raise RunServiceError(
                ERROR_INVALID_CONFIG,
                "only the first task in the current task list can be started or continued",
                {"job_id": job_id},
            )

    def _require_order_unlocked(self) -> None:
        if self._active is not None:
            raise RunServiceError(
                ERROR_INVALID_STATE,
                "task order is locked until the active session closes",
            )

    def _start_run(self, job: Job, resume_checkpoint: CheckpointRef | None) -> str:
        run = Run(
            job_id=job.id,
            parent_run_id=resume_checkpoint.run_id if resume_checkpoint else None,
            config=job.config,
            state=RunState.CONNECTING,
            resume_from=resume_checkpoint.path if resume_checkpoint else None,
            started_at=self._clock(),
        )
        self.runs.create(run)

        timer = QTimer(self)
        timer.setSingleShot(True)
        active = _ActiveRun(
            run_id=run.id,
            job_id=job.id,
            session=None,
            stop_timer=timer,
            expected_min_step=resume_checkpoint.global_step if resume_checkpoint else None,
        )

        session = self._session_factory(run.id)
        active.session = session
        session.event_received.connect(lambda event, rid=run.id: self._on_event(rid, event))
        session.stderr_received.connect(lambda text, rid=run.id: self.log_received.emit(rid, text))
        session.process_exited.connect(lambda code, rid=run.id: self._on_process_exited(rid, code))
        session.transport_error.connect(lambda message, rid=run.id: self._on_transport_error(rid, message))
        session.handshake_timeout.connect(lambda rid=run.id: self._on_handshake_timeout(rid))
        timer.timeout.connect(lambda rid=run.id: self._on_stop_timeout(rid))

        self._active = active
        self._seq[run.id] = 0
        self.run_state_changed.emit(run.id, RunState.CONNECTING)
        try:
            session.start(job.config.interpreter, job.config.script, job.config.working_dir, job.config.env)
        except Exception as exc:
            self._fail(run.id, ERROR_INTERNAL, f"failed to start process: {exc}")
            raise RunServiceError(ERROR_INTERNAL, f"failed to start process: {exc}") from exc
        return run.id

    # --- session signal routing -------------------------------------------

    def _on_event(self, run_id: str, event: Event) -> None:
        active = self._active
        if active is None or active.run_id != run_id:
            return
        if event.run_id is not None and event.run_id != run_id:
            self._emit_error(
                run_id,
                ERROR_PROTOCOL,
                f"ignored late event for run {event.run_id!r}; active run is {run_id!r}",
            )
            return

        self.protocol.append(run_id, "in", event.seq, event.model_dump(mode="json"))

        last = active.last_seq.get(event.run_id, 0)
        if event.seq <= last:
            return
        active.last_seq[event.run_id] = event.seq

        handler = getattr(self, f"_handle_{event.name}", None)
        if handler is not None:
            handler(run_id, event)

    def _on_process_exited(self, run_id: str, exit_code: int) -> None:
        active = self._active
        if active is None or active.run_id != run_id:
            return
        active.stop_timer.stop()

        run = self.runs.get(run_id)
        if run is not None and not is_terminal(run.state):
            if active.session.forced:
                reason = "force terminated (user authorized)"
            elif run.state is RunState.STOPPING:
                reason = f"process exited with code {exit_code} before stopped event"
            else:
                reason = f"process exited unexpectedly with code {exit_code}"
            self._fail(run_id, ERROR_PROTOCOL, reason, exit_reason=reason)

        try:
            active.session.dispose()
        finally:
            self._active = None
            self.run_session_closed.emit(run_id)

    def _on_transport_error(self, run_id: str, message: str) -> None:
        code, separator, text = message.partition(": ")
        self._emit_error(run_id, code if separator else ERROR_PROTOCOL, text or message)

    def _on_handshake_timeout(self, run_id: str) -> None:
        run = self.runs.get(run_id)
        if run is not None and not is_terminal(run.state) and run.state is RunState.CONNECTING:
            self._fail(run_id, ERROR_PROTOCOL, "training process did not send hello in time")

    def _on_stop_timeout(self, run_id: str) -> None:
        run = self.runs.get(run_id)
        if run is not None and run.state is RunState.STOPPING:
            self.stop_timeout.emit(run_id)

    # --- event handlers ---------------------------------------------------

    def _handle_hello(self, run_id: str, event: Event) -> None:
        versions = list(event.payload.get("protocol_versions", []))
        if not any(version in SUPPORTED_PROTOCOL_VERSIONS for version in versions):
            self._fail(
                run_id,
                ERROR_UNSUPPORTED_VERSION,
                f"no compatible protocol version in {versions!r}",
            )
            return
        if not self._advance(run_id, "hello"):
            return
        run = self.runs.get(run_id)
        if run is None:
            return
        self._send(
            run_id,
            "configure",
            {
                "parameters": run.config.run.model_dump(mode="json"),
                "resume_from": run.resume_from,
            },
        )

    def _handle_ready(self, run_id: str, event: Event) -> None:
        if not self._advance(run_id, "ready"):
            return
        if not self._advance(run_id, "start"):
            return
        self._send(run_id, "start", {})

    def _handle_started(self, run_id: str, event: Event) -> None:
        self._begin_training(run_id, event, "started")

    def _handle_resumed(self, run_id: str, event: Event) -> None:
        self._begin_training(run_id, event, "resumed")

    def _begin_training(self, run_id: str, event: Event, event_name: str) -> None:
        active = self._active
        global_step = int(event.payload.get("global_step", 0))
        if active is not None and active.expected_min_step is not None and global_step < active.expected_min_step:
            reason = (
                f"CHECKPOINT_INVALID: resumed at step {global_step} "
                f"< checkpoint step {active.expected_min_step}"
            )
            self._best_effort_stop(run_id, "checkpoint validation failed")
            self._fail(run_id, ERROR_CHECKPOINT_INVALID, reason, exit_reason=reason)
            return
        self._advance(run_id, event_name)

    def _handle_metric(self, run_id: str, event: Event) -> None:
        if not self._accept_self_event(run_id):
            return
        payload = event.payload
        global_step = int(payload["global_step"])
        inserted = self.metrics.add_many(
            run_id,
            global_step,
            payload["metrics"],
            epoch=payload.get("epoch"),
            recorded_at=self._clock(),
        )
        if inserted:
            self.metric_received.emit(run_id, global_step, dict(payload["metrics"]))

    def _handle_progress(self, run_id: str, event: Event) -> None:
        if not self._accept_self_event(run_id):
            return
        payload = dict(event.payload)
        self.progress_received.emit(run_id, payload)
        total_steps = payload.get("total_steps")
        sample = ProgressSample(
            run_id=run_id,
            global_step=int(payload["global_step"]),
            total_steps=int(total_steps) if total_steps is not None else None,
            monotonic=self._monotonic(),
            epoch=payload.get("epoch"),
            total_epochs=payload.get("total_epochs"),
        )
        self.estimate_changed.emit(run_id, self.estimator.observe(sample))

    def _handle_checkpoint(self, run_id: str, event: Event) -> None:
        if not self._accept_self_event(run_id):
            return
        checkpoint = CheckpointRef(
            run_id=run_id,
            path=str(event.payload["path"]),
            global_step=int(event.payload["global_step"]),
            complete=bool(event.payload["complete"]),
            created_at=self._clock(),
        )
        self.checkpoints.add(run_id, checkpoint)
        self.checkpoint_changed.emit(run_id, checkpoint)

    def _handle_paused(self, run_id: str, event: Event) -> None:
        self._advance(run_id, "paused")

    def _handle_stopping(self, run_id: str, event: Event) -> None:
        run = self.runs.get(run_id)
        if run is not None and run.state is not RunState.STOPPING:
            self._emit_error(run_id, ERROR_INVALID_STATE, "received stopping event outside STOPPING state")

    def _handle_stopped(self, run_id: str, event: Event) -> None:
        checkpoint_path = event.payload.get("checkpoint_path")
        checkpoint: CheckpointRef | None = None
        if checkpoint_path:
            existing = next(
                (ref for ref in reversed(self.checkpoints.list_for_run(run_id)) if ref.path == checkpoint_path),
                None,
            )
            complete = bool(existing.complete) if existing is not None else False
            checkpoint = CheckpointRef(
                run_id=run_id,
                path=str(checkpoint_path),
                global_step=int(event.payload.get("global_step", 0)),
                complete=complete,
                created_at=self._clock(),
            )
        reason = str(event.payload.get("reason") or "stop requested")
        advanced = self._advance(
            run_id,
            "stopped",
            exit_reason=reason,
            ended_at=self._clock(),
            checkpoint=checkpoint,
        )
        if advanced and checkpoint is not None:
            self.checkpoint_changed.emit(run_id, checkpoint)

    def _handle_completed(self, run_id: str, event: Event) -> None:
        self._advance(run_id, "completed", ended_at=self._clock())

    def _handle_heartbeat(self, run_id: str, event: Event) -> None:
        return

    def _handle_ack(self, run_id: str, event: Event) -> None:
        reply_to = event.reply_to
        name = self._pending.pop(reply_to, None) if reply_to else None
        if not event.payload.get("accepted", False):
            reason = event.payload.get("reason") or "no reason given"
            command = event.payload.get("command") or name or "command"
            self._emit_error(run_id, ERROR_INVALID_STATE, f"{command} rejected: {reason}")

    def _handle_error(self, run_id: str, event: Event) -> None:
        payload = event.payload
        code = str(payload.get("code") or ERROR_TRAINING_ERROR)
        message = str(payload.get("message") or "training process reported an error")
        self._fail(run_id, code, message, exit_reason=f"{code}: {message}")

    # --- state helpers ----------------------------------------------------

    def _accept_self_event(self, run_id: str) -> bool:
        run = self.runs.get(run_id)
        if run is None:
            return False
        if run.state in SELF_EVENT_STATES:
            return True
        self._emit_error(
            run_id,
            ERROR_INVALID_STATE,
            f"received non-transitional event while in state {run.state.value}",
        )
        return False

    def _advance(
        self,
        run_id: str,
        event_name: str,
        *,
        exit_reason: str | None = None,
        ended_at: datetime | None = None,
        checkpoint: CheckpointRef | None = None,
    ) -> bool:
        run = self.runs.get(run_id)
        if run is None:
            return False
        try:
            next_state = transition(run.state, event_name)
        except InvalidTransition as exc:
            self._emit_error(run_id, exc.code, str(exc))
            return False

        if checkpoint is not None:
            self.runs.save_state_with_checkpoint(
                run_id,
                next_state,
                checkpoint,
                exit_reason=exit_reason,
                ended_at=ended_at,
            )
        else:
            self.runs.update_state(run_id, next_state, exit_reason=exit_reason, ended_at=ended_at)

        self._sync_estimator(run_id, next_state)
        self.run_state_changed.emit(run_id, next_state)
        if is_terminal(next_state):
            self._stop_stop_timer(run_id)
            self.run_finished.emit(run_id, next_state)
        return True

    def _fail(
        self,
        run_id: str,
        code: str,
        message: str,
        *,
        exit_reason: str | None = None,
    ) -> None:
        run = self.runs.get(run_id)
        if run is not None and not is_terminal(run.state):
            updated = self.runs.update_state(
                run_id,
                RunState.FAILED,
                exit_reason=exit_reason or f"{code}: {message}",
                ended_at=self._clock(),
            )
            self.estimator.mark_paused(run_id)
            self.run_state_changed.emit(run_id, updated.state)
            self._stop_stop_timer(run_id)
            self.run_finished.emit(run_id, RunState.FAILED)
        self._emit_error(run_id, code, message)

    def _best_effort_stop(self, run_id: str, reason: str) -> None:
        try:
            self._send(run_id, "stop", {"reason": reason})
        except Exception:
            pass

    def _send(self, run_id: str, name: str, payload: dict[str, Any]) -> None:
        active = self._require_active(run_id)
        seq = self._seq.get(run_id, 0) + 1
        self._seq[run_id] = seq
        command = Command(
            protocol=PROTOCOL_VERSION,
            type="command",
            id=str(uuid4()),
            run_id=run_id,
            seq=seq,
            timestamp=self._clock(),
            name=name,
            payload=payload,
        )
        self._pending[command.id] = name
        try:
            active.session.send(command)
        except Exception as exc:
            self._emit_error(run_id, ERROR_INTERNAL, f"failed to send {name}: {exc}")
            return
        self.protocol.append(run_id, "out", seq, command.model_dump(mode="json"))

    def _stop_stop_timer(self, run_id: str) -> None:
        if self._active is not None and self._active.run_id == run_id:
            self._active.stop_timer.stop()

    def _sync_estimator(self, run_id: str, state: RunState) -> None:
        if state in (RunState.RUNNING, RunState.RESUMING):
            self.estimator.mark_resumed(run_id)
        elif state in (RunState.PAUSED, RunState.STOPPING) or is_terminal(state):
            self.estimator.mark_paused(run_id)

    def _require_active(self, run_id: str) -> _ActiveRun:
        if self._active is None or self._active.run_id != run_id:
            raise RunServiceError(ERROR_INVALID_STATE, f"run {run_id!r} is not active")
        return self._active

    def _emit_error(self, run_id: str, code: str, message: str) -> None:
        self.error_occurred.emit(run_id, code, message)
