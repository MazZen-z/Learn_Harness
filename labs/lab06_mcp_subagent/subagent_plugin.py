"""
Lab 06 · Module 4: Sub-agent 上下文隔离插件（挂载到 Lab 05 AgentKernel）

现代 Agent 架构对多 Agent 的第一性原理认知：
  Sub-agent **不是**“让 CEO/PM/QA 角色扮演闲聊”，而是 **“上下文隔离 + 最小权限的函数调用”**：
    1. 隔离噪音：子 Agent 运行在全新的独立 AgentKernel + 独立 EventStore 中，
       吞下 15,000 字符的日志翻查噪音，跑完只向主 Agent 返回 <= 1,000 字符的提炼结论；
    2. 最小权限（Principle of Least Privilege）：子 Agent 只挂载只读检索工具（无法修改或删除主工作区文件）；
    3. 零递归失控：子 Agent 内核不挂载 spawn_subagent 自身，防止无限套娃；
    4. RAII 零泄漏：子任务结束在 finally 中强制 child_kernel.dispose_all()。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from labs.lab05_cordis_plugins.kernel.events import (
    LlmResponseEvent,
    SessionEndEvent,
    ToolResultEvent,
)
from labs.lab05_cordis_plugins.kernel.loop import KernelAgentLoop, LLMTransport
from labs.lab05_cordis_plugins.kernel.runtime import (
    AgentKernel,
    PluginFactory,
    PluginScope,
    ToolSpec,
)


@dataclass(frozen=True)
class SubagentRunRecord:
    subagent_id: str
    objective: str
    child_turns: int
    child_tool_calls: int
    child_internal_chars: int
    returned_summary_chars: int
    noise_shielded_pct: float
    child_total_tokens: int
    child_status: str


@dataclass
class SubagentTracker:
    runs: list[SubagentRunRecord] = field(default_factory=list)


def create_subagent_isolation_plugin(
    child_transport_factory: Callable[[], LLMTransport],
    child_plugins_installer: Callable[[AgentKernel], None],
    tracker: SubagentTracker | None = None,
    trace_root: Path | None = None,
    summary_max_chars: int = 1200,
    default_child_max_turns: int = 6,
) -> PluginFactory:
    """
    参数说明：
      - child_transport_factory: 可为子 Agent 分配更便宜/更快的模型（模型异构降本！）
      - child_plugins_installer: 仅给子 Agent 挂载最小只读工具集（如只读 MCP 工具，不给写/删权限）
    """

    def setup(scope: PluginScope) -> None:
        counter = {"n": 0}

        def spawn_subagent(args: dict[str, Any]) -> tuple[str, bool]:
            objective = str(args["objective"]).strip()
            output_format = str(args.get("output_format", "Concise bullet summary with exact file/error citations.")).strip()
            max_turns = min(int(args.get("max_turns", default_child_max_turns)), 8)

            counter["n"] += 1
            sub_id = f"sub_{counter['n']:02d}"

            # 1. 创建完全隔离的子内核（零共享对话历史，且绝不挂载 spawn_subagent 防止递归套娃）
            child_kernel = AgentKernel()
            try:
                child_plugins_installer(child_kernel)
                child_transport = child_transport_factory()
                child_loop = KernelAgentLoop(kernel=child_kernel, transport=child_transport)

                child_events_path = (trace_root / f"{sub_id}_events.jsonl") if trace_root else None
                # 遵循 Anthropic Orchestrator-Worker 四要素：明确目标、输出格式、工具边界、职责切分
                child_system = (
                    "You are an isolated read-only research sub-agent. "
                    "Explore noisy logs/docs thoroughly using your read-only tools, then return ONLY "
                    f"a distilled conclusion under {summary_max_chars} characters.\n"
                    f"Required output format: {output_format}"
                )
                child_store = child_loop.run(
                    user_goal=objective,
                    base_system_prompt=child_system,
                    events_path=child_events_path,
                    max_turns=max_turns,
                    session_id=sub_id,
                )

                # 统计被隔离在子上下文内部的噪音总量 vs 返回给主上下文的精炼摘要长度
                child_internal_chars = sum(
                    len(e.output) for e in child_store.events if isinstance(e, ToolResultEvent)
                )
                child_turns = sum(1 for e in child_store.events if isinstance(e, LlmResponseEvent))
                child_tools = sum(1 for e in child_store.events if isinstance(e, ToolResultEvent))
                child_tokens = sum(
                    e.usage.total_tokens for e in child_store.events if isinstance(e, LlmResponseEvent)
                )
                end_ev = next((e for e in reversed(child_store.events) if isinstance(e, SessionEndEvent)), None)
                child_status = end_ev.status if end_ev else "unknown"
                raw_answer = (end_ev.final_answer if end_ev else "").strip() or "(sub-agent returned empty summary)"

                if len(raw_answer) > summary_max_chars:
                    distilled = raw_answer[:summary_max_chars] + "\n... [distilled summary capped]"
                else:
                    distilled = raw_answer

                shielded_pct = (
                    round((1.0 - len(distilled) / child_internal_chars) * 100.0, 1)
                    if child_internal_chars > 0 and len(distilled) < child_internal_chars
                    else 0.0
                )

                rec = SubagentRunRecord(
                    subagent_id=sub_id,
                    objective=objective,
                    child_turns=child_turns,
                    child_tool_calls=child_tools,
                    child_internal_chars=child_internal_chars,
                    returned_summary_chars=len(distilled),
                    noise_shielded_pct=shielded_pct,
                    child_total_tokens=child_tokens,
                    child_status=child_status,
                )
                if tracker is not None:
                    tracker.runs.append(rec)

                wrapped = (
                    f"[SUBAGENT {sub_id} SUMMARY | status={child_status} | "
                    f"isolated_noise={child_internal_chars}c -> summary={len(distilled)}c "
                    f"({shielded_pct:.1f}% shielded from parent)]\n{distilled}"
                )
                return wrapped, (child_status not in ("completed",))
            finally:
                # 严格 RAII：子内核及其挂载的 MCP/只读工具在结束时彻底释放，零泄漏
                child_kernel.dispose_all()

        scope.register_tool(
            ToolSpec(
                name="spawn_subagent",
                description=(
                    "Delegate noisy read-only log/document exploration to an isolated child agent "
                    "with its own clean context window. Returns only a concise distilled summary "
                    "to protect the parent context from noise pollution."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "objective": {
                            "type": "string",
                            "description": "Concrete research goal and scope boundary for the sub-agent.",
                        },
                        "output_format": {
                            "type": "string",
                            "description": "Expected structured output format for the distilled summary.",
                        },
                        "max_turns": {
                            "type": "integer",
                            "description": "Max turns for child agent (default 6, capped at 8).",
                        },
                    },
                    "required": ["objective"],
                },
                handler=spawn_subagent,
                risk_level="read_only",
            )
        )

    return setup
