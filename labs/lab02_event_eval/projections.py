"""
Lab 02 · Module 2: Deterministic Projections (dsh-session-projection 思想)

核心思想：
所有面向不同消费者的状态视图，全部是对同一份不可变事件流 Sequence[SessionEvent]
执行的【纯函数确定性折叠（Pure Fold）】：
  1. project_to_messages(events) -> 给 DeepSeek API 的 Wire messages[]
  2. render_trace_md(events)     -> 给工程师与外层诊断 Agent 读的 trace_readable.md
  3. project_metrics(events)     -> 给评测与监控系统的结构化指标 SessionMetrics

副产品能力：
  - 时间旅行（Time-Travel）：对任意前缀 events[:k] 调用同一函数，
    100% 确定性重建历史第 k 步的模型精确输入与指标。
  - 崩溃恢复（Crash Recovery）：find_pending_tool_calls() 检测“已收到 tool_calls
    但进程崩溃导致工具尚未全部执行”的半提交状态，恢复时先补齐再调模型，杜绝 HTTP 400。
"""

from __future__ import annotations

from typing import Any, Sequence

from pydantic import BaseModel, ConfigDict

from labs.lab02_event_eval.events import (
    LlmResponseEvent,
    SessionEndEvent,
    SessionEvent,
    SessionStartEvent,
    ToolCallRecord,
    ToolResultEvent,
)


# =============================================================================
# Projection 1: Wire Protocol View -> 发给 DeepSeek API 的 messages[]
# =============================================================================
def project_to_messages(events: Sequence[SessionEvent]) -> list[dict[str, Any]]:
    """
    纯函数：将不可变事件流确定性投影为 DeepSeek Chat Completions 所需的 messages[]。
    严格保证：
      - Prefix 稳定（system / user 永远位于 0 / 1 且不可变，最大化 KV Cache 命中）
      - 忠实保留 reasoning_content 与 tool_calls（兼容 deepseek-reasoner）
      - 每个 ToolResultEvent 映射为标准 role='tool' + tool_call_id
    """
    messages: list[dict[str, Any]] = []

    for ev in events:
        if isinstance(ev, SessionStartEvent):
            messages.append({"role": "system", "content": ev.system_prompt})
            messages.append({"role": "user", "content": ev.user_goal})

        elif isinstance(ev, LlmResponseEvent):
            msg: dict[str, Any] = {
                "role": "assistant",
                "content": ev.content,
            }
            if ev.reasoning_content is not None:
                msg["reasoning_content"] = ev.reasoning_content
            if ev.tool_calls:
                msg["tool_calls"] = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.name,
                            "arguments": tc.arguments_raw,
                        },
                    }
                    for tc in ev.tool_calls
                ]
            messages.append(msg)

        elif isinstance(ev, ToolResultEvent):
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": ev.tool_call_id,
                    "content": ev.output,
                }
            )

        elif isinstance(ev, SessionEndEvent):
            # 终止标记属于生命周期元数据，不构成发往模型的协议消息
            continue

    return messages


# =============================================================================
# Crash Recovery Helpers: 基于事件流的状态推导（支持 --resume 断点续跑）
# =============================================================================
def find_pending_tool_calls(
    events: Sequence[SessionEvent],
) -> tuple[int, list[ToolCallRecord]]:
    """
    检查事件流尾部是否存在“模型已发起 tool_calls，但尚未落盘对应 ToolResultEvent”的
    未完成调用。若崩溃发生在一个批次的第 1 个与第 2 个工具之间，本函数可精确找出剩余未执行项。
    """
    last_llm_idx: int | None = None
    for idx in range(len(events) - 1, -1, -1):
        if isinstance(events[idx], LlmResponseEvent):
            last_llm_idx = idx
            break

    if last_llm_idx is None:
        return 0, []

    last_llm = events[last_llm_idx]
    assert isinstance(last_llm, LlmResponseEvent)
    if not last_llm.tool_calls:
        return last_llm.turn, []

    completed_ids = {
        ev.tool_call_id
        for ev in events[last_llm_idx + 1 :]
        if isinstance(ev, ToolResultEvent)
    }
    pending = [tc for tc in last_llm.tool_calls if tc.id not in completed_ids]
    return last_llm.turn, pending


def next_turn_number(events: Sequence[SessionEvent]) -> int:
    last_turn = 0
    for ev in events:
        if isinstance(ev, LlmResponseEvent) and ev.turn > last_turn:
            last_turn = ev.turn
    return last_turn + 1


def is_session_ended(events: Sequence[SessionEvent]) -> bool:
    return any(isinstance(ev, SessionEndEvent) for ev in events)


# =============================================================================
# Projection 2: Telemetry / Metrics View -> 结构化指标折叠
# =============================================================================
class SessionMetrics(BaseModel):
    model_config = ConfigDict(frozen=True)

    session_id: str = ""
    model: str = ""
    status: str = "in_progress"
    events_count: int = 0
    turns: int = 0
    tool_calls_total: int = 0
    tool_errors: int = 0
    prompt_tokens: int = 0
    cache_hit_tokens: int = 0
    cache_miss_tokens: int = 0
    cache_hit_rate: float = 0.0
    completion_tokens: int = 0
    total_tokens: int = 0
    llm_latency_ms: float = 0.0
    tool_latency_ms: float = 0.0


def project_metrics(events: Sequence[SessionEvent]) -> SessionMetrics:
    session_id = ""
    model = ""
    status = "in_progress"
    turns = 0
    tool_calls_total = 0
    tool_errors = 0
    prompt_tokens = 0
    cache_hit = 0
    cache_miss = 0
    completion_tokens = 0
    total_tokens = 0
    llm_latency_ms = 0.0
    tool_latency_ms = 0.0

    for ev in events:
        if isinstance(ev, SessionStartEvent):
            session_id = ev.session_id
            model = ev.model
        elif isinstance(ev, LlmResponseEvent):
            turns += 1
            prompt_tokens += ev.usage.prompt_tokens
            cache_hit += ev.usage.prompt_cache_hit_tokens
            cache_miss += ev.usage.prompt_cache_miss_tokens
            completion_tokens += ev.usage.completion_tokens
            total_tokens += ev.usage.total_tokens
            llm_latency_ms += ev.latency_ms
        elif isinstance(ev, ToolResultEvent):
            tool_calls_total += 1
            if ev.is_error:
                tool_errors += 1
            tool_latency_ms += ev.duration_ms
        elif isinstance(ev, SessionEndEvent):
            status = ev.status

    hit_rate = round(cache_hit / prompt_tokens, 4) if prompt_tokens > 0 else 0.0
    return SessionMetrics(
        session_id=session_id,
        model=model,
        status=status,
        events_count=len(events),
        turns=turns,
        tool_calls_total=tool_calls_total,
        tool_errors=tool_errors,
        prompt_tokens=prompt_tokens,
        cache_hit_tokens=cache_hit,
        cache_miss_tokens=cache_miss,
        cache_hit_rate=hit_rate,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
        llm_latency_ms=round(llm_latency_ms, 1),
        tool_latency_ms=round(tool_latency_ms, 1),
    )


# =============================================================================
# Projection 3: Human / Proposer Readable View -> trace_readable.md
# =============================================================================
def _clip(text: str, limit: int = 1200) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... [clipped {len(text) - limit} chars in markdown view; full payload in events.jsonl]"


def render_trace_md(events: Sequence[SessionEvent]) -> str:
    """
    将不可变事件流投影为便于人类工程师和外层排障 Agent 用 grep/read 浏览的 Markdown 轨迹。
    """
    metrics = project_metrics(events)
    lines: list[str] = [
        f"# Session Trace `{metrics.session_id or 'unknown'}`",
        "",
        "| Model | Status | Turns | Tool Calls (Errors) | Total Tokens | Cache Hit Rate | LLM Time |",
        "| :--- | :--- | :---: | :---: | :---: | :---: | :---: |",
        (
            f"| `{metrics.model}` | `{metrics.status}` | {metrics.turns} | "
            f"{metrics.tool_calls_total} ({metrics.tool_errors}) | "
            f"{metrics.total_tokens} | {metrics.cache_hit_rate * 100:.1f}% | "
            f"{metrics.llm_latency_ms:.0f}ms |"
        ),
        "",
    ]

    for ev in events:
        if isinstance(ev, SessionStartEvent):
            lines.extend(
                [
                    f"## [seq={ev.seq}] Session Start (`{ev.ts_utc}`)",
                    "",
                    "**User Goal:**",
                    "```text",
                    ev.user_goal,
                    "```",
                    "",
                ]
            )
        elif isinstance(ev, LlmResponseEvent):
            u = ev.usage
            lines.append(
                f"## [seq={ev.seq}] Turn {ev.turn:02d} · LLM Response "
                f"(`finish={ev.finish_reason}`, `prompt={u.prompt_tokens}` "
                f"[`hit={u.prompt_cache_hit_tokens}`, `miss={u.prompt_cache_miss_tokens}`], "
                f"`out={u.completion_tokens}`, `{ev.latency_ms:.0f}ms`)"
            )
            lines.append("")
            if ev.reasoning_content:
                lines.extend(
                    [
                        "<details><summary>Reasoning Content (Thinking)</summary>",
                        "",
                        "```text",
                        _clip(ev.reasoning_content, 1500),
                        "```",
                        "</details>",
                        "",
                    ]
                )
            if ev.content:
                lines.extend(["**Assistant Text:**", "", ev.content, ""])
            if ev.tool_calls:
                lines.append("**Requested Tool Calls:**")
                for tc in ev.tool_calls:
                    lines.append(f"- `{tc.id}` → `{tc.name}({tc.arguments_raw})`")
                lines.append("")

        elif isinstance(ev, ToolResultEvent):
            tag = "ERROR" if ev.is_error else "OK"
            lines.extend(
                [
                    f"### [seq={ev.seq}] Tool `{ev.tool_name}` (`{ev.tool_call_id}`) · **{tag}** ({ev.duration_ms:.0f}ms)",
                    "",
                    "```text",
                    _clip(ev.output, 1200),
                    "```",
                    "",
                ]
            )

        elif isinstance(ev, SessionEndEvent):
            lines.extend(
                [
                    f"## [seq={ev.seq}] Session End (`status={ev.status}`)",
                    "",
                ]
            )
            if ev.error_message:
                lines.extend([f"> **Error:** `{ev.error_message}`", ""])
            if ev.final_answer:
                lines.extend(["**Final Answer:**", "", ev.final_answer, ""])

    return "\n".join(lines)
