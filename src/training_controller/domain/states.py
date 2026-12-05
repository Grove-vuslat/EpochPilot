"""Run state machine for the TPCP 1.0 control side."""

from __future__ import annotations

from enum import StrEnum

ERROR_INVALID_STATE = "INVALID_STATE"


class RunState(StrEnum):
    CONNECTING = "connecting"
    CONFIGURING = "configuring"
    READY = "ready"
    STARTING = "starting"
    RUNNING = "running"
    PAUSING = "pausing"
    PAUSED = "paused"
    RESUMING = "resuming"
    STOPPING = "stopping"
    STOPPED = "stopped"
    COMPLETED = "completed"
    FAILED = "failed"


TERMINAL_STATES = frozenset({RunState.STOPPED, RunState.COMPLETED, RunState.FAILED})

SELF_EVENTS = frozenset({"metric", "progress", "checkpoint", "heartbeat", "ack"})

SELF_EVENT_STATES = frozenset(
    {
        RunState.STARTING,
        RunState.RUNNING,
        RunState.PAUSING,
        RunState.PAUSED,
        RunState.RESUMING,
        RunState.STOPPING,
    }
)

TRANSITIONS: dict[RunState, dict[str, RunState]] = {
    RunState.CONNECTING: {
        "hello": RunState.CONFIGURING,
        "process_exited": RunState.FAILED,
    },
    RunState.CONFIGURING: {
        "ready": RunState.READY,
        "error": RunState.FAILED,
        "process_exited": RunState.FAILED,
    },
    RunState.READY: {
        "start": RunState.STARTING,
        "process_exited": RunState.FAILED,
    },
    RunState.STARTING: {
        "started": RunState.RUNNING,
        "resumed": RunState.RUNNING,
        "stop": RunState.STOPPING,
        "error": RunState.FAILED,
        "process_exited": RunState.FAILED,
    },
    RunState.RUNNING: {
        "pause": RunState.PAUSING,
        "stop": RunState.STOPPING,
        "completed": RunState.COMPLETED,
        "error": RunState.FAILED,
        "process_exited": RunState.FAILED,
    },
    RunState.PAUSING: {
        "paused": RunState.PAUSED,
        "stop": RunState.STOPPING,
        "error": RunState.FAILED,
        "process_exited": RunState.FAILED,
    },
    RunState.PAUSED: {
        "resume": RunState.RESUMING,
        "stop": RunState.STOPPING,
        "error": RunState.FAILED,
        "process_exited": RunState.FAILED,
    },
    RunState.RESUMING: {
        "resumed": RunState.RUNNING,
        "stop": RunState.STOPPING,
        "error": RunState.FAILED,
        "process_exited": RunState.FAILED,
    },
    RunState.STOPPING: {
        "stopped": RunState.STOPPED,
        "error": RunState.FAILED,
        "process_exited": RunState.FAILED,
    },
}


class InvalidTransition(Exception):
    def __init__(self, current: RunState, event_name: str):
        self.current = current
        self.event_name = event_name
        self.code = ERROR_INVALID_STATE
        super().__init__(f"illegal transition from {current.value} on {event_name!r}")


def is_terminal(state: RunState) -> bool:
    return state in TERMINAL_STATES


def transition(current: RunState, event_name: str) -> RunState:
    """Return the next state, or raise InvalidTransition for illegal predecessors."""
    name = event_name.strip().lower()
    if name in SELF_EVENTS:
        if current in SELF_EVENT_STATES:
            return current
        raise InvalidTransition(current, event_name)
    try:
        return TRANSITIONS[current][name]
    except KeyError:
        raise InvalidTransition(current, event_name) from None
