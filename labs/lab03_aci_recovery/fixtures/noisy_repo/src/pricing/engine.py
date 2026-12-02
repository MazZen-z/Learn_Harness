"""
Pricing Engine Fixture (Dual-Bug Multi-Region Module)
包含两处相距约 60 行的独立 Bug：
  - Bug 1 (顶部): 优惠券叠加折扣上限校验缺失，导致叠加可超过 max_discount_ratio。
  - Bug 2 (底部): 税费计算未先扣减折扣后金额（按原价计税），且未使用四舍五入到分。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class LineItem:
    sku: str
    unit_price: float
    qty: int

    def subtotal(self) -> float:
        if self.unit_price < 0 or self.qty < 0:
            raise ValueError("unit_price and qty must be non-negative")
        return self.unit_price * self.qty


def compute_stacked_discount_ratio(
    coupon_ratios: list[float],
    max_discount_ratio: float = 0.40,
) -> float:
    """
    计算多张百分比优惠券叠加后的总折扣率（例如 [0.15, 0.30] -> 0.45，封顶 0.40）。
    要求：忽略 <= 0 的无效券；总折扣率严格限制在 [0.0, max_discount_ratio]。
    """
    valid = [r for r in coupon_ratios if r > 0]
    total = sum(valid)
    # BUG 1: 缺少封顶保护 min(total, max_discount_ratio)
    return round(total, 4)


def format_currency(amount: float, currency: str = "USD") -> str:
    """辅助函数（隔离两个 Bug 区域，模拟真实代码文件跨度）。"""
    symbols = {"USD": "$", "EUR": "€", "CNY": "¥"}
    sym = symbols.get(currency, f"{currency} ")
    return f"{sym}{amount:,.2f}"


def summarize_cart_skus(items: list[LineItem]) -> dict[str, int]:
    """辅助函数：按 SKU 汇总商品件数。"""
    counts: dict[str, int] = {}
    for item in items:
        counts[item.sku] = counts.get(item.sku, 0) + item.qty
    return counts


def validate_tax_rate(tax_rate: float) -> float:
    """辅助函数：校验税率范围 [0.0, 1.0]。"""
    if not (0.0 <= tax_rate <= 1.0):
        raise ValueError(f"tax_rate out of range: {tax_rate}")
    return tax_rate


def calculate_order_total(
    items: list[LineItem],
    coupon_ratios: list[float],
    tax_rate: float = 0.10,
    max_discount_ratio: float = 0.40,
) -> dict[str, float]:
    """
    计算订单明细：
      1. raw_subtotal = sum(item.subtotal())
      2. discount_ratio = compute_stacked_discount_ratio(coupon_ratios, max_discount_ratio)
      3. discounted_subtotal = round(raw_subtotal * (1 - discount_ratio), 2)
      4. tax = round(discounted_subtotal * tax_rate, 2)  (按折后价计税！)
      5. grand_total = round(discounted_subtotal + tax, 2)
    """
    validate_tax_rate(tax_rate)
    raw_subtotal = round(sum(i.subtotal() for i in items), 2)
    discount_ratio = compute_stacked_discount_ratio(coupon_ratios, max_discount_ratio)
    discounted_subtotal = round(raw_subtotal * (1.0 - discount_ratio), 2)
    # BUG 2: 错误地按 raw_subtotal 计税，而不是按折后金额 discounted_subtotal 计税
    tax = round(raw_subtotal * tax_rate, 2)
    grand_total = round(discounted_subtotal + tax, 2)
    return {
        "raw_subtotal": raw_subtotal,
        "discount_ratio": discount_ratio,
        "discounted_subtotal": discounted_subtotal,
        "tax": tax,
        "grand_total": grand_total,
    }
