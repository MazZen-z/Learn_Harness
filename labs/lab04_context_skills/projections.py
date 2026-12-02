"""
Lab 04 · Module 2: Compaction-Aware Deterministic Projections

最关键的架构进化：
  project_to_messages(events) 如何实现“非破坏性压缩”？
    1. 永远从 seq=0 的 SessionStartEvent 投影 system + user（保持静态前缀稳定）；
    2. 寻找事件流中**最新一条** CompactionEvent：
       - 若存在：跳过所有 0 < seq <= compaction.covers_through_seq 的历史事件，
         在 user 之后插入一条紧凑的 [COMPACTED CONTEXT SNAPSHOT] 摘要消息；
       - 随后仅折叠 seq > compaction.covers_through_seq 的近期新事件！
    3. 副产品：对压缩发生前的任意切片 events[:k] 调用同一函数，依然能 100% 无损回放压缩前的原始上下文！
"""

from __future__ import annotations

from typing import Any, Sequence

from pydantic import BaseModel, ConfigDict

from labs.lab04_context_skills.events import (
    CompactionEvent,
    LlmResponseEvent,
    NoteUpdatedEvent,
    SessionEndEvent,
    SessionEvent,
    SessionStartEvent,
    SkillLoadedEvent,
    ToolResultEvent,
)


def estimate_text_tokens(text: str) -> int:
    """轻量确定性 Token 估算器（英文约 4 chars/tok，中文约 1.5 chars/tok，工程预算足够准确）。"""
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other = len(text) - cjk
    return max(1, int(cjk / 1.5 + other / 3.8))


def estimate_messages_tokens(messages: Sequence[dict[str, Any]]) -> int:
    total = 0
    for m in messages:
        total += 6  # role / framing overhead
        total += estimate_text_tokens(str(m.get("content") or ""))
        if m.get("reasoning_content"):
            total += estimate_text_tokens(str(m["reasoning_content"]))
        for tc in m.get("tool_calls") or []:
            fn = tc.get("function", {})
            total += estimate_text_tokens(str(fn.get("name", "")))
            total += estimate_text_tokens(str(fn.get("arguments", "")))
    return total


def find_latest_compaction(events: Sequence[SessionEvent]) -> CompactionEvent | None:
    for ev in reversed(events):
        if isinstance(ev, CompactionEvent):
            return ev
    return None


def project_to_messages(
    events: Sequence[SessionEvent],
    ignore_compaction: bool = False,
) -> list[dict[str, Any]]:
    """
    纯函数投影：
      - ignore_compaction=False（默认运行时）：按最新 CompactionEvent 折叠工作集，击破 Context Rot；
      - ignore_compaction=True（审计/对照模式）：忽略压缩锚点，还原全量未压缩原始消息列表。
    """
    messages: list[dict[str, Any]] = []
    start_ev = next((e for e in events if isinstance(e, SessionStartEvent)), None)
    if start_ev is None:
        return messages

    messages.append({"role": "system", "content": start_ev.system_prompt})
    messages.append({"role": "user", "content": start_ev.user_goal})

    latest_comp = None if ignore_compaction else find_latest_compaction(events)
    cutoff_seq = latest_comp.covers_through_seq if latest_comp is not None else 0

    if latest_comp is not None:
        messages.append(
            {
                "role": "user",
                "content": (
                    f"[COMPACTED SESSION SNAPSHOT — covers events seq 1..{latest_comp.covers_through_seq}, "
                    f"strategy={latest_comp.strategy}]\n"
                    f"{latest_comp.summary}\n\n"
                    "Continue from this verified state. If needed, call read_work_notes() "
                    "to check persisted external notes."
                ),
            }
        )

    for ev in events:
        if ev.seq <= cutoff_seq:
            continue
        if isinstance(ev, LlmResponseEvent):
            msg: dict[str, Any] = {"role": "assistant", "content": ev.content}
            if ev.reasoning_content is not None:
                msg["reasoning_content"] = ev.reasoning_content
            if ev.tool_calls:
                msg["tool_calls"] = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {"name": tc.name, "arguments": tc.arguments_raw},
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
        elif isinstance(ev, (SessionStartEvent, CompactionEvent, SkillLoadedEvent, NoteUpdatedEvent, SessionEndEvent)):
            continue

    return messages


class ContextMetrics(BaseModel):
    model_config = ConfigDict(frozen=True)

    session_id: str = ""
    model: str = ""
    status: str = "in_progress"
    total_events: int = 0
    turns: int = 0
    tool_calls_total: int = 0
    compactions_count: int = 0
    skills_level2_loads: int = 0
    skills_level3_scripts: int = 0
    note_updates: int = 0
    active_est_tokens: int = 0
    uncompacted_est_tokens: int = 0
    context_savings_pct: float = 0.0
    total_api_tokens: int = 0
    cache_hit_rate: float = 0.0


def project_metrics(events: Sequence[SessionEvent]) -> ContextMetrics:
    session_id = ""
    model = ""
    status = "in_progress"
    turns = 0
    tool_calls = 0
    compactions = 0
    l2_loads = 0
    l3_scripts = 0
    note_updates = 0
    prompt_tokens = 0
    cache_hit = 0
    total_api_tokens = 0

    for ev in events:
        if isinstance(ev, SessionStartEvent):
            session_id = ev.session_id
            model = ev.model
        elif isinstance(ev, LlmResponseEvent):
            turns += 1
            prompt_tokens += ev.usage.prompt_tokens
            cache_hit += ev.usage.prompt_cache_hit_tokens
            total_api_tokens += ev.usage.total_tokens
        elif isinstance(ev, ToolResultEvent):
            tool_calls += 1
        elif isinstance(ev, CompactionEvent):
            compactions += 1
        elif isinstance(ev, SkillLoadedEvent):
            if ev.tier == "level2_instructions":
                l2_loads += 1
            else:
                l3_scripts += 1
        elif isinstance(ev, NoteUpdatedEvent):
            note_updates += 1
        elif isinstance(ev, SessionEndEvent):
            status = ev.status

    active_tok = estimate_messages_tokens(project_to_messages(events, ignore_compaction=False))
    raw_tok = estimate_messages_tokens(project_to_messages(events, ignore_compaction=True))
    savings = (
        round((1.0 - active_tok / raw_tok) * 100.0, 1)
        if raw_tok > 0 and active_tok < raw_tok
        else 0.0
    )
    hit_rate = round(cache_hit / prompt_tokens, 4) if prompt_tokens > 0 else 0.0

    return ContextMetrics(
        session_id=session_id,
        model=model,
        status=status,
        total_events=len(events),
        turns=turns,
        tool_calls_total=tool_calls,
        compactions_count=compactions,
        skills_level2_loads=l2_loads,
        skills_level3_scripts=l3_scripts,
        note_updates=note_updates,
        active_est_tokens=active_tok,
        uncompacted_est_tokens=raw_tok,
        context_savings_pct=savings,
        total_api_tokens=total_api_tokens,
        cache_hit_rate=hit_rate,
    )


def render_trace_md(events: Sequence[SessionEvent]) -> str:
    m = project_metrics(events)
    lines = [
        f"# Lab 04 Context Engineering Trace `{m.session_id}`",
        "",
        "| Status | Turns | Compactions | Skills (L2/L3) | Notes | Active vs Raw Est Tokens | Savings |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: |",
        (
            f"| `{m.status}` | {m.turns} | {m.compactions_count} | "
            f"{m.skills_level2_loads}/{m.skills_level3_scripts} | {m.note_updates} | "
            f"{m.active_est_tokens} / {m.uncompacted_est_tokens} | **{m.context_savings_pct:.1f}%** |"
        ),
        "",
    ]
    for ev in events:
        if isinstance(ev, SessionStartEvent):
            lines.extend([f"## [seq={ev.seq}] Session Start (Level-1 Skills={ev.skills_index_count})", "", ev.user_goal, ""])
        elif isinstance(ev, LlmResponseEvent):
            lines.append(
                f"## [seq={ev.seq}] Turn {ev.turn:02d} (`finish={ev.finish_reason}`, `prompt={ev.usage.prompt_tokens}`, `hit={ev.usage.prompt_cache_hit_tokens}`)"
            )
            for tc in ev.tool_calls:
                lines.append(f"- `{tc.id}` → `{tc.name}({tc.arguments_raw[:120]})`")
            lines.append("")
        elif isinstance(ev, ToolResultEvent):
            lines.extend(
                [
                    f"### [seq={ev.seq}] Tool `{ev.tool_name}` ({'ERROR' if ev.is_error else 'OK'})",
                    "```text",
                    ev.output[:900] + ("..." if len(ev.output) > 900 else ""),
                    "```",
                    "",
                ]
            )
        elif isinstance(ev, CompactionEvent):
            lines.extend(
                [
                    f"> **[NON-DESTRUCTIVE COMPACTION]** `seq={ev.seq}` covers `seq 1..{ev.covers_through_seq}` "
                    f"({ev.before_est_tokens} -> {ev.after_est_tokens} est tok, strategy=`{ev.strategy}`)",
                    "```text",
                    ev.summary,
                    "```",
                    "",
                ]
            )
        elif isinstance(ev, SkillLoadedEvent):
            lines.append(f"- *[SKILL {ev.tier}]* `seq={ev.seq}` `{ev.skill_name}` {ev.detail}")
        elif isinstance(ev, NoteUpdatedEvent):
            lines.append(f"- *[EXTERNAL NOTES]* `seq={ev.seq}` completed={ev.completed_count}, next=`{ev.next_step}`")
        elif isinstance(ev, SessionEndEvent):
            lines.extend(["", f"## [seq={ev.seq}] End (`{ev.status}`)", "", ev.final_answer, ""])
    return "\n".join(lines)
