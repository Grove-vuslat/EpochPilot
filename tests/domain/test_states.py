from __future__ import annotations

import pytest

from training_controller.domain.states import (
    ERROR_INVALID_STATE,
    RunState,
    InvalidTransition,
    is_terminal,
    transition,
)

S = RunState

VALID_TRANSITIONS = [
    (S.CONNECTING, "hello", S.CONFIGURING),
    (S.CONFIGURING, "ready", S.READY),
    (S.CONFIGURING, "error", S.FAILED),
    (S.READY, "start", S.STARTING),
    (S.STARTING, "started", S.RUNNING),
    (S.STARTING, "resumed", S.RUNNING),
    (S.RUNNING, "pause", S.PAUSING),
    (S.PAUSING, "paused", S.PAUSED),
    (S.PAUSING, "stop", S.STOPPING),
    (S.PAUSED, "resume", S.RESUMING),
    (S.RESUMING, "resumed", S.RUNNING),
    (S.RESUMING, "stop", S.STOPPING),
    (S.RUNNING, "stop", S.STOPPING),
    (S.STARTING, "stop", S.STOPPING),
    (S.STOPPING, "stopped", S.STOPPED),
    (S.RUNNING, "completed", S.COMPLETED),
    (S.RUNNING, "error", S.FAILED),
    (S.PAUSED, "error", S.FAILED),
    (S.PAUSING, "error", S.FAILED),
    (S.RESUMING, "error", S.FAILED),
    (S.STARTING, "error", S.FAILED),
    (S.STOPPING, "error", S.FAILED),
    (S.CONNECTING, "process_exited", S.FAILED),
    (S.CONFIGURING, "process_exited", S.FAILED),
    (S.READY, "process_exited", S.FAILED),
    (S.STARTING, "process_exited", S.FAILED),
    (S.RUNNING, "process_exited", S.FAILED),
    (S.PAUSING, "process_exited", S.FAILED),
    (S.PAUSED, "process_exited", S.FAILED),
    (S.RESUMING, "process_exited", S.FAILED),
    (S.STOPPING, "process_exited", S.FAILED),
]

INVALID_TRANSITIONS = [
    (S.CONNECTING, "start"),
    (S.CONFIGURING, "start"),
    (S.READY, "paused"),
    (S.READY, "stop"),
    (S.STARTING, "pause"),
    (S.RUNNING, "started"),
    (S.RUNNING, "paused"),
    (S.RUNNING, "ready"),
    (S.PAUSED, "pause"),
    (S.PAUSED, "started"),
    (S.STOPPED, "start"),
    (S.STOPPED, "stop"),
    (S.COMPLETED, "stop"),
    (S.FAILED, "hello"),
    (S.STOPPED, "metric"),
]


@pytest.mark.parametrize(("current", "event_name", "expected"), VALID_TRANSITIONS)
def test_valid_transitions(current, event_name, expected):
    assert transition(current, event_name) is expected


@pytest.mark.parametrize(("current", "event_name"), INVALID_TRANSITIONS)
def test_invalid_transitions_raise_with_error_code(current, event_name):
    with pytest.raises(InvalidTransition) as exc:
        transition(current, event_name)
    assert exc.value.code == ERROR_INVALID_STATE
    assert exc.value.current is current
    assert exc.value.event_name == event_name


@pytest.mark.parametrize(
    "state",
    [S.STARTING, S.RUNNING, S.PAUSING, S.PAUSED, S.RESUMING, S.STOPPING],
)
def test_non_transitional_events_keep_state(state):
    for name in ("metric", "progress", "heartbeat", "checkpoint", "ack"):
        assert transition(state, name) is state


def test_event_names_are_case_insensitive():
    assert transition(S.RUNNING, " PAUSE ") is S.PAUSING


def test_terminal_states():
    assert is_terminal(S.STOPPED)
    assert is_terminal(S.COMPLETED)
    assert is_terminal(S.FAILED)
    assert not is_terminal(S.RUNNING)
    assert not is_terminal(S.CONNECTING)


def test_run_state_values_match_protocol():
    assert RunState.CONNECTING.value == "connecting"
    assert RunState.RUNNING.value == "running"
    assert RunState.PAUSED.value == "paused"
    assert RunState.STOPPED.value == "stopped"
    assert RunState.COMPLETED.value == "completed"
    assert RunState.FAILED.value == "failed"
