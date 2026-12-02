"""
Lab 04 · Module 3: 非破坏性上下文压缩引擎（Compactor + 安全 Turn 边界对齐）

最容易踩的协议深坑（很多开源实现直接写 messages[-4:] 导致线上偶发 HTTP 400）：
  如果切分点恰好落在某条 LlmResponseEvent(tool_calls) 与其 ToolResultEvent 之间，
  压缩后窗口里会出现一条“没有前驱 assistant.tool_calls 的孤儿 role='tool' 消息”，
  DeepSeek / OpenAI API 会立刻拒收报 HTTP 400！

本模块通过 find_safe_compaction_cut_seq() 强制把压缩锚点对齐到**已完成 Turn 的完整边界**，
保证任何压缩结果 100% 满足协议配对不变量。
"""

from __future__ import annotations

from typing import Callable, Sequence

from labs.lab04_context_skills.events import (
    CompactionEvent,
    EventStore,
    LlmResponseEvent,
    SessionEvent,
    ToolResultEvent,
)
from labs.lab04_context_skills.projections import (
    estimate_messages_tokens,
    find_latest_compaction,
    project_to_messages,
)


def find_completed_turn_boundaries(events: Sequence[SessionEvent]) -> list[int]:
    """
    扫描事件流，返回每一个“已完成 Turn”的最后一个事件 seq（安全切分候选点）：
      - 若某 Turn 的 LlmResponseEvent 无 tool_calls，则其自身 seq 即安全边界；
      - 若带有 tool_calls，则只有当所有 tool_call_id 都已落盘对应的 ToolResultEvent 后，
        该批次最后一条 ToolResultEvent.seq 才是安全边界。
    """
    boundaries: list[int] = []
    n = len(events)
    i = 0
    while i < n:
        ev = events[i]
        if isinstance(ev, LlmResponseEvent):
            if not ev.tool_calls:
                boundaries.append(ev.seq)
                i += 1
                continue
            needed = {tc.id for tc in ev.tool_calls}
            seen: set[str] = set()
            last_tool_seq = ev.seq
            j = i + 1
            while j < n and len(seen) < len(needed):
                nxt = events[j]
                if isinstance(nxt, LlmResponseEvent):
                    break
                if isinstance(nxt, ToolResultEvent) and nxt.tool_call_id in needed:
                    seen.add(nxt.tool_call_id)
                    last_tool_seq = nxt.seq
                j += 1
            if seen == needed:
                boundaries.append(last_tool_seq)
            i = j
        else:
            i += 1
    return boundaries


def select_safe_compaction_cut_seq(
    events: Sequence[SessionEvent],
    preserve_recent_turns: int = 1,
) -> int | None:
    """
    选择一个严格对齐安全 Turn 边界的 covers_through_seq，保留最近 preserve_recent_turns 个完整轮次。
    若可压缩的新轮次不足，返回 None。
    """
    latest_comp = find_latest_compaction(events)
    prev_cut = latest_comp.covers_through_seq if latest_comp is not None else 0

    all_boundaries = [b for b in find_completed_turn_boundaries(events) if b > prev_cut]
    if len(all_boundaries) <= preserve_recent_turns:
        return None
    if preserve_recent_turns <= 0:
        return all_boundaries[-1]
    return all_boundaries[-(preserve_recent_turns + 1)]


def build_deterministic_digest(
    events: Sequence[SessionEvent],
    prev_summary: str | None,
    cut_seq: int,
    prev_cut_seq: int,
) -> str:
    """
    零额外 API 成本的确定性结构化摘要生成器（保留关键事实、工具轨迹、报错与文件改动，
    丢弃动辄数千字的原始工具大段正文）。
    """
    lines: list[str] = []
    if prev_summary:
        lines.append("### Previous Snapshot")
        lines.append(prev_summary.strip())
        lines.append("")

    lines.append(f"### Compacted History (seq {prev_cut_seq + 1}..{cut_seq})")
    for ev in events:
        if not (prev_cut_seq < ev.seq <= cut_seq):
            continue
        if isinstance(ev, LlmResponseEvent):
            calls = ", ".join(f"{tc.name}({tc.arguments_raw[:60]})" for tc in ev.tool_calls)
            if calls:
                lines.append(f"- Turn {ev.turn:02d} called: {calls}")
            elif ev.content:
                lines.append(f"- Turn {ev.turn:02d} noted: {ev.content[:140]}")
        elif isinstance(ev, ToolResultEvent):
            first_line = (ev.output.splitlines()[0] if ev.output else "")[:140]
            tag = "ERROR" if ev.is_error else "OK"
            lines.append(f"  - [{tag}] {ev.tool_name}: {first_line}")
    return "\n".join(lines)


class ContextCompactor:
    """
    当活跃工作集估算 Token 超过 budget_tokens * trigger_ratio 时，
    在安全 Turn 边界追加 CompactionEvent，压平长程任务上下文增长曲线。
    """

    def __init__(
        self,
        budget_tokens: int = 6000,
        trigger_ratio: float = 0.75,
        preserve_recent_turns: int = 1,
        llm_summarizer: Callable[[str], str] | None = None,
    ) -> None:
        self.budget_tokens = budget_tokens
        self.trigger_ratio = trigger_ratio
        self.preserve_recent_turns = preserve_recent_turns
        self.llm_summarizer = llm_summarizer

    def usage_ratio(self, events: Sequence[SessionEvent]) -> tuple[int, float]:
        est = estimate_messages_tokens(project_to_messages(events))
        return est, (est / self.budget_tokens if self.budget_tokens > 0 else 0.0)

    def maybe_compact(
        self,
        store: EventStore,
        force: bool = False,
        preserve_recent_override: int | None = None,
    ) -> CompactionEvent | None:
        before_est, ratio = self.usage_ratio(store.events)
        if not force and ratio < self.trigger_ratio:
            return None

        keep = self.preserve_recent_turns if preserve_recent_override is None else preserve_recent_override
        cut_seq = select_safe_compaction_cut_seq(store.events, preserve_recent_turns=keep)
        if cut_seq is None:
            return None

        latest = find_latest_compaction(store.events)
        prev_cut = latest.covers_through_seq if latest is not None else 0
        prev_summary = latest.summary if latest is not None else None

        digest = build_deterministic_digest(store.events, prev_summary, cut_seq, prev_cut)
        strategy = "deterministic_digest"
        summary = digest
        if self.llm_summarizer is not None:
            try:
                summary = self.llm_summarizer(digest)
                strategy = "llm_summary"
            except Exception:
                # 摘要调用失败时平滑降级为确定性摘要，绝不阻断主循环
                strategy = "deterministic_digest"

        compacted_count = sum(1 for e in store.events if prev_cut < e.seq <= cut_seq)

        # 预演追加 CompactionEvent 后的活跃 Token 数
        provisional = CompactionEvent(
            seq=store.next_seq,
            covers_through_seq=cut_seq,
            compacted_events_count=compacted_count,
            before_est_tokens=before_est,
            after_est_tokens=0,
            summary=summary,
            strategy=strategy,
        )
        after_est = estimate_messages_tokens(
            project_to_messages([*store.events, provisional])
        )
        final_ev = provisional.model_copy(update={"after_est_tokens": after_est})
        store.append(final_ev)
        return final_ev
