"""JSON Lines encoding and streaming decoding for TPCP 1.0."""

from __future__ import annotations

import json
from typing import Any

from pydantic import ValidationError

from training_controller.protocol.messages import (
    ERROR_PROTOCOL,
    ERROR_UNSUPPORTED_VERSION,
    MAX_MESSAGE_BYTES,
    SUPPORTED_PROTOCOL_VERSIONS,
    Command,
    Event,
    ProtocolError,
    assert_finite,
    validate_payload,
)


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"non-finite JSON constant {token!r} is not allowed")


def _encode(message: Command | Event, direction: str) -> bytes:
    validate_payload(direction, message.name, message.payload)
    data = message.model_dump(mode="python", exclude_none=True)
    assert_finite(data)
    try:
        raw = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except ValueError as exc:
        raise ProtocolError(ERROR_PROTOCOL, f"cannot serialize message: {exc}") from exc
    encoded = raw.encode("utf-8")
    if len(encoded) > MAX_MESSAGE_BYTES:
        raise ProtocolError(
            ERROR_PROTOCOL,
            "message exceeds 1 MiB limit",
            {"size": len(encoded), "limit": MAX_MESSAGE_BYTES},
        )
    return encoded + b"\n"


def encode_command(command: Command) -> bytes:
    return _encode(command, "command")


def encode_event(event: Event) -> bytes:
    return _encode(event, "event")


class EventDecoder:
    """Incremental UTF-8 JSONL decoder for events arriving on stdout.

    ``run_id`` binds the decoder to one run: events from any other non-null
    run are rejected so late output from a previous run cannot leak through.
    """

    def __init__(self, run_id: str | None = None):
        self._buffer = bytearray()
        self._run_id = run_id
        self._last_seq: dict[str, int] = {}
        self._finished = False

    @property
    def run_id(self) -> str | None:
        return self._run_id

    def reset(self, run_id: str | None = None) -> None:
        self._buffer.clear()
        self._last_seq.clear()
        self._run_id = run_id
        self._finished = False

    def feed(self, data: bytes) -> list[Event]:
        if self._finished:
            raise ProtocolError(ERROR_PROTOCOL, "decoder already finished")
        if not isinstance(data, (bytes, bytearray)):
            raise TypeError("feed() expects bytes")
        self._buffer.extend(data)
        events: list[Event] = []
        while True:
            newline = self._buffer.find(b"\n")
            if newline < 0:
                if len(self._buffer) > MAX_MESSAGE_BYTES:
                    raise ProtocolError(ERROR_PROTOCOL, "message exceeds 1 MiB limit")
                break
            line = bytes(self._buffer[:newline])
            del self._buffer[: newline + 1]
            if len(line) > MAX_MESSAGE_BYTES:
                raise ProtocolError(ERROR_PROTOCOL, "message exceeds 1 MiB limit")
            if not line.strip():
                continue
            try:
                events.append(self._decode_line(line.strip()))
            except ProtocolError as exc:
                exc.pending_events = events
                raise
        return events

    def finish(self) -> list[Event]:
        self._finished = True
        if self._buffer.strip():
            self._buffer.clear()
            raise ProtocolError(ERROR_PROTOCOL, "truncated message at end of stream")
        self._buffer.clear()
        return []

    def _decode_line(self, line: bytes) -> Event:
        try:
            text = line.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ProtocolError(ERROR_PROTOCOL, "stdout message is not valid UTF-8") from exc
        try:
            data = json.loads(text, parse_constant=_reject_json_constant)
        except ValueError as exc:
            raise ProtocolError(ERROR_PROTOCOL, f"stdout line is not valid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise ProtocolError(ERROR_PROTOCOL, "stdout message must be a JSON object")

        protocol = data.get("protocol")
        if protocol is None:
            raise ProtocolError(ERROR_PROTOCOL, "message is missing 'protocol'")
        if protocol not in SUPPORTED_PROTOCOL_VERSIONS:
            raise ProtocolError(
                ERROR_UNSUPPORTED_VERSION,
                f"unsupported protocol version {protocol!r}",
                {"supported": sorted(SUPPORTED_PROTOCOL_VERSIONS)},
            )

        try:
            event = Event.model_validate(data)
        except ValidationError as exc:
            raise ProtocolError(
                ERROR_PROTOCOL,
                "malformed event envelope",
                {"errors": [{"loc": list(e.get("loc", ())), "msg": e.get("msg", "")} for e in exc.errors()]},
            ) from exc

        if event.run_id is not None and self._run_id is not None and event.run_id != self._run_id:
            raise ProtocolError(
                ERROR_PROTOCOL,
                f"ignored late event from a different run {event.run_id!r}; expected {self._run_id!r}",
                {"expected_run_id": self._run_id, "received_run_id": event.run_id},
            )

        key = event.run_id or ""
        last = self._last_seq.get(key, 0)
        if event.seq <= last:
            raise ProtocolError(
                ERROR_PROTOCOL,
                "duplicate or out-of-order seq",
                {"run_id": event.run_id, "last_seq": last, "received_seq": event.seq},
            )
        self._last_seq[key] = event.seq

        assert_finite(event.payload, "payload")
        validate_payload("event", event.name, event.payload)
        return event
