"""
Lab 03 · Module 2: Deterministic Projections (含 ACI 信噪比与自修干预统计)

关键 KV Cache 不变量：
  RecoveryInterventionEvent 的引导指令已经直接拼在对应 ToolResultEvent 的 output 尾部
  （追加在消息尾端，绝不篡改 system prompt 前缀！），因此 project_to_messages() 跳过
  RecoveryInterventionEvent 仅作审计，不破坏 1:1 tool_call_id 配对也不击穿 KV Cache。
"""

from __future__ import annotations

from typing import Any, Sequence

from pydantic import BaseModel, ConfigDict

from labs.lab03_aci_recovery.events import (
    LlmResponseEvent,
    RecoveryInterventionEvent,
    SessionEndEvent,
    SessionEvent,
    SessionStartEvent,
    ToolResultEvent,
)


def project_to_messages(events: Sequence[SessionEvent]) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    for ev in events:
        if isinstance(ev, SessionStartEvent):
            messages.append({"role": "system", "content": ev.system_prompt})
            messages.append({"role": "user", "content": ev.user_goal})
        elif isinstance(ev, LlmResponseEvent):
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
        elif isinstance(ev, (RecoveryInterventionEvent, SessionEndEvent)):
            continue
    return messages


class SessionMetrics(BaseModel):
    model_config = ConfigDict(frozen=True)

    session_id: str = ""
    model: str = ""
    aci_profile: str = ""
    status: str = "in_progress"
    turns: int = 0
    tool_calls_total: int = 0
    tool_errors: int = 0
    recovery_interventions: int = 0
    loop_breaks: int = 0
    raw_tool_chars: int = 0
    delivered_tool_chars: int = 0
    noise_reduction_pct: float = 0.0
    prompt_tokens: int = 0
    cache_hit_tokens: int = 0
    cache_hit_rate: float = 0.0
    completion_tokens: int = 0
    total_tokens: int = 0
    llm_latency_ms: float = 0.0


def project_metrics(events: Sequence[SessionEvent]) -> SessionMetrics:
    session_id = ""
    model = ""
    aci_profile = ""
    status = "in_progress"
    turns = 0
    tool_calls_total = 0
    tool_errors = 0
    recovery_interventions = 0
    loop_breaks = 0
    raw_tool_chars = 0
    delivered_tool_chars = 0
    prompt_tokens = 0
    cache_hit = 0
    completion_tokens = 0
    total_tokens = 0
    llm_latency_ms = 0.0

    for ev in events:
        if isinstance(ev, SessionStartEvent):
            session_id = ev.session_id
            model = ev.model
            aci_profile = ev.aci_profile
        elif isinstance(ev, LlmResponseEvent):
            turns += 1
            prompt_tokens += ev.usage.prompt_tokens
            cache_hit += ev.usage.prompt_cache_hit_tokens
            completion_tokens += ev.usage.completion_tokens
            total_tokens += ev.usage.total_tokens
            llm_latency_ms += ev.latency_ms
        elif isinstance(ev, ToolResultEvent):
            tool_calls_total += 1
            if ev.is_error:
                tool_errors += 1
            raw_tool_chars += ev.raw_chars or len(ev.output)
            delivered_tool_chars += ev.delivered_chars or len(ev.output)
        elif isinstance(ev, RecoveryInterventionEvent):
            recovery_interventions += 1
            if ev.action in ("loop_break", "circuit_break"):
                loop_breaks += 1
        elif isinstance(ev, SessionEndEvent):
            status = ev.status

    hit_rate = round(cache_hit / prompt_tokens, 4) if prompt_tokens > 0 else 0.0
    noise_reduction = (
        round((1.0 - delivered_tool_chars / raw_tool_chars) * 100.0, 1)
        if raw_tool_chars > 0 and delivered_tool_chars <= raw_tool_chars
        else 0.0
    )

    return SessionMetrics(
        session_id=session_id,
        model=model,
        aci_profile=aci_profile,
        status=status,
        turns=turns,
        tool_calls_total=tool_calls_total,
        tool_errors=tool_errors,
        recovery_interventions=recovery_interventions,
        loop_breaks=loop_breaks,
        raw_tool_chars=raw_tool_chars,
        delivered_tool_chars=delivered_tool_chars,
        noise_reduction_pct=noise_reduction,
        prompt_tokens=prompt_tokens,
        cache_hit_tokens=cache_hit,
        cache_hit_rate=hit_rate,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
        llm_latency_ms=round(llm_latency_ms, 1),
    )


def _clip(text: str, limit: int = 1200) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... [clipped {len(text) - limit} chars]"


def render_trace_md(events: Sequence[SessionEvent]) -> str:
    m = project_metrics(events)
    lines = [
        f"# Lab 03 Trace `{m.session_id}` (`profile={m.aci_profile}`)",
        "",
        "| Profile | Status | Turns | Tools (Err) | Interventions | Noise Reduction | Tokens | KV Hit |",
        "| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: |",
        (
            f"| `{m.aci_profile}` | `{m.status}` | {m.turns} | "
            f"{m.tool_calls_total} ({m.tool_errors}) | {m.recovery_interventions} "
            f"(breaks={m.loop_breaks}) | {m.noise_reduction_pct:.1f}% | "
            f"{m.total_tokens} | {m.cache_hit_rate * 100:.1f}% |"
        ),
        "",
    ]

    for ev in events:
        if isinstance(ev, SessionStartEvent):
            lines.extend([f"## [seq={ev.seq}] Start (`{ev.aci_profile}`)", "", ev.user_goal, ""])
        elif isinstance(ev, LlmResponseEvent):
            lines.append(
                f"## [seq={ev.seq}] Turn {ev.turn:02d} (`finish={ev.finish_reason}`, "
                f"`prompt={ev.usage.prompt_tokens}`, `hit={ev.usage.prompt_cache_hit_tokens}`, "
                f"`out={ev.usage.completion_tokens}`)"
            )
            lines.append("")
            for tc in ev.tool_calls:
                lines.append(f"- `{tc.id}` → `{tc.name}({tc.arguments_raw})`")
            lines.append("")
        elif isinstance(ev, ToolResultEvent):
            tag = f"ERROR:{ev.error_fingerprint}" if ev.is_error else "OK"
            lines.extend(
                [
                    f"### [seq={ev.seq}] `{ev.tool_name}` · **{tag}** "
                    f"(raw={ev.raw_chars}c -> delivered={ev.delivered_chars}c)",
                    "",
                    "```text",
                    _clip(ev.output, 1400),
                    "```",
                    "",
                ]
            )
        elif isinstance(ev, RecoveryInterventionEvent):
            lines.extend(
                [
                    f"> **[HARNESS {ev.action.upper()}]** `seq={ev.seq}` "
                    f"fingerprint=`{ev.fingerprint}` repeat=`{ev.repeat_count}`  ",
                    f"> {ev.guidance}",
                    "",
                ]
            )
        elif isinstance(ev, SessionEndEvent):
            lines.extend([f"## [seq={ev.seq}] End (`{ev.status}`)", ""])
            if ev.error_message:
                lines.append(f"> Error: `{ev.error_message}`")
            if ev.final_answer:
                lines.extend(["", ev.final_answer])
            lines.append("")

    return "\n".join(lines)
