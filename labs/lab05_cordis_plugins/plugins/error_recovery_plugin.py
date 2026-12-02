"""
Plugin 4: error_recovery_plugin (Seam 3 & Seam 4: after_tool_call + on_tool_error)

把 Lab 03 硬编码在主循环里的死循环打断与熔断机制，彻底抽成零耦合可逆插件！
  - 卸载本插件后，内核主循环完全不知道曾有过任何错误恢复逻辑；
  - 挂载本插件后，自动追踪同指纹连击并在第 2 次注入 LOOP BREAKER、第 N 次触发熔断。
"""

from __future__ import annotations

import re

from labs.lab05_cordis_plugins.kernel.runtime import (
    PluginFactory,
    PluginScope,
    ToolErrorContext,
    ToolResultContext,
)


def _fingerprint(tool_name: str, output: str) -> str:
    first = (output.splitlines()[0] if output else "UNKNOWN")[:72]
    return f"{tool_name}:{re.sub(r'\d+', '<N>', first)}"


def create_error_recovery_plugin(
    repeat_break_threshold: int = 2,
    max_consecutive_errors: int = 4,
    interventions_log: list[str] | None = None,
) -> PluginFactory:
    def setup(scope: PluginScope) -> None:
        state = {"last_fp": None, "repeat": 0, "consecutive": 0}

        def on_after_tool(ctx: ToolResultContext) -> None:
            if not ctx.is_error:
                state["last_fp"] = None
                state["repeat"] = 0
                state["consecutive"] = 0

        def on_error(ctx: ToolErrorContext) -> None:
            fp = _fingerprint(ctx.tool_name, ctx.output)
            state["consecutive"] += 1
            if fp == state["last_fp"]:
                state["repeat"] += 1
            else:
                state["last_fp"] = fp
                state["repeat"] = 1

            if state["consecutive"] >= max_consecutive_errors:
                reason = f"Circuit breaker tripped after {state['consecutive']} consecutive errors (last={fp})."
                ctx.output += f"\n\n[PLUGIN:CIRCUIT_BREAK] {reason}"
                ctx.should_abort = True
                ctx.abort_reason = reason
                if interventions_log is not None:
                    interventions_log.append(f"CIRCUIT_BREAK:{fp}")
            elif state["repeat"] >= repeat_break_threshold:
                guidance = (
                    f"LOOP BREAKER: '{fp}' repeated {state['repeat']}x. "
                    "Stop retrying blindly and inspect workspace state first."
                )
                ctx.output += f"\n\n[PLUGIN:LOOP_BREAK] {guidance}"
                if interventions_log is not None:
                    interventions_log.append(f"LOOP_BREAK:{fp}")

        scope.on("after_tool_call", on_after_tool, priority=90)
        scope.on("on_tool_error", on_error, priority=20)

    return setup
