"""TPCP 1.0 wire helpers for training scripts (standard library only)."""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping

PROTOCOL_VERSION = "tpcp/1.0"
SUPPORTED_PROTOCOL_VERSIONS = (PROTOCOL_VERSION,)
MAX_MESSAGE_BYTES = 1024 * 1024

ERROR_PROTOCOL = "PROTOCOL_ERROR"
ERROR_UNSUPPORTED_VERSION = "UNSUPPORTED_VERSION"
ERROR_INVALID_CONFIG = "INVALID_CONFIG"
ERROR_INVALID_STATE = "INVALID_STATE"
ERROR_INTERNAL = "INTERNAL_ERROR"

STANDARD_KEYS = ("learning_rate", "loss_function", "batch_size", "epochs", "max_steps", "seed")
EXTRA_KEY = "extra"


class ProtocolError(Exception):
    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None):
        self.code = code
        self.message = message
        self.details = details or {}
        super().__init__(f"{code}: {message}")


class InvalidConfiguration(Exception):
    code = ERROR_INVALID_CONFIG

    def __init__(self, message: str, details: dict[str, Any] | None = None):
        self.message = message
        self.details = details or {}
        super().__init__(message)


@dataclass(frozen=True)
class RunConfig:
    learning_rate: float
    loss_function: str
    batch_size: int
    epochs: int
    seed: int
    max_steps: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    resume_from: str | None = None

    def parameters(self) -> dict[str, Any]:
        return {
            "learning_rate": self.learning_rate,
            "loss_function": self.loss_function,
            "batch_size": self.batch_size,
            "epochs": self.epochs,
            "max_steps": self.max_steps,
            "seed": self.seed,
            "extra": dict(self.extra),
        }


def utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def dump_message(message: Mapping[str, Any]) -> str:
    try:
        text = json.dumps(dict(message), ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ProtocolError(ERROR_PROTOCOL, f"message is not JSON-serializable: {exc}") from exc
    if len(text.encode("utf-8")) > MAX_MESSAGE_BYTES:
        raise ProtocolError(ERROR_PROTOCOL, "message exceeds the 1 MiB limit")
    return text


def load_message(line: str) -> dict[str, Any]:
    if len(line.encode("utf-8")) > MAX_MESSAGE_BYTES:
        raise ProtocolError(ERROR_PROTOCOL, "message exceeds the 1 MiB limit")

    def reject_constant(token: str) -> None:
        raise ProtocolError(ERROR_PROTOCOL, f"non-finite number is not allowed: {token}")

    try:
        data = json.loads(line, parse_constant=reject_constant)
    except ProtocolError:
        raise
    except json.JSONDecodeError as exc:
        raise ProtocolError(ERROR_PROTOCOL, f"invalid JSON: {exc.msg}") from exc

    if not isinstance(data, dict):
        raise ProtocolError(ERROR_PROTOCOL, "message must be a JSON object")
    if data.get("protocol") not in SUPPORTED_PROTOCOL_VERSIONS:
        raise ProtocolError(
            ERROR_UNSUPPORTED_VERSION,
            f"unsupported protocol {data.get('protocol')!r}",
        )
    if data.get("type") != "command":
        raise ProtocolError(ERROR_PROTOCOL, "SDK only accepts command messages on stdin")

    for key in ("id", "name"):
        value = data.get(key)
        if not isinstance(value, str) or not value:
            raise ProtocolError(ERROR_PROTOCOL, f"{key} must be a non-empty string")
    seq = data.get("seq")
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 1:
        raise ProtocolError(ERROR_PROTOCOL, "seq must be a positive integer")
    if not isinstance(data.get("payload"), dict):
        raise ProtocolError(ERROR_PROTOCOL, "payload must be a JSON object")
    run_id = data.get("run_id")
    if run_id is not None and (not isinstance(run_id, str) or not run_id):
        raise ProtocolError(ERROR_PROTOCOL, "run_id must be a non-empty string when present")
    if not isinstance(data.get("timestamp"), str) or not data["timestamp"]:
        raise ProtocolError(ERROR_PROTOCOL, "timestamp must be an ISO 8601 string")
    reply_to = data.get("reply_to")
    if reply_to is not None and (not isinstance(reply_to, str) or not reply_to):
        raise ProtocolError(ERROR_PROTOCOL, "reply_to must be a non-empty string when present")
    return data


def validate_parameters(parameters: Mapping[str, Any]) -> RunConfig:
    if not isinstance(parameters, dict):
        raise InvalidConfiguration("parameters must be a JSON object")

    allowed = set(STANDARD_KEYS) | {EXTRA_KEY}
    unknown = sorted(set(parameters) - allowed)
    if unknown:
        raise InvalidConfiguration(
            f"unsupported top-level parameter(s): {', '.join(unknown)}; "
            "put custom values under 'extra'"
        )

    missing = [key for key in STANDARD_KEYS if key not in parameters and key != "max_steps"]
    if missing:
        raise InvalidConfiguration(f"missing required parameter(s): {', '.join(missing)}")

    learning_rate = parameters["learning_rate"]
    if not _is_number(learning_rate) or not math.isfinite(learning_rate) or learning_rate <= 0:
        raise InvalidConfiguration("learning_rate must be a finite number > 0")

    loss_function = parameters["loss_function"]
    if not isinstance(loss_function, str) or not loss_function.strip():
        raise InvalidConfiguration("loss_function must be a non-empty string")

    batch_size = _positive_int(parameters["batch_size"], "batch_size")
    epochs = _positive_int(parameters["epochs"], "epochs")

    max_steps = parameters.get("max_steps")
    if max_steps is not None:
        max_steps = _positive_int(max_steps, "max_steps")

    seed = parameters["seed"]
    if not isinstance(seed, int) or isinstance(seed, bool):
        raise InvalidConfiguration("seed must be an integer")

    extra = parameters.get(EXTRA_KEY, {})
    if not isinstance(extra, dict):
        raise InvalidConfiguration("extra must be a JSON object")
    for key in extra:
        if key in STANDARD_KEYS:
            raise InvalidConfiguration(
                f"extra must not override standard parameter {key!r}"
            )
    _validate_extra(extra)

    return RunConfig(
        learning_rate=float(learning_rate),
        loss_function=loss_function.strip(),
        batch_size=batch_size,
        epochs=epochs,
        seed=seed,
        max_steps=max_steps,
        extra=dict(extra),
    )


def parse_configure(payload: Mapping[str, Any]) -> RunConfig:
    if not isinstance(payload, dict):
        raise InvalidConfiguration("configure payload must be a JSON object")
    parameters = payload.get("parameters")
    if not isinstance(parameters, dict):
        raise InvalidConfiguration("configure.parameters must be a JSON object")
    config = validate_parameters(parameters)

    resume_from = payload.get("resume_from")
    if resume_from is not None:
        if not isinstance(resume_from, str) or not resume_from:
            raise InvalidConfiguration("resume_from must be a non-empty absolute path")
        if not os.path.isabs(resume_from):
            raise InvalidConfiguration("resume_from must be an absolute path")
        config = RunConfig(
            learning_rate=config.learning_rate,
            loss_function=config.loss_function,
            batch_size=config.batch_size,
            epochs=config.epochs,
            seed=config.seed,
            max_steps=config.max_steps,
            extra=config.extra,
            resume_from=resume_from,
        )
    return config


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _positive_int(value: Any, name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise InvalidConfiguration(f"{name} must be an integer >= 1")
    return value


def _validate_extra(value: Any, path: str = "extra") -> None:
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return
    if isinstance(value, int):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise InvalidConfiguration(f"{path} must be finite JSON")
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _validate_extra(item, f"{path}[{index}]")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise InvalidConfiguration(f"{path} keys must be strings")
            _validate_extra(item, f"{path}.{key}")
        return
    raise InvalidConfiguration(f"{path} must contain only JSON values")
