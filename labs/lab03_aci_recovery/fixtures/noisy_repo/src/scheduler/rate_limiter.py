"""
Token Bucket Rate Limiter Fixture (Dual-Bug Multi-Region Module)
包含两处相距约 55 行的独立 Bug：
  - Bug 1 (顶部): refill() 补充令牌后未按 capacity 封顶，导致突发容量失控。
  - Bug 2 (底部): allow() 未拒绝 cost <= 0，且在时钟回拨 (now < last_ts) 时扣成负令牌。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class TokenBucket:
    capacity: float
    refill_rate_per_sec: float
    tokens: float
    last_ts: float

    @classmethod
    def create(cls, capacity: float, refill_rate_per_sec: float, now: float = 0.0) -> TokenBucket:
        if capacity <= 0 or refill_rate_per_sec <= 0:
            raise ValueError("capacity and refill_rate_per_sec must be positive")
        return cls(
            capacity=float(capacity),
            refill_rate_per_sec=float(refill_rate_per_sec),
            tokens=float(capacity),
            last_ts=float(now),
        )

    def refill(self, now: float) -> float:
        """按时间差补充令牌：时钟回拨时 elapsed 应钳制为 0；总令牌不得超过 capacity。"""
        elapsed = now - self.last_ts
        # BUG 1: 未处理 elapsed < 0 的时钟回拨，也未用 min(self.capacity, ...) 封顶
        self.tokens = self.tokens + elapsed * self.refill_rate_per_sec
        self.last_ts = now
        return self.tokens

    def snapshot(self) -> dict[str, float]:
        """辅助函数：导出当前桶状态快照。"""
        return {
            "capacity": self.capacity,
            "refill_rate_per_sec": self.refill_rate_per_sec,
            "tokens": round(self.tokens, 4),
            "last_ts": self.last_ts,
        }

    def estimate_wait_sec(self, cost: float) -> float:
        """辅助函数：估算还需等待多少秒才能满足 cost。"""
        if cost <= self.tokens:
            return 0.0
        return round((cost - self.tokens) / self.refill_rate_per_sec, 4)

    def allow(self, cost: float, now: float) -> bool:
        """
        尝试消费 cost 个令牌：
          - cost <= 0 必须抛出 ValueError
          - 先按 now 补充令牌，若 self.tokens >= cost 则扣减并返回 True，否则不扣减返回 False
        """
        # BUG 2: 缺少 cost <= 0 校验（允许传入 0 或负数凭空给桶加令牌！）
        self.refill(now)
        if self.tokens >= cost:
            self.tokens -= cost
            return True
        return False
