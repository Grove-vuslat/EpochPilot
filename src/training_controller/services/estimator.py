"""ETA estimation from progress events, using monotonic time for durations."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable

from training_controller.domain.models import ensure_utc, utc_now

DEFAULT_ALPHA = 0.2
DEFAULT_MIN_SAMPLES = 5
_EPSILON = 1e-9


@dataclass(frozen=True)
class ProgressSample:
    run_id: str
    global_step: int
    total_steps: int | None
    monotonic: float
    epoch: int | None = None
    total_epochs: int | None = None


@dataclass(frozen=True)
class Estimate:
    remaining_seconds: float
    eta: datetime
    sample_count: int


@dataclass(frozen=True)
class _Point:
    step: int
    monotonic: float


class TimeEstimator:
    """Per-run EWMA of seconds-per-step; durations come from monotonic samples."""

    def __init__(
        self,
        *,
        alpha: float = DEFAULT_ALPHA,
        min_samples: int = DEFAULT_MIN_SAMPLES,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        if not 0.0 < alpha <= 1.0:
            raise ValueError("alpha must be in (0, 1]")
        if min_samples < 1:
            raise ValueError("min_samples must be >= 1")
        self.alpha = alpha
        self.min_samples = min_samples
        self._clock = clock
        self._points: dict[str, _Point] = {}
        self._ema: dict[str, float] = {}
        self._samples: dict[str, int] = {}
        self._totals: dict[str, int | None] = {}
        self._estimates: dict[str, Estimate] = {}
        self._paused: set[str] = set()

    def observe(self, progress: ProgressSample) -> Estimate | None:
        run_id = progress.run_id
        if run_id in self._paused:
            return self._estimates.get(run_id)

        previous = self._points.get(run_id)
        if previous is None:
            self._points[run_id] = _Point(progress.global_step, progress.monotonic)
            self._totals[run_id] = progress.total_steps
            return self._estimates.get(run_id)

        if progress.global_step == previous.step:
            return self._estimates.get(run_id)

        if progress.global_step < previous.step:
            self._clear_run_stats(run_id)
            self._points[run_id] = _Point(progress.global_step, progress.monotonic)
            self._totals[run_id] = progress.total_steps
            return None

        elapsed = progress.monotonic - previous.monotonic
        if elapsed <= 0.0:
            return self._estimates.get(run_id)

        seconds_per_step = elapsed / (progress.global_step - previous.step)
        ema = self._ema.get(run_id)
        self._ema[run_id] = (
            seconds_per_step if ema is None else self.alpha * seconds_per_step + (1.0 - self.alpha) * ema
        )
        self._samples[run_id] = self._samples.get(run_id, 0) + 1
        self._points[run_id] = _Point(progress.global_step, progress.monotonic)
        self._totals[run_id] = progress.total_steps

        total_steps = self._totals[run_id]
        if total_steps is None or self._samples[run_id] < self.min_samples:
            self._estimates.pop(run_id, None)
            return None

        remaining = max(0.0, (total_steps - progress.global_step) * self._ema[run_id])
        estimate = Estimate(
            remaining_seconds=remaining,
            eta=self._clock() + timedelta(seconds=remaining),
            sample_count=self._samples[run_id],
        )
        self._estimates[run_id] = estimate
        return estimate

    def mark_paused(self, run_id: str) -> None:
        """Exclude the following interval; keep samples and the last displayed estimate."""
        self._paused.add(run_id)
        self._points.pop(run_id, None)

    def mark_resumed(self, run_id: str) -> None:
        self._paused.discard(run_id)
        self._points.pop(run_id, None)

    def estimate(self, run_id: str) -> Estimate | None:
        return self._estimates.get(run_id)

    def sample_count(self, run_id: str) -> int:
        return self._samples.get(run_id, 0)

    def is_paused(self, run_id: str) -> bool:
        return run_id in self._paused

    def reset(self, run_id: str) -> None:
        self._clear_run_stats(run_id)
        self._totals.pop(run_id, None)
        self._paused.discard(run_id)

    def _clear_run_stats(self, run_id: str) -> None:
        self._points.pop(run_id, None)
        self._ema.pop(run_id, None)
        self._samples.pop(run_id, None)
        self._estimates.pop(run_id, None)


def planned_stop_precedes_eta(estimate: Estimate | None, planned_stop: datetime | None) -> bool:
    """True when a scheduled stop will fire before natural completion; never alters ETA."""
    if estimate is None or planned_stop is None:
        return False
    return ensure_utc(planned_stop) < estimate.eta - timedelta(seconds=_EPSILON)
