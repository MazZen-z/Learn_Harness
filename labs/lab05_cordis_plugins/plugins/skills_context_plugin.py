"""
Plugin 5: skills_context_plugin (Seam 1: before_model_call + On-Demand Tool)

演示如何把 Skills 渐进式披露做成可热插拔插件：
  - 仅在 turn == 0 启动期通过 before_model_call 往 extra_system_sections 注入 Level-1 元数据，
    后续每轮保持静态前缀不变，绝不击穿 DeepSeek Prefix KV Cache；
  - 同时挂载 load_skill 工具；插件卸载时 Hook 与工具自动全部撤销。
"""

from __future__ import annotations

from typing import Any

from labs.lab05_cordis_plugins.kernel.runtime import (
    ModelCallContext,
    PluginFactory,
    PluginScope,
    ToolSpec,
)


def create_skills_context_plugin(skills_catalog: dict[str, tuple[str, str]]) -> PluginFactory:
    """
    skills_catalog: {skill_name: (level1_one_line_desc, level2_full_sop_markdown)}
    """

    def setup(scope: PluginScope) -> None:
        def inject_level1_at_boot(ctx: ModelCallContext) -> None:
            # 严格仅在 turn == 0 装配静态前缀，保护后续所有轮次的 Prefix KV Cache
            if ctx.turn != 0 or not skills_catalog:
                return
            lines = ["Available Skills (Level-1 Index — call load_skill(name) when needed):"]
            for name, (desc, _) in sorted(skills_catalog.items()):
                lines.append(f"- {name}: {desc}")
            ctx.extra_system_sections.append("\n".join(lines))

        def load_skill(args: dict[str, Any]) -> tuple[str, bool]:
            name = str(args["name"]).strip()
            if name not in skills_catalog:
                return f"ERROR: Unknown skill '{name}'. Available: {sorted(skills_catalog.keys())}", True
            _, sop = skills_catalog[name]
            return f"# SKILL [{name}]\n\n{sop}", False

        scope.on("before_model_call", inject_level1_at_boot, priority=10)
        scope.register_tool(
            ToolSpec(
                name="load_skill",
                description="Load full Level-2 SOP instructions for a skill listed in the Level-1 index.",
                parameters={
                    "type": "object",
                    "properties": {"name": {"type": "string"}},
                    "required": ["name"],
                },
                handler=load_skill,
                risk_level="read_only",
            )
        )

    return setup
