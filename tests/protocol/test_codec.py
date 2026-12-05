from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from training_controller.protocol.codec import EventDecoder, encode_command, encode_event
from training_controller.protocol.messages import (
    MAX_MESSAGE_BYTES,
    ERROR_PROTOCOL,
    ERROR_UNSUPPORTED_VERSION,
    Command,
    Event,
    ProtocolError,
)

RUN_ID = "11111111-1111-4111-8111-111111111111"
OTHER_RUN_ID = "22222222-2222-4222-8222-222222222222"
TIMESTAMP = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)

DEFAULT_PAYLOADS = {
    "hello": {
        "protocol_versions": ["tpcp/1.0"],
        "script_name": "fake",
        "script_version": "1.0",
        "capabilities": ["pause", "checkpoint"],
        "parameters_schema": None,
    },
    "ready": {"parameters": {"learning_rate": 0.01}},
    "ack": {"accepted": True, "command": "start"},
    "started": {"global_step": 0},
    "resumed": {"global_step": 40},
    "metric": {"global_step": 10, "epoch": 1, "metrics": {"loss": 0.5}},
    "progress": {
        "global_step": 10,
        "total_steps": 100,
        "epoch": 1,
        "total_epochs": 5,
    },
    "checkpoint": {"path": "C:/tmp/ckpt.pt", "global_step": 10, "complete": True},
    "paused": {"global_step": 10},
    "stopping": {"reason": "user"},
    "stopped": {"global_step": 10, "checkpoint_path": "C:/tmp/ckpt.pt", "reason": "user"},
    "completed": {"global_step": 100},
    "heartbeat": {"state": "running", "global_step": 10},
    "error": {
        "code": "TRAINING_ERROR",
        "message": "boom",
        "retryable": False,
        "details": {},
    },
}


def make_command(**overrides) -> Command:
    data = {
        "protocol": "tpcp/1.0",
        "type": "command",
        "id": "cmd-1",
        "run_id": RUN_ID,
        "seq": 1,
        "timestamp": TIMESTAMP,
        "name": "start",
        "payload": {},
    }
    data.update(overrides)
    return Command(**data)


def command_bytes(**overrides) -> bytes:
    return encode_command(make_command(**overrides))


def raw_event(name: str = "metric", payload: dict | None = None, **overrides) -> bytes:
    data = {
        "protocol": "tpcp/1.0",
        "type": "event",
        "id": "evt-1",
        "run_id": RUN_ID,
        "seq": 1,
        "timestamp": "2026-01-02T03:04:05Z",
        "name": name,
        "payload": DEFAULT_PAYLOADS.get(name, {}) if payload is None else payload,
    }
    data.update(overrides)
    return json.dumps(data, ensure_ascii=False).encode("utf-8") + b"\n"


def event_line(name: str = "metric", seq: int = 1, payload: dict | None = None, **overrides) -> bytes:
    return raw_event(name=name, seq=seq, payload=payload, **overrides)


# --- encoding -------------------------------------------------------------


def test_encode_command_produces_exact_jsonl_bytes():
    assert command_bytes() == (
        b'{"protocol":"tpcp/1.0","type":"command","id":"cmd-1","run_id":"'
        + RUN_ID.encode()
        + b'","seq":1,"timestamp":"2026-01-02T03:04:05Z","name":"start","payload":{}}\n'
    )


def test_encode_command_omits_null_run_id_before_handshake():
    encoded = command_bytes(run_id=None, name="configure", payload={"parameters": {}, "resume_from": None})
    assert b'"run_id"' not in encoded
    assert encoded.endswith(b"\n")
    assert b'"resume_from":null' in encoded


def test_encode_command_keeps_utf8_readable():
    encoded = command_bytes(name="stop", payload={"reason": "用户停止"})
    assert "用户停止".encode("utf-8") in encoded


def test_encode_rejects_oversized_message():
    with pytest.raises(ProtocolError) as exc:
        command_bytes(payload={"blob": "x" * (MAX_MESSAGE_BYTES + 1)})
    assert exc.value.code == ERROR_PROTOCOL


def test_encode_rejects_nan_payload():
    with pytest.raises(ProtocolError):
        command_bytes(payload={"loss": float("nan")})


def test_encode_rejects_infinite_payload():
    with pytest.raises(ProtocolError):
        command_bytes(payload={"loss": float("inf")})


def test_encode_event_includes_reply_to():
    event = Event(
        protocol="tpcp/1.0",
        type="event",
        id="evt-1",
        run_id=RUN_ID,
        seq=1,
        timestamp=TIMESTAMP,
        name="ack",
        payload={"accepted": True, "command": "start"},
        reply_to="cmd-1",
    )
    assert b'"reply_to":"cmd-1"' in encode_event(event)


# --- streaming decode -----------------------------------------------------


def test_decoder_reassembles_across_chunks():
    data = raw_event()
    decoder = EventDecoder(run_id=RUN_ID)
    assert decoder.feed(data[: len(data) // 2]) == []
    events = decoder.feed(data[len(data) // 2 :])
    assert len(events) == 1
    assert events[0].name == "metric"
    assert events[0].payload["metrics"]["loss"] == 0.5


def test_decoder_handles_multibyte_chars_split_across_chunks():
    data = raw_event(name="diagnostic", payload={"note": "损失值"})
    decoder = EventDecoder(run_id=RUN_ID)
    events = []
    for index in range(len(data)):
        events.extend(decoder.feed(data[index : index + 1]))
    assert len(events) == 1
    assert events[0].payload["note"] == "损失值"


def test_decoder_returns_multiple_lines_in_order():
    decoder = EventDecoder(run_id=RUN_ID)
    events = decoder.feed(event_line(seq=1) + event_line(seq=2, payload={"global_step": 11, "epoch": 1, "metrics": {"loss": 0.4}}))
    assert [event.seq for event in events] == [1, 2]


def test_decoder_skips_blank_lines():
    decoder = EventDecoder(run_id=RUN_ID)
    assert decoder.feed(b"\n   \n" + raw_event()) and decoder.finish() == []


def test_decoder_rejects_non_json_line():
    decoder = EventDecoder(run_id=RUN_ID)
    with pytest.raises(ProtocolError) as exc:
        decoder.feed(b"not json\n")
    assert exc.value.code == ERROR_PROTOCOL


def test_decoder_rejects_truncated_json_at_finish():
    decoder = EventDecoder(run_id=RUN_ID)
    assert decoder.feed(b'{"protocol":"tpcp/1.0",') == []
    with pytest.raises(ProtocolError):
        decoder.finish()


def test_decoder_rejects_nan_token():
    decoder = EventDecoder(run_id=RUN_ID)
    with pytest.raises(ProtocolError):
        decoder.feed(raw_event(payload={"global_step": 1, "epoch": 1, "metrics": {"loss": float("nan")}}, ))


def test_decoder_rejects_infinity_from_overflow_literal():
    decoder = EventDecoder(run_id=RUN_ID)
    line = (
        b'{"protocol":"tpcp/1.0","type":"event","id":"e1","run_id":"'
        + RUN_ID.encode()
        + b'","seq":1,"timestamp":"2026-01-02T03:04:05Z","name":"metric",'
        + b'"payload":{"global_step":1,"epoch":1,"metrics":{"loss":1e999}}}\n'
    )
    with pytest.raises(ProtocolError):
        decoder.feed(line)


def test_decoder_rejects_oversized_line():
    decoder = EventDecoder(run_id=RUN_ID)
    with pytest.raises(ProtocolError):
        decoder.feed(b"x" * (MAX_MESSAGE_BYTES + 1) + b"\n")


def test_decoder_rejects_unsupported_protocol_version():
    decoder = EventDecoder(run_id=RUN_ID)
    with pytest.raises(ProtocolError) as exc:
        decoder.feed(raw_event(protocol="tpcp/2.0"))
    assert exc.value.code == ERROR_UNSUPPORTED_VERSION


def test_decoder_rejects_command_in_event_stream():
    decoder = EventDecoder(run_id=RUN_ID)
    with pytest.raises(ProtocolError):
        decoder.feed(raw_event(type="command"))


def test_decoder_rejects_duplicate_seq():
    decoder = EventDecoder(run_id=RUN_ID)
    assert len(decoder.feed(event_line(seq=1))) == 1
    with pytest.raises(ProtocolError):
        decoder.feed(event_line(seq=1))


def test_decoder_rejects_out_of_order_seq():
    decoder = EventDecoder(run_id=RUN_ID)
    assert len(decoder.feed(event_line(seq=2))) == 1
    with pytest.raises(ProtocolError):
        decoder.feed(event_line(seq=1))


def test_decoder_allows_seq_gaps():
    decoder = EventDecoder(run_id=RUN_ID)
    assert len(decoder.feed(event_line(seq=1) + event_line(seq=3))) == 2


def test_decoder_drops_events_from_previous_run():
    decoder = EventDecoder(run_id=OTHER_RUN_ID)
    with pytest.raises(ProtocolError):
        decoder.feed(raw_event(run_id=RUN_ID))


def test_decoder_accepts_hello_without_run_id():
    decoder = EventDecoder(run_id=RUN_ID)
    events = decoder.feed(raw_event(name="hello", run_id=None))
    assert events[0].run_id is None


def test_decoder_passes_unknown_events_without_crashing():
    decoder = EventDecoder(run_id=RUN_ID)
    events = decoder.feed(raw_event(name="diagnostic", payload={"free_form": [1, 2, 3]}))
    assert events[0].name == "diagnostic"
    assert events[0].payload == {"free_form": [1, 2, 3]}


def test_decoder_ignores_unknown_envelope_fields():
    decoder = EventDecoder(run_id=RUN_ID)
    events = decoder.feed(raw_event(future_field={"nested": True}))
    assert events[0].name == "metric"


def test_decoder_validates_known_payloads():
    decoder = EventDecoder(run_id=RUN_ID)
    with pytest.raises(ProtocolError):
        decoder.feed(raw_event(payload={"epoch": 1, "metrics": {"loss": 0.5}}))


def test_decoder_requires_loss_in_metric_payload():
    decoder = EventDecoder(run_id=RUN_ID)
    with pytest.raises(ProtocolError):
        decoder.feed(raw_event(payload={"global_step": 1, "epoch": 1, "metrics": {"val_loss": 0.5}}))


def test_decoder_rejects_naive_timestamp():
    decoder = EventDecoder(run_id=RUN_ID)
    with pytest.raises(ProtocolError):
        decoder.feed(raw_event(timestamp="2026-01-02T03:04:05"))


def test_decoder_preserves_reply_to():
    decoder = EventDecoder(run_id=RUN_ID)
    events = decoder.feed(raw_event(reply_to="cmd-9"))
    assert events[0].reply_to == "cmd-9"


def test_decoder_reset_clears_seq_state_for_new_run():
    decoder = EventDecoder(run_id=RUN_ID)
    assert len(decoder.feed(event_line(seq=1))) == 1
    decoder.reset(run_id=OTHER_RUN_ID)
    assert len(decoder.feed(raw_event(run_id=OTHER_RUN_ID, seq=1))) == 1


def test_decoder_reset_does_not_return_previous_run_events():
    decoder = EventDecoder(run_id=RUN_ID)
    assert len(decoder.feed(event_line(seq=1))) == 1
    decoder.reset(run_id=OTHER_RUN_ID)
    with pytest.raises(ProtocolError):
        decoder.feed(raw_event(run_id=RUN_ID, seq=2))


def test_decoder_finish_returns_no_events_when_buffer_empty():
    decoder = EventDecoder(run_id=RUN_ID)
    decoder.feed(raw_event())
    assert decoder.finish() == []
