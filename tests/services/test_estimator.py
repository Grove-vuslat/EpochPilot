from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from training_controller.services.estimator import (
    Estimate,
    ProgressSample,
    TimeEstimator,
    planned_stop_precedes_eta,
)

NOW = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)


def sample(
    step: int,
    monotonic: float,
    *,
    run_id: str = "run-1",
    total_steps: int | None = 1000,
    epoch: int | None = 0,
) -> ProgressSample:
    return ProgressSample(
        run_id=run_id,
        global_step=step,
        total_steps=total_steps,
        monotonic=monotonic,
        epoch=epoch,
    )


@pytest.fixture
def estimator() -> TimeEstimator:
    return TimeEstimator(alpha=0.2, min_samples=5, clock=lambda: NOW)


def feed_constant(
    estimator: TimeEstimator,
    *,
    start_step: int = 0,
    start_time: float = 0.0,
    count: int,
    seconds_per_step: float = 0.1,
    total_steps: int | None = 1000,
    run_id: str = "run-1",
) -> Estimate | None:
    result = None
    for index in range(count + 1):
        result = estimator.observe(
            sample(
                start_step + index,
                start_time + index * seconds_per_step,
                total_steps=total_steps,
                run_id=run_id,
            )
        )
    return result


def test_no_estimate_before_minimum_samples(estimator):
    assert feed_constant(estimator, count=4) is None
    assert estimator.sample_count("run-1") == 4


def test_estimate_after_five_samples_with_constant_speed(estimator):
    result = feed_constant(estimator, count=5, seconds_per_step=0.1)
    assert result is not None
    assert result.sample_count == 5
    assert result.remaining_seconds == pytest.approx(995 * 0.1)
    assert result.eta == NOW + timedelta(seconds=99.5)


def test_ema_follows_alpha_for_variable_step_times(estimator):
    estimator.observe(sample(0, 0.0))
    deltas = [0.1, 0.2, 0.3, 0.4, 0.5]
    for index, delta in enumerate(deltas, start=1):
        result = estimator.observe(sample(index, sum(deltas[:index])))
    expected_ema = 0.26384
    assert result is not None
    assert result.sample_count == 5
    assert result.remaining_seconds == pytest.approx((1000 - 5) * expected_ema)


def test_duplicate_step_is_ignored(estimator):
    feed_constant(estimator, count=3, seconds_per_step=0.1)
    before = estimator.sample_count("run-1")
    cached = estimator.observe(sample(3, 55.0))
    assert estimator.sample_count("run-1") == before
    assert cached is None
    assert estimator.estimate("run-1") is None


def test_step_rollback_resets_history(estimator):
    result = feed_constant(estimator, count=5, seconds_per_step=0.1)
    assert result is not None

    assert estimator.observe(sample(2, 50.0)) is None
    assert estimator.sample_count("run-1") == 0
    assert estimator.estimate("run-1") is None

    result = feed_constant(estimator, start_step=2, start_time=50.0, count=5, seconds_per_step=0.2)
    assert result is not None
    assert result.sample_count == 5
    assert result.remaining_seconds == pytest.approx((1000 - 7) * 0.2)


def test_total_steps_null_returns_no_numeric_eta_but_keeps_samples(estimator):
    result = feed_constant(estimator, count=8, total_steps=None)
    assert result is None
    assert estimator.sample_count("run-1") == 8

    result = estimator.observe(sample(9, 0.9, total_steps=1000))
    assert result is not None
    assert result.sample_count == 9
    assert result.remaining_seconds == pytest.approx((1000 - 9) * 0.1)


def test_paused_gap_is_not_counted_and_resume_reestablishes_baseline(estimator):
    feed_constant(estimator, count=5, seconds_per_step=0.1)
    first = estimator.estimate("run-1")
    assert first is not None

    estimator.mark_paused("run-1")
    during_pause = estimator.observe(sample(6, 500.0))
    assert during_pause is not None
    assert estimator.sample_count("run-1") == 5

    estimator.mark_resumed("run-1")
    assert estimator.observe(sample(6, 500.1)) is not None
    assert estimator.sample_count("run-1") == 5
    result = estimator.observe(sample(7, 500.2))
    assert result is not None
    assert result.sample_count == 6
    assert result.remaining_seconds == pytest.approx((1000 - 7) * 0.1)


def test_runs_are_isolated_and_reset_clears_one_run(estimator):
    feed_constant(estimator, count=5, run_id="run-a")
    assert estimator.estimate("run-a") is not None
    assert estimator.estimate("run-b") is None

    assert estimator.observe(sample(3, 0.1, run_id="run-b")) is None
    assert estimator.sample_count("run-b") == 0

    assert estimator.estimate("run-a") is not None
    estimator.reset("run-a")
    assert estimator.estimate("run-a") is None
    assert estimator.sample_count("run-a") == 0


def test_planned_stop_earlier_than_eta_is_reported_without_clamping(estimator):
    estimate = feed_constant(estimator, count=5, seconds_per_step=0.1)
    assert estimate is not None
    planned_stop = estimate.eta - timedelta(minutes=1)

    assert planned_stop_precedes_eta(estimate, planned_stop) is True
    assert estimate.eta == NOW + timedelta(seconds=99.5)
    assert planned_stop_precedes_eta(estimate, estimate.eta + timedelta(minutes=1)) is False
    assert planned_stop_precedes_eta(None, planned_stop) is False


def test_validates_configuration():
    with pytest.raises(ValueError):
        TimeEstimator(alpha=0.0)
    with pytest.raises(ValueError):
        TimeEstimator(alpha=1.5)
    with pytest.raises(ValueError):
        TimeEstimator(min_samples=0)
