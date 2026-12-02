"""Noisy test suite for rate limiter (emits heavy telemetry noise to test ACI distillation)."""

import pytest

from src.scheduler.rate_limiter import TokenBucket


def _emit_noisy_telemetry(tag: str) -> None:
    for i in range(90):
        print(
            f"[SETUP] {tag} monotonic_clock_probe={i:03d} jitter_ns={350 + i} "
            f"scheduler_ring=slot_{i % 8} status=ONLINE"
        )
    print(f"[INFO] {tag} scheduler fixture ready")


def test_refill_cap_clock_skew_and_cost_validation() -> None:
    _emit_noisy_telemetry("rate_limiter_suite")

    bucket = TokenBucket.create(capacity=10.0, refill_rate_per_sec=2.0, now=100.0)
    assert bucket.allow(cost=6.0, now=100.0) is True
    assert bucket.tokens == 4.0

    # Assertion 1: 经过很长时间后，令牌上限必须被钳制在 capacity=10.0
    assert bucket.refill(now=200.0) == 10.0

    # Assertion 2: 时钟回拨 (now < last_ts) 不得扣减令牌，也不得回退 last_ts
    assert bucket.refill(now=150.0) == 10.0
    assert bucket.last_ts == 200.0

    # Assertion 3: 非正 cost 必须抛 ValueError
    with pytest.raises(ValueError):
        bucket.allow(cost=0.0, now=201.0)
    with pytest.raises(ValueError):
        bucket.allow(cost=-5.0, now=201.0)
