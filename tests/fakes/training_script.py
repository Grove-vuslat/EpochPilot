#!/usr/bin/env python3
"""Protocol fake used by ProcessSession tests.

It speaks raw TPCP JSON on stdout so the controller can be exercised
without the real SDK. Behaviour is selected with FAKE_MODE.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from datetime import datetime, timezone

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    sys.stderr.reconfigure(encoding="utf-8", newline="\n")

MODE = os.environ.get("FAKE_MODE", "normal")
HEARTBEAT_INTERVAL = float(os.environ.get("FAKE_HEARTBEAT_INTERVAL", "5"))

sys.stderr.write("training log line\n")
sys.stderr.write(f"MARKER={os.environ.get('FAKE_MARKER', '')}\n")
sys.stderr.write(f"ARGV={json.dumps(sys.argv)}\n")
sys.stderr.flush()

_lock = threading.RLock()
_seq = 0
_run_id: str | None = None
_state = "connecting"
_step = 0
_paused = threading.Event()
_stop = threading.Event()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _emit(name: str, payload: dict, *, reply_to: str | None = None, run_id_override: str | None = None) -> None:
    global _seq
    with _lock:
        _seq += 1
        message = {
            "protocol": "tpcp/1.0",
            "type": "event",
            "id": f"fake-{os.getpid()}-{_seq}",
            "seq": _seq,
            "timestamp": _now(),
            "name": name,
            "payload": payload,
        }
        run_id = run_id_override if run_id_override is not None else _run_id
        if run_id:
            message["run_id"] = run_id
        if reply_to:
            message["reply_to"] = reply_to
        sys.stdout.write(json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n")
        sys.stdout.flush()


def _heartbeat_loop() -> None:
    while not _stop.wait(HEARTBEAT_INTERVAL):
        _emit("heartbeat", {"state": _state, "global_step": _step})


def _training_loop() -> None:
    global _step
    while not _stop.is_set():
        if _paused.is_set():
            time.sleep(0.02)
            continue
        time.sleep(0.05)
        _step += 1
        _emit(
            "metric",
            {"global_step": _step, "epoch": _step // 10 + 1, "metrics": {"loss": 1.0 / (_step + 1)}},
        )
        _emit(
            "progress",
            {
                "global_step": _step,
                "total_steps": 100,
                "epoch": _step // 10 + 1,
                "total_epochs": 10,
            },
        )


def _finish_exit(code: int = 0) -> None:
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)


def _handle(command: dict) -> None:
    global _run_id, _seq, _state
    name = command.get("name")
    with _lock:
        if command.get("run_id") and _run_id is None:
            _run_id = command["run_id"]
            _seq = 0

    _emit("ack", {"accepted": True, "command": name}, reply_to=command.get("id"))

    if name == "configure":
        parameters = command.get("payload", {}).get("parameters", {})
        _emit("ready", {"parameters": parameters})
    elif name == "start":
        _state = "running"
        _emit("started", {"global_step": 0})
        threading.Thread(target=_training_loop, daemon=True).start()
    elif name == "pause":
        _state = "paused"
        _paused.set()
        _emit("paused", {"global_step": _step})
    elif name == "resume":
        _state = "running"
        _paused.clear()
        _emit("resumed", {"global_step": _step})
    elif name == "stop":
        if MODE == "stop_ignored":
            return
        _state = "stopping"
        _emit("stopping", {"reason": "user"})
        _stop.set()
        _emit("stopped", {"global_step": _step, "checkpoint_path": "C:/tmp/fake-ckpt.pt", "reason": "user"})
        time.sleep(0.05)
        _finish_exit(0)
    elif name == "shutdown":
        _finish_exit(0)


def _reader() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            command = json.loads(line)
        except ValueError:
            continue
        if command.get("protocol") != "tpcp/1.0" or command.get("type") != "command":
            continue
        _handle(command)


def _hello() -> None:
    _emit(
        "hello",
        {
            "protocol_versions": ["tpcp/1.0"],
            "script_name": "fake",
            "script_version": "1.0",
            "capabilities": ["pause", "resume", "stop", "checkpoint"],
            "parameters_schema": None,
        },
    )


def main() -> None:
    if MODE == "exit_now":
        _finish_exit(7)
    if MODE == "no_hello":
        while True:
            time.sleep(0.1)

    _hello()
    if MODE == "crash":
        _finish_exit(3)
    if MODE == "truncate_json":
        sys.stdout.write('{"protocol":"tpcp/1.0","type":"event"')
        sys.stdout.flush()
        _finish_exit(0)
    if MODE == "silent_after_hello":
        while True:
            time.sleep(0.1)
    if MODE == "garbage_stdout":
        sys.stdout.write("this is not protocol output\n")
        sys.stdout.flush()
    if MODE == "huge_line":
        sys.stdout.write("x" * (1024 * 1024 + 10) + "\n")
        sys.stdout.flush()
    if MODE == "spoof_run":
        _emit(
            "heartbeat",
            {"state": "running", "global_step": 0},
            run_id_override=os.environ.get(
                "FAKE_SPOOF_RUN_ID", "00000000-0000-4000-8000-000000000000"
            ),
        )

    threading.Thread(target=_heartbeat_loop, daemon=True).start()
    threading.Thread(target=_reader, daemon=True).start()
    while True:
        time.sleep(0.1)


if __name__ == "__main__":
    main()
