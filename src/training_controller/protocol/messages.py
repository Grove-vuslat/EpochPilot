"""TPCP 1.0 message envelope, payload models and error codes.

This module has no PySide6 dependency: it is shared by the controller,
tests and protocol fakes.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_serializer, field_validator

from training_controller.domain.models import ensure_utc

PROTOCOL_VERSION = "tpcp/1.0"
SUPPORTED_PROTOCOL_VERSIONS = frozenset({PROTOCOL_VERSION})
MAX_MESSAGE_BYTES = 1024 * 1024

ERROR_PROTOCOL = "PROTOCOL_ERROR"
ERROR_UNSUPPORTED_VERSION = "UNSUPPORTED_VERSION"
ERROR_INVALID_CONFIG = "INVALID_CONFIG"
ERROR_INVALID_STATE = "INVALID_STATE"
ERROR_CHECKPOINT_NOT_FOUND = "CHECKPOINT_NOT_FOUND"
ERROR_CHECKPOINT_INVALID = "CHECKPOINT_INVALID"
ERROR_HEARTBEAT_TIMEOUT = "HEARTBEAT_TIMEOUT"
ERROR_TRAINING_ERROR = "TRAINING_ERROR"
ERROR_INTERNAL = "INTERNAL_ERROR"

ERROR_CODES = frozenset(
    {
        ERROR_PROTOCOL,
        ERROR_UNSUPPORTED_VERSION,
        ERROR_INVALID_CONFIG,
        ERROR_INVALID_STATE,
        ERROR_CHECKPOINT_NOT_FOUND,
        ERROR_CHECKPOINT_INVALID,
        ERROR_HEARTBEAT_TIMEOUT,
        ERROR_TRAINING_ERROR,
        ERROR_INTERNAL,
    }
)


class ProtocolError(Exception):
    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None):
        self.code = code
        self.message = message
        self.details = details or {}
        self.pending_events: list[Any] = []
        super().__init__(f"{code}: {message}")


class _Payload(BaseModel):
    model_config = ConfigDict(extra="ignore", allow_inf_nan=False)


class EmptyPayload(_Payload):
    pass


class HelloPayload(_Payload):
    protocol_versions: list[str] = Field(min_length=1)
    script_name: str = Field(min_length=1)
    script_version: str = Field(min_length=1)
    capabilities: list[str] = Field(default_factory=list)
    parameters_schema: dict[str, Any] | None = None


class ReadyPayload(_Payload):
    parameters: dict[str, Any] = Field(default_factory=dict)


class AckPayload(_Payload):
    accepted: bool
    command: str | None = None
    reason: str | None = None


class StartedPayload(_Payload):
    global_step: int = Field(ge=0)


class ResumedPayload(_Payload):
    global_step: int = Field(ge=0)


class MetricPayload(_Payload):
    global_step: int = Field(ge=0)
    epoch: int = Field(ge=0)
    metrics: dict[str, float]

    @field_validator("metrics")
    @classmethod
    def _require_finite_loss(cls, value: dict[str, float]) -> dict[str, float]:
        if "loss" not in value:
            raise ValueError("metrics must contain 'loss'")
        for name, number in value.items():
            if not math.isfinite(number):
                raise ValueError(f"metric {name!r} must be finite")
        return value


class ProgressPayload(_Payload):
    global_step: int = Field(ge=0)
    total_steps: int | None = Field(default=None, ge=1)
    epoch: int | None = Field(default=None, ge=0)
    total_epochs: int | None = Field(default=None, ge=1)


class CheckpointPayload(_Payload):
    path: str = Field(min_length=1)
    global_step: int = Field(ge=0)
    complete: bool


class PausedPayload(_Payload):
    global_step: int = Field(ge=0)


class StoppingPayload(_Payload):
    reason: str = Field(min_length=1)


class StoppedPayload(_Payload):
    global_step: int = Field(ge=0)
    checkpoint_path: str | None = None
    reason: str = Field(min_length=1)


class CompletedPayload(_Payload):
    global_step: int = Field(ge=0)


class HeartbeatPayload(_Payload):
    state: str = Field(min_length=1)
    global_step: int = Field(ge=0)


class ErrorPayload(_Payload):
    code: str = Field(min_length=1)
    message: str = Field(min_length=1)
    retryable: bool = False
    details: dict[str, Any] = Field(default_factory=dict)


class ConfigurePayload(_Payload):
    parameters: dict[str, Any]
    resume_from: str | None = None


class StopPayload(_Payload):
    reason: str = Field(min_length=1)


EVENT_PAYLOAD_MODELS: dict[str, type[_Payload]] = {
    "hello": HelloPayload,
    "ready": ReadyPayload,
    "ack": AckPayload,
    "started": StartedPayload,
    "resumed": ResumedPayload,
    "metric": MetricPayload,
    "progress": ProgressPayload,
    "checkpoint": CheckpointPayload,
    "paused": PausedPayload,
    "stopping": StoppingPayload,
    "stopped": StoppedPayload,
    "completed": CompletedPayload,
    "heartbeat": HeartbeatPayload,
    "error": ErrorPayload,
}

COMMAND_PAYLOAD_MODELS: dict[str, type[_Payload]] = {
    "configure": ConfigurePayload,
    "start": EmptyPayload,
    "pause": EmptyPayload,
    "resume": EmptyPayload,
    "stop": StopPayload,
    "shutdown": EmptyPayload,
}


def _validation_details(exc: ValidationError) -> dict[str, Any]:
    return {
        "errors": [
            {"loc": list(error.get("loc", ())), "msg": error.get("msg", ""), "type": error.get("type", "")}
            for error in exc.errors()
        ]
    }


def validate_payload(direction: Literal["command", "event"], name: str, payload: dict[str, Any]) -> None:
    models = COMMAND_PAYLOAD_MODELS if direction == "command" else EVENT_PAYLOAD_MODELS
    model = models.get(name)
    if model is None:
        return
    try:
        model.model_validate(payload)
    except ValidationError as exc:
        raise ProtocolError(
            ERROR_PROTOCOL,
            f"invalid {direction} payload for {name!r}",
            _validation_details(exc),
        ) from exc


class _Envelope(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    protocol: str
    type: str
    id: str = Field(min_length=1)
    run_id: str | None = None
    seq: int = Field(ge=1)
    timestamp: datetime
    name: str = Field(min_length=1)
    payload: dict[str, Any] = Field(default_factory=dict)

    @field_validator("timestamp")
    @classmethod
    def _timestamp_must_be_utc(cls, value: datetime) -> datetime:
        return ensure_utc(value)

    @field_serializer("timestamp")
    def _serialize_timestamp(self, value: datetime) -> str:
        text = value.astimezone(timezone.utc).isoformat()
        if text.endswith("+00:00"):
            return text[:-6] + "Z"
        return text


class Command(_Envelope):
    type: Literal["command"] = "command"
    reply_to: None = Field(default=None, exclude=True)


class Event(_Envelope):
    type: Literal["event"] = "event"
    reply_to: str | None = None


def assert_finite(value: Any, path: str = "$") -> None:
    """Reject non-finite floats anywhere in a decoded/encoded message."""
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ProtocolError(ERROR_PROTOCOL, f"non-finite number at {path}")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            assert_finite(item, f"{path}.{key}")
        return
    if isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            assert_finite(item, f"{path}[{index}]")
