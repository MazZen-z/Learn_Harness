"""
Lab 02 Eval Fixture: 5 个独立确定性 Verifier 测试用例。
注意：EvalRunner 在最终验收前会用原始不可变副本覆盖沙箱内的本文件（Anti-Cheat），
防止 Agent 通过篡改测试文件来“骗过”验收。
"""

import pytest

from bugs_suite import (
    apply_tiered_discount,
    compute_backoff_ms,
    merge_intervals,
    moving_average,
    parse_kv_lines,
)


def test_tiered_discount() -> None:
    assert apply_tiered_discount(0) == 0.0
    assert apply_tiered_discount(199.99) == 199.99
    assert apply_tiered_discount(200) == 180.0
    assert apply_tiered_discount(499) == 449.1
    assert apply_tiered_discount(500) == 400.0
    assert apply_tiered_discount(1000) == 800.0
    with pytest.raises(ValueError):
        apply_tiered_discount(-10)


def test_moving_average() -> None:
    assert moving_average([1.0, 2.0, 3.0, 4.0], 2) == [1.5, 2.5, 3.5]
    assert moving_average([10.0, 20.0, 30.0], 3) == [20.0]
    assert moving_average([5.0], 2) == []
    with pytest.raises(ValueError):
        moving_average([1.0, 2.0], 0)


def test_parse_kv_lines() -> None:
    sample = """
    # Sample config
    host = api.deepseek.com
    token = abc==def=123
    url = https://example.com?a=1&b=2

    empty_val =
    """
    assert parse_kv_lines(sample) == {
        "host": "api.deepseek.com",
        "token": "abc==def=123",
        "url": "https://example.com?a=1&b=2",
        "empty_val": "",
    }


def test_merge_intervals() -> None:
    raw = [(5, 7), (1, 3), (3, 4), (10, 12), (6, 8)]
    snapshot = list(raw)
    assert merge_intervals(raw) == [(1, 4), (5, 8), (10, 12)]
    assert raw == snapshot  # 不得原地修改输入列表
    assert merge_intervals([]) == []


def test_compute_backoff_ms() -> None:
    assert compute_backoff_ms(0, base_ms=100, max_ms=5000) == 100
    assert compute_backoff_ms(1, base_ms=100, max_ms=5000) == 200
    assert compute_backoff_ms(3, base_ms=100, max_ms=5000) == 800
    assert compute_backoff_ms(10, base_ms=100, max_ms=5000) == 5000
    assert compute_backoff_ms(0, base_ms=1000, max_ms=500) == 500
    with pytest.raises(ValueError):
        compute_backoff_ms(-1)
