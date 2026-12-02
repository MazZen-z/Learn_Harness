"""
Plugin 3: output_trimmer_plugin (Seam 3: after_tool_call)

零耦合工具输出裁剪中间件：
  任何工具返回的超大文本都会在送入 EventStore / 模型上下文前被头尾保留截断，
  彻底避免单个工具把上下文窗口撑爆；卸载插件即刻恢复原始全文输出。
"""

from __future__ import annotations

from labs.lab05_cordis_plugins.kernel.runtime import (
    PluginFactory,
    PluginScope,
    ToolResultContext,
)


def create_output_trimmer_plugin(max_chars: int = 2000) -> PluginFactory:
    def setup(scope: PluginScope) -> None:
        def trim_output(ctx: ToolResultContext) -> None:
            if len(ctx.output) <= max_chars:
                return
            head_len = int(max_chars * 0.65)
            tail_len = max_chars - head_len
            omitted = len(ctx.output) - max_chars
            ctx.output = (
                ctx.output[:head_len]
                + f"\n... [trimmed {omitted} chars by output_trimmer_plugin] ...\n"
                + ctx.output[-tail_len:]
            )

        scope.on("after_tool_call", trim_output, priority=50)

    return setup
