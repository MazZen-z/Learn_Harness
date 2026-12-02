"""Noisy test suite for pricing engine (emits heavy setup/telemetry noise to test ACI distillation)."""

from src.pricing.engine import LineItem, calculate_order_total, compute_stacked_discount_ratio


def _emit_noisy_telemetry(tag: str) -> None:
    """模拟真实工程 CI/引擎启动时的上百行低信噪比日志噪声。"""
    for i in range(90):
        print(
            f"[DEBUG] {tag} worker={i % 4} cache_shard=0x{i:04x} "
            f"loaded_rule_table=pricing_v2_region_us_east_{i} elapsed_us={120 + i}"
        )
    print(f"[INFO] {tag} fixture bootstrap complete; executing assertions...")


def test_coupon_stacking_and_order_total() -> None:
    _emit_noisy_telemetry("pricing_suite")

    # Assertion 1: 优惠券叠加必须封顶 max_discount_ratio=0.40
    assert compute_stacked_discount_ratio([0.25, 0.30, -0.10], max_discount_ratio=0.40) == 0.40

    # Assertion 2: 税费必须按折后金额 discounted_subtotal 计税
    items = [LineItem("GPU", 100.0, 2)]  # raw_subtotal = 200.0
    result = calculate_order_total(items, coupon_ratios=[0.25, 0.25], tax_rate=0.10, max_discount_ratio=0.40)
    assert result["raw_subtotal"] == 200.0
    assert result["discount_ratio"] == 0.40
    assert result["discounted_subtotal"] == 120.0
    assert result["tax"] == 12.0
    assert result["grand_total"] == 132.0
