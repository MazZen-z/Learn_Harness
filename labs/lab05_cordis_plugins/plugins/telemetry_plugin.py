"""
Plugin 6: telemetry_plugin (Seam 5: on_event_committed + Reversible Effect)

直接对应 UE_DSH_RSI_Engineering_Spec.md 中锁死在 dsh-kernel/ 里的
`dsh-plugin-ue-trace-exporter`：
  - 通过订阅 on_event_committed 接缝实时累加指标（内核主循环完全不关心遥测与 Markdown 导出！）；
  - 收到 SessionEndEvent 时将人类可读 trace_readable.md 刷到磁盘；
  - 卸载时自动通过 scope.effect() 注销订阅并标记已安全收尾。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from labs.lab05_cordis_plugins.kernel.events import (
    LlmResponseEvent,
    SessionEndEvent,
    SessionEvent,
    SessionStartEvent,
    ToolResultEvent,
)
from labs.lab05_cordis_plugins.kernel.runtime import PluginFactory, PluginScope


@dataclass
class LiveTelemetryProjection:
    session_id: str = ""
    turns: int = 0
    tool_calls: int = 0
    tool_errors: int = 0
    blocked_calls: int = 0
    total_tokens: int = 0
    status: str = "in_progress"
    committed_types: list[str] = field(default_factory=list)


def create_telemetry_plugin(
    projection: LiveTelemetryProjection,
    trace_md_path: Path | None = None,
    verbose: bool = False,
) -> PluginFactory:
    def setup(scope: PluginScope) -> None:
        md_lines: list[str] = []

        def on_event(ev: SessionEvent) -> None:
            projection.committed_types.append(ev.type)
            if isinstance(ev, SessionStartEvent):
                projection.session_id = ev.session_id
                md_lines.append(f"# Lab 05 Plugin Kernel Trace `{ev.session_id}`\n")
                md_lines.append(f"- Active Plugins: `{', '.join(ev.active_plugins)}`")
                md_lines.append(f"- Goal: {ev.user_goal}\n")
            elif isinstance(ev, LlmResponseEvent):
                projection.turns += 1
                projection.total_tokens += ev.usage.total_tokens
                md_lines.append(
                    f"## [seq={ev.seq}] Turn {ev.turn:02d} "
                    f"(finish=`{ev.finish_reason}`, tokens=`{ev.usage.total_tokens}`)"
                )
                if verbose:
                    print(
                        f"[Telemetry] Turn {ev.turn:02d} finish={ev.finish_reason} "
                        f"prompt={ev.usage.prompt_tokens} hit={ev.usage.prompt_cache_hit_tokens}"
                    )
            elif isinstance(ev, ToolResultEvent):
                projection.tool_calls += 1
                if ev.is_error:
                    projection.tool_errors += 1
                if ev.blocked_by_guardrail:
                    projection.blocked_calls += 1
                tag = "BLOCKED" if ev.blocked_by_guardrail else ("ERROR" if ev.is_error else "OK")
                md_lines.append(f"- `[seq={ev.seq}]` `{ev.tool_name}` -> **{tag}** ({ev.duration_ms:.0f}ms)")
            elif isinstance(ev, SessionEndEvent):
                projection.status = ev.status
                md_lines.append(f"\n## [seq={ev.seq}] Session End (`{ev.status}`)\n")
                if ev.final_answer:
                    md_lines.append(ev.final_answer)
                if trace_md_path is not None:
                    trace_md_path.parent.mkdir(parents=True, exist_ok=True)
                    trace_md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

        scope.on("on_event_committed", on_event, priority=100)
        scope.effect("flush_telemetry_marker", lambda: None)

    return setup
