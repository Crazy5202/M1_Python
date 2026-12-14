"""Разделение ошибок и политика повторов: permanent/transient, backoff, jitter."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

import pytest
from lab4_helpers import FakeClock, policy

from school_lab.retry import (
    FLAGGED_CODES,
    PERMANENT_CODES,
    TRANSIENT_CODES,
    ErrorClass,
    RetryPolicy,
    classify_error,
)


@pytest.mark.parametrize("code", sorted(TRANSIENT_CODES))
def test_model_failures_are_transient(code: str) -> None:
    assert classify_error(code) is ErrorClass.TRANSIENT


@pytest.mark.parametrize(
    "code",
    [
        "invalid_json",
        "schema_error",
        "input_too_long",
        "invalid_model_response",
        "invalid_evidence",
        "feature_schema_mismatch",
        "stale_artifact",
        "analysis_error",
        "cancelled",
    ],
)
def test_permanent_codes_are_not_repeated(code: str) -> None:
    assert classify_error(code) is ErrorClass.PERMANENT
    assert not policy(max_attempts=5).should_retry(code, 1)


@pytest.mark.parametrize("code", sorted(FLAGGED_CODES))
def test_flagged_codes_retry_only_by_policy(code: str) -> None:
    default = policy()
    assert not default.should_retry(code, 1)

    assert default.should_retry(code, 1) is False
    enabled = RetryPolicy(
        retry_job_timeout=True,
        retry_internal_error=True,
        retry_interrupted=True,
    )
    assert enabled.should_retry(code, 1) is True


def test_retry_is_bounded_by_max_attempts() -> None:
    bounded = policy(max_attempts=3)

    assert bounded.should_retry("model_unavailable", 1) is True
    assert bounded.should_retry("model_unavailable", 2) is True
    assert bounded.should_retry("model_unavailable", 3) is False


def test_exhausted_is_reported_only_for_retryable_codes() -> None:
    bounded = policy(max_attempts=3)

    assert bounded.exhausts_retries("model_unavailable", 2) is False
    assert bounded.exhausts_retries("model_unavailable", 3) is True
    # Постоянные коды не повторяются, поэтому исчерпанием не считаются:
    # у них сохраняется собственный код ошибки.
    assert bounded.exhausts_retries("invalid_model_response", 3) is False
    # Флаговый код без флага тоже не «исчерпан» — он просто не повторяется.
    assert bounded.exhausts_retries("job_timeout", 1) is False
    assert policy(max_attempts=5, retry_job_timeout=True).exhausts_retries("job_timeout", 5)


def test_unknown_code_is_treated_as_permanent() -> None:
    assert classify_error("something_new") is ErrorClass.PERMANENT
    assert not policy().should_retry("something_new", 1)


def test_backoff_grows_exponentially() -> None:
    fixed = RetryPolicy(base_delay_s=1.0, backoff_factor=2.0, jitter_ratio=0.0)

    assert [fixed.delay_for(attempt) for attempt in (1, 2, 3, 4)] == [1.0, 2.0, 4.0, 8.0]


def test_backoff_is_capped() -> None:
    fixed = RetryPolicy(base_delay_s=10.0, backoff_factor=10.0, max_delay_s=15.0, jitter_ratio=0.0)

    assert fixed.delay_for(5) == 15.0


def test_jitter_is_bounded_and_deterministic() -> None:
    first = RetryPolicy(base_delay_s=1.0, jitter_ratio=0.5, rng=random.Random(42))
    second = RetryPolicy(base_delay_s=1.0, jitter_ratio=0.5, rng=random.Random(42))

    values = [first.delay_for(4) for _ in range(5)]
    assert values == [second.delay_for(4) for _ in range(5)]
    assert all(8.0 * 0.5 <= value <= 8.0 * 1.5 for value in values)
    assert len(set(values)) > 1


def test_zero_base_delay_means_no_wait() -> None:
    immediate = policy(base_delay_s=0.0)

    assert immediate.delay_for(1) == 0.0
    moment, delay = immediate.not_before(1)
    assert delay == 0.0
    assert moment == FakeClock()()


def test_not_before_uses_injected_clock() -> None:
    clock = FakeClock(datetime(2026, 12, 13, 12, 0, 0, tzinfo=UTC))
    configured = RetryPolicy(base_delay_s=5.0, jitter_ratio=0.0, clock=clock)

    moment, delay = configured.not_before(1)

    assert delay == 5.0
    assert moment == clock.now + timedelta(seconds=5)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_attempts": 0},
        {"base_delay_s": -1.0},
        {"backoff_factor": 0.5},
        {"jitter_ratio": 1.0},
        {"max_delay_s": -1.0},
    ],
)
def test_policy_rejects_invalid_values(kwargs) -> None:
    with pytest.raises(ValueError):
        RetryPolicy(**kwargs)


def test_permanent_codes_are_all_known() -> None:
    assert {"schema_error", "invalid_model_response"} <= PERMANENT_CODES
