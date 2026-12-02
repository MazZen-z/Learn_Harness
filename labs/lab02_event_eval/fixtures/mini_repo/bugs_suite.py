"""
Lab 02 Eval Fixture: 含 5 个经典确定性 Bug 的迷你待修复代码库。
评测运行时，EvalRunner 会把整个 mini_repo 拷贝到独立临时沙箱，绝不修改本文件。
"""

from __future__ import annotations


def apply_tiered_discount(amount: float) -> float:
    """
    阶梯折扣规则（单位：元，保留 2 位小数）：
      - amount < 0: 抛出 ValueError
      - amount >= 500: 享 8 折 (0.80)
      - amount >= 200: 享 9 折 (0.90)
      - amount < 200:  无折扣 (1.00)
    """
    if amount < 0:
        raise ValueError("amount must be non-negative")
    # BUG 1: 条件顺序写反 + 边界漏掉等号，导致 >= 500 被 200 分支提前截走，且 200 本身无折扣
    if amount > 200:
        return round(amount * 0.90, 2)
    if amount > 500:
        return round(amount * 0.80, 2)
    return round(amount, 2)


def moving_average(values: list[float], window: int) -> list[float]:
    """
    计算长度为 window 的滑动窗口平均值（保留 4 位小数）。
    要求：window <= 0 抛 ValueError；len(values) < window 返回空列表。
    """
    if window <= 0:
        raise ValueError("window must be positive")
    if len(values) < window:
        return []
    result: list[float] = []
    # BUG 2: Off-by-one，漏掉了最后一个窗口（应为 len(values) - window + 1）
    for i in range(len(values) - window):
        chunk = values[i : i + window]
        result.append(round(sum(chunk) / window, 4))
    return result


def parse_kv_lines(raw_text: str) -> dict[str, str]:
    """
    解析多行 key=value 文本：
      - 忽略空行和以 '#' 开头的注释行
      - 去除 key 和 value 两端空白
      - value 本身允许包含 '='（例如 base64 Token 或 URL 参数），只能按第一个 '=' 切分
    """
    parsed: dict[str, str] = {}
    for line in raw_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        # BUG 3: 未限制 maxsplit=1，遇到 value 内含 '=' 时直接触发 ValueError
        key, value = stripped.split("=")
        parsed[key.strip()] = value.strip()
    return parsed


def merge_intervals(intervals: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """
    合并所有重叠或端点相接（如 (1, 3) 与 (3, 5)）的闭区间，按左端点升序返回。
    输入区间列表可能未排序，且不得原地修改调用方传入的列表。
    """
    if not intervals:
        return []
    # BUG 4: 未先按左端点排序，且比较用了 '<' 漏掉端点相接情况 (prev_end == start)
    merged: list[tuple[int, int]] = [intervals[0]]
    for start, end in intervals[1:]:
        prev_start, prev_end = merged[-1]
        if start < prev_end:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def compute_backoff_ms(attempt: int, base_ms: int = 100, max_ms: int = 5000) -> int:
    """
    计算指数退避等待时长（毫秒）：
      - attempt < 0 或 base_ms <= 0 或 max_ms <= 0 抛出 ValueError
      - 公式：min(base_ms * (2 ** attempt), max_ms)
        例如 attempt=0 -> 100, attempt=1 -> 200, attempt=2 -> 400, attempt=10 -> 5000
    """
    if attempt < 0 or base_ms <= 0 or max_ms <= 0:
        raise ValueError("invalid backoff parameters")
    # BUG 5: 写成了线性乘法且未做 max_ms 上限截断
    return base_ms * (attempt + 1)
