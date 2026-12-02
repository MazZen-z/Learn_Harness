"""
Plugin 2: guardrails_hitl_plugin (Seam 2: before_tool_call + Service Consumer)

落地 OpenAI 落地手册的分层工具风险护栏与 HITL（Human-in-the-Loop）机制：
  - 通过 scope.inject("workspace_service") 声明对沙箱服务的空间依赖；
    若上游 fs_sandbox_plugin 卸载，本护栏插件将自动级联卸载，绝不留悬垂引用！
  - read_only 工具自动放行；
  - write / high_risk 工具触发审批回调（approver）；未获批准则置 ctx.blocked = True，
    在工具真正执行前完成拦截并把清晰拒绝原因作为观测返给模型。
"""

from __future__ import annotations

from typing import Callable

from labs.lab05_cordis_plugins.kernel.runtime import (
    PluginFactory,
    PluginScope,
    ToolCallContext,
)

ApprovalCallback = Callable[[str, str, str], bool]


def default_strict_headless_approver(tool_name: str, arguments_raw: str, risk_level: str) -> bool:
    """无头评测/严格模式默认策略：允许常规写，拒绝一切 high_risk（如 delete_file）。"""
    return risk_level != "high_risk"


def interactive_cli_approver(tool_name: str, arguments_raw: str, risk_level: str) -> bool:
    """交互式终端人工审批回调。"""
    print(f"\n[HITL APPROVAL REQUIRED] risk={risk_level} | tool={tool_name}({arguments_raw[:120]})")
    answer = input("Approve execution? [y/N]: ").strip().lower()
    return answer in ("y", "yes")


def create_guardrails_hitl_plugin(
    approver: ApprovalCallback = default_strict_headless_approver,
    guarded_risks: tuple[str, ...] = ("write", "high_risk"),
    audit_log: list[str] | None = None,
) -> PluginFactory:
    def setup(scope: PluginScope) -> None:
        # 空间可组合演示：消费 workspace_service，自动绑定上游卸载级联边
        ws = scope.inject("workspace_service")

        def on_before_tool(ctx: ToolCallContext) -> None:
            spec = scope.kernel.get_tool(ctx.tool_name)
            risk = spec.risk_level if spec is not None else "high_risk"
            if risk not in guarded_risks:
                if audit_log is not None:
                    audit_log.append(f"ALLOW:{ctx.tool_name}:{risk}@{ws.root.name}")
                return

            approved = approver(ctx.tool_name, ctx.arguments_raw, risk)
            if not approved:
                ctx.blocked = True
                ctx.block_reason = (
                    f"Action '{ctx.tool_name}' (risk={risk}) was rejected by HITL guardrail policy."
                )
                if audit_log is not None:
                    audit_log.append(f"BLOCK:{ctx.tool_name}:{risk}")
            else:
                if audit_log is not None:
                    audit_log.append(f"APPROVED:{ctx.tool_name}:{risk}")

        scope.on("before_tool_call", on_before_tool, priority=10)

    return setup
