"""
Lab 03 · Module 3: 错误指纹分类、死循环打断与熔断器（ErrorRecoveryGuard）

对应 UE_DSH_RSI_Engineering_Spec.md 中 `dsh-plugin-ue-error-recovery` 的核心机理：
  1. 错误指纹归类（Fingerprinting）：把千奇百怪的原始报错归一化为稳定错误类别
     （SYNTAX_ERROR / MATCH_NOT_FOUND / PATH_NOT_FOUND / ASSERT_FAIL / JSON_DECODE_ERROR 等）。
  2. 模式化自修提示（Pattern Hint）：首次出现已知高频错因时，立刻追加精准排查指引。
  3. 死循环打断（Loop Breaker）：同一指纹连续出现 >= 2 次时，在 tool 返回尾部追加
     强干预指令，强制要求模型停止盲试、先回读源码再改（且绝不篡改 system 前缀，保 KV Cache）。
  4. 连续错误熔断（Circuit Breaker）：连续报错达到上限（默认 5 次）立即熔断止损。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal


ERROR_PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    (
        "SYNTAX_ERROR",
        re.compile(r"SyntaxError|IndentationError|SYNTAX_ROLLBACK", re.IGNORECASE),
        "Your edit produced invalid Python syntax and was rolled back. "
        "Re-read the surrounding 20 lines with read_file to check indentation and brackets.",
    ),
    (
        "MATCH_NOT_FOUND",
        re.compile(r"old_text.*not found|matched \d+ locations|AMBIGUOUS_MATCH", re.IGNORECASE),
        "Target text did not uniquely match the current file. "
        "Call read_file on that region and copy exact whitespace + 3 lines of context.",
    ),
    (
        "PATH_NOT_FOUND",
        re.compile(r"File not found|No such file|not a directory|FileNotFoundError", re.IGNORECASE),
        "Do not guess nested paths. Call list_files('.') once to see all valid project paths.",
    ),
    (
        "JSON_DECODE_ERROR",
        re.compile(r"Invalid JSON arguments|JSONDecodeError", re.IGNORECASE),
        "Escape newlines (\\n) and quotes properly inside the JSON arguments object.",
    ),
    (
        "ASSERT_FAIL",
        re.compile(r"AssertionError|FAILED|assert ", re.IGNORECASE),
        "Inspect the exact expected vs actual values in the failure summary, "
        "then re-read the corresponding function in src/ before editing.",
    ),
    (
        "IMPORT_ERROR",
        re.compile(r"ImportError|ModuleNotFoundError|NameError", re.IGNORECASE),
        "Verify symbol names and module paths against the actual files in src/.",
    ),
]


def classify_error_fingerprint(tool_name: str, output: str) -> str:
    """将具体报错文本归一化为稳定的错误指纹，用于跨轮次重复检测。"""
    for category, pattern, _ in ERROR_PATTERNS:
        if pattern.search(output):
            return f"{tool_name}:{category}"
    # 兜底：取第一行并剥离变化的行号/数字
    first_line = (output.splitlines()[0] if output else "UNKNOWN")[:80]
    normalized = re.sub(r"\d+", "<N>", first_line)
    return f"{tool_name}:GENERIC:{normalized}"


def lookup_pattern_hint(fingerprint: str) -> str | None:
    parts = fingerprint.split(":", 2)
    category = parts[1] if len(parts) >= 2 else ""
    for cat, _, hint in ERROR_PATTERNS:
        if cat == category:
            return hint
    return None


@dataclass(frozen=True)
class RecoveryDecision:
    fingerprint: str
    repeat_count: int
    consecutive_errors: int
    action: Literal["none", "pattern_hint", "loop_break", "circuit_break"]
    guidance: str
    augmented_output: str
    should_abort: bool = False


class ErrorRecoveryGuard:
    """
    有状态的单会话错误恢复守卫（在 Lab 05 中将作为标准 on_tool_error 插件挂载）。
    """

    def __init__(
        self,
        repeat_break_threshold: int = 2,
        max_consecutive_errors: int = 5,
    ) -> None:
        self.repeat_break_threshold = repeat_break_threshold
        self.max_consecutive_errors = max_consecutive_errors
        self._last_fingerprint: str | None = None
        self._same_fingerprint_streak: int = 0
        self._consecutive_errors: int = 0

    def observe_success(self) -> None:
        """只要有一次成功工具执行，重置连续错误计数。"""
        self._last_fingerprint = None
        self._same_fingerprint_streak = 0
        self._consecutive_errors = 0

    def observe_error(self, tool_name: str, raw_output: str) -> RecoveryDecision:
        fp = classify_error_fingerprint(tool_name, raw_output)
        self._consecutive_errors += 1

        if fp == self._last_fingerprint:
            self._same_fingerprint_streak += 1
        else:
            self._last_fingerprint = fp
            self._same_fingerprint_streak = 1

        hint = lookup_pattern_hint(fp)

        # 级别 3：连续错误总数撞熔断阈值 -> 强制止损
        if self._consecutive_errors >= self.max_consecutive_errors:
            guidance = (
                f"Circuit breaker tripped after {self._consecutive_errors} consecutive tool errors "
                f"(last fingerprint={fp}). Aborting session to prevent runaway token burn."
            )
            return RecoveryDecision(
                fingerprint=fp,
                repeat_count=self._same_fingerprint_streak,
                consecutive_errors=self._consecutive_errors,
                action="circuit_break",
                guidance=guidance,
                augmented_output=f"{raw_output}\n\n[HARNESS CIRCUIT BREAK] {guidance}",
                should_abort=True,
            )

        # 级别 2：同一错误指纹连续重复 >= 2 次 -> 强制打断死循环
        if self._same_fingerprint_streak >= self.repeat_break_threshold:
            extra = f" Specific hint: {hint}" if hint else ""
            guidance = (
                f"LOOP BREAKER: Fingerprint '{fp}' repeated {self._same_fingerprint_streak} times in a row. "
                "STOP repeating the same hypothesis! First re-read the exact source & test files "
                f"to verify your assumptions before making another edit.{extra}"
            )
            return RecoveryDecision(
                fingerprint=fp,
                repeat_count=self._same_fingerprint_streak,
                consecutive_errors=self._consecutive_errors,
                action="loop_break",
                guidance=guidance,
                augmented_output=f"{raw_output}\n\n[HARNESS RECOVERY INTERVENTION]\n{guidance}",
                should_abort=False,
            )

        # 级别 1：首次遇到已知高频错因 -> 附加轻量精准指引
        if hint:
            return RecoveryDecision(
                fingerprint=fp,
                repeat_count=self._same_fingerprint_streak,
                consecutive_errors=self._consecutive_errors,
                action="pattern_hint",
                guidance=hint,
                augmented_output=f"{raw_output}\n\n[RECOVERY HINT] {hint}",
                should_abort=False,
            )

        return RecoveryDecision(
            fingerprint=fp,
            repeat_count=self._same_fingerprint_streak,
            consecutive_errors=self._consecutive_errors,
            action="none",
            guidance="",
            augmented_output=raw_output,
            should_abort=False,
        )
