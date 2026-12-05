"""Shared domain models for jobs, runs, checkpoints and schedules."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator

from training_controller.domain.states import RunState


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        raise ValueError("timestamp must be timezone-aware")
    return value.astimezone(timezone.utc)


class DomainModel(BaseModel):
    model_config = ConfigDict(extra="ignore", validate_assignment=True)


class RunConfig(DomainModel):
    """Standard TPCP training parameters plus free-form extras."""

    model_config = ConfigDict(extra="ignore", validate_assignment=True, allow_inf_nan=False)

    learning_rate: float = Field(gt=0)
    loss_function: str = Field(min_length=1)
    batch_size: int = Field(ge=1)
    epochs: int = Field(ge=1)
    max_steps: int | None = Field(default=None, ge=1)
    seed: int | None = None
    extra: dict[str, Any] = Field(default_factory=dict)


class JobConfig(DomainModel):
    """Everything needed to spawn a training process, with no shell strings."""

    interpreter: str = Field(min_length=1)
    script: str = Field(min_length=1)
    working_dir: str = Field(min_length=1)
    env: dict[str, str] = Field(default_factory=dict)
    run: RunConfig


class CheckpointRef(DomainModel):
    path: str = Field(min_length=1)
    global_step: int = Field(ge=0)
    complete: bool = True
    run_id: str | None = None
    created_at: datetime = Field(default_factory=utc_now)

    _normalize_created_at = field_validator("created_at")(ensure_utc)


class Job(DomainModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    name: str = ""
    config: JobConfig
    created_at: datetime = Field(default_factory=utc_now)

    _normalize_created_at = field_validator("created_at")(ensure_utc)


class Run(DomainModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    job_id: str
    parent_run_id: str | None = None
    config: JobConfig
    state: RunState = RunState.CONNECTING
    resume_from: str | None = None
    started_at: datetime = Field(default_factory=utc_now)
    ended_at: datetime | None = None
    exit_reason: str | None = None

    _normalize_times = field_validator("started_at")(ensure_utc)

    @field_validator("ended_at")
    @classmethod
    def _normalize_ended_at(cls, value: datetime | None) -> datetime | None:
        return None if value is None else ensure_utc(value)


class MetricPoint(DomainModel):
    run_id: str
    global_step: int = Field(ge=0)
    metric_name: str = Field(min_length=1)
    value: float
    epoch: int | None = Field(default=None, ge=0)
    recorded_at: datetime = Field(default_factory=utc_now)

    _normalize_recorded_at = field_validator("recorded_at")(ensure_utc)


ScheduleStatus = Literal[
    "pending",
    "running",
    "succeeded",
    "skipped",
    "failed",
    "missed",
    "cancelled",
]


class Schedule(DomainModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    job_id: str
    kind: Literal["start", "stop"]
    run_at: datetime
    status: ScheduleStatus = "pending"
    force_terminate_on_timeout: bool = False
    result_message: str | None = None
    created_at: datetime = Field(default_factory=utc_now)
    fired_at: datetime | None = None

    _normalize_run_at = field_validator("run_at")(ensure_utc)
    _normalize_created_at = field_validator("created_at")(ensure_utc)

    @field_validator("fired_at")
    @classmethod
    def _normalize_fired_at(cls, value: datetime | None) -> datetime | None:
        return None if value is None else ensure_utc(value)
