#!/usr/bin/env python3
"""Controllable linear-regression training example for the desktop controller.

Run it through the controller (or manually with TPCP commands on stdin). The
SDK owns stdout for protocol messages; normal logs go to stderr.

    python train.py --control-stdio [--checkpoint-dir DIR]

The dataset and batch order are deterministic for a given seed, so resuming
from a checkpoint continues with exactly the same next batch.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
import time
from pathlib import Path

_REPO_SDK = Path(__file__).resolve().parents[2] / "sdk" / "python"
if _REPO_SDK.is_dir():
    sys.path.insert(0, str(_REPO_SDK))

from training_debugger import RunConfig, TrainingDebugger, TrainingStopped  # noqa: E402

N_SAMPLES = 256
TRUE_WEIGHT = 2.0
TRUE_BIAS = -1.0
MOMENTUM = 0.9
DEFAULT_CHECKPOINT_EVERY = 20
PARAMETERS_SCHEMA = {
    "type": "object",
    "properties": {
        "learning_rate": {"type": "number", "exclusiveMinimum": 0},
        "loss_function": {"type": "string", "enum": ["mse", "mae"]},
        "batch_size": {"type": "integer", "minimum": 1},
        "epochs": {"type": "integer", "minimum": 1},
        "max_steps": {"type": "integer", "minimum": 1},
        "seed": {"type": "integer"},
        "extra": {"type": "object"},
    },
    "required": ["learning_rate", "loss_function", "batch_size", "epochs", "seed"],
}


def build_dataset(seed: int) -> list[tuple[float, float]]:
    rng = random.Random(seed)
    data = []
    for index in range(N_SAMPLES):
        x = (index - N_SAMPLES / 2) / N_SAMPLES * 4.0
        noise = rng.uniform(-0.1, 0.1)
        data.append((x, TRUE_WEIGHT * x + TRUE_BIAS + noise))
    return data


class Trainer:
    def __init__(self, config: RunConfig, checkpoint_dir: Path):
        if config.loss_function not in ("mse", "mae"):
            raise ValueError(f"unsupported loss_function {config.loss_function!r}")
        self.config = config
        self.checkpoint_dir = checkpoint_dir
        self.checkpoint_dir.mkdir(parents=True, exist_ok=True)
        self.data = build_dataset(config.seed)
        self.weight = 0.0
        self.bias = 0.0
        self.velocity_weight = 0.0
        self.velocity_bias = 0.0
        self.step = 0
        self.steps_per_epoch = math.ceil(N_SAMPLES / config.batch_size)
        self.total_steps = config.max_steps or config.epochs * self.steps_per_epoch
        every = config.extra.get("checkpoint_every", DEFAULT_CHECKPOINT_EVERY)
        self.checkpoint_every = int(every) if int(every) > 0 else DEFAULT_CHECKPOINT_EVERY
        self.step_delay = max(0.0, float(config.extra.get("step_delay", 0.0)))
        if config.resume_from:
            self.load(config.resume_from)

    # --- training ---------------------------------------------------------

    def batch(self, step: int) -> list[tuple[float, float]]:
        start = (step * self.config.batch_size) % N_SAMPLES
        size = self.config.batch_size
        return [self.data[(start + offset) % N_SAMPLES] for offset in range(size)]

    def train_step(self) -> float:
        samples = self.batch(self.step)
        grad_weight = 0.0
        grad_bias = 0.0
        loss = 0.0
        for x, target in samples:
            prediction = self.weight * x + self.bias
            error = prediction - target
            if self.config.loss_function == "mse":
                loss += error * error
                grad_weight += 2.0 * error * x / len(samples)
                grad_bias += 2.0 * error / len(samples)
            else:
                loss += abs(error)
                sign = 1.0 if error > 0 else (-1.0 if error < 0 else 0.0)
                grad_weight += sign * x / len(samples)
                grad_bias += sign / len(samples)
        loss /= len(samples)

        self.velocity_weight = MOMENTUM * self.velocity_weight - self.config.learning_rate * grad_weight
        self.velocity_bias = MOMENTUM * self.velocity_bias - self.config.learning_rate * grad_bias
        self.weight += self.velocity_weight
        self.bias += self.velocity_bias
        self.step += 1
        if self.step_delay:
            time.sleep(self.step_delay)
        return loss

    # --- checkpoints ------------------------------------------------------

    def save_checkpoint(self, global_step: int) -> str:
        path = self.checkpoint_dir / f"linear-regression-step-{global_step}.json"
        state = {
            "format": "linear-regression/1",
            "global_step": global_step,
            "weight": self.weight,
            "bias": self.bias,
            "velocity_weight": self.velocity_weight,
            "velocity_bias": self.velocity_bias,
            "seed": self.config.seed,
            "loss_function": self.config.loss_function,
            "batch_size": self.config.batch_size,
        }
        path.write_text(json.dumps(state), encoding="utf-8")
        return str(path)

    def load(self, path: str) -> None:
        state = json.loads(Path(path).read_text(encoding="utf-8"))
        if state.get("format") != "linear-regression/1":
            raise ValueError(f"unsupported checkpoint format in {path}")
        if state.get("seed") != self.config.seed or state.get("batch_size") != self.config.batch_size:
            raise ValueError("checkpoint was created with different data parameters")
        self.weight = float(state["weight"])
        self.bias = float(state["bias"])
        self.velocity_weight = float(state["velocity_weight"])
        self.velocity_bias = float(state["velocity_bias"])
        self.step = int(state["global_step"])


def run(checkpoint_dir: Path) -> int:
    # The controller requires absolute checkpoint paths for continuation.
    checkpoint_dir = checkpoint_dir.resolve()
    holder: dict[str, Trainer] = {}

    def on_checkpoint(global_step: int) -> str:
        return holder["trainer"].save_checkpoint(global_step)

    debugger = TrainingDebugger(
        script_name="linear-regression",
        script_version="1.0",
        capabilities=["pause", "resume", "stop", "checkpoint"],
        on_checkpoint=on_checkpoint,
    )
    try:
        return _train(debugger, checkpoint_dir, holder)
    except TrainingStopped as exc:
        print(f"linear-regression: stopped ({exc.reason}) at step {exc.global_step}")
        return 0
    except Exception as exc:  # noqa: BLE001 - report every training failure to the controller
        debugger.fail("TRAINING_ERROR", str(exc))
        print(f"linear-regression: failed: {exc}")
        return 1
    finally:
        debugger.close()


def _train(debugger: TrainingDebugger, checkpoint_dir: Path, holder: dict[str, Trainer]) -> int:
    debugger.handshake(parameters_schema=PARAMETERS_SCHEMA)
    config = debugger.wait_for_start()
    trainer = Trainer(config, checkpoint_dir)
    holder["trainer"] = trainer

    mode = f"resumed from {config.resume_from}" if config.resume_from else "fresh start"
    print(
        f"linear-regression: {mode}; lr={config.learning_rate} "
        f"loss={config.loss_function} batch={config.batch_size} "
        f"steps={trainer.total_steps}"
    )

    debugger.poll(trainer.step)
    while trainer.step < trainer.total_steps:
        loss = trainer.train_step()
        epoch = min(config.epochs, (trainer.step - 1) // trainer.steps_per_epoch + 1)
        debugger.report_metric(trainer.step, {"loss": loss, "weight": trainer.weight}, epoch=epoch)
        debugger.report_progress(
            trainer.step,
            total_steps=trainer.total_steps,
            epoch=epoch,
            total_epochs=config.epochs,
        )
        if trainer.step % trainer.checkpoint_every == 0:
            path = trainer.save_checkpoint(trainer.step)
            debugger.report_checkpoint(path, trainer.step, complete=True)
        debugger.poll(trainer.step)

    debugger.complete(trainer.step)
    print(f"linear-regression: completed at step {trainer.step}; w={trainer.weight:.4f} b={trainer.bias:.4f}")
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--control-stdio", action="store_true", required=True, help="enable TPCP control")
    parser.add_argument("--checkpoint-dir", default="checkpoints", help="directory for checkpoint files")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    return run(Path(args.checkpoint_dir))


if __name__ == "__main__":
    sys.exit(main())
