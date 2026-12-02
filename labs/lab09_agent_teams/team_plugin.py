"""
Lab 09 · Module 3: 挂载到 Lab 05 AgentKernel 的可逆 Agent Team 插件

零修改 Lab 05 `kernel/loop.py`！
自动通过 Cordis `scope.inject()` 消费 Lab 07 `task_graph_store` 与 Lab 08 `worktree_manager`，
暴露 `team_runtime` 服务与 5 个团队指挥 ACI 工具，并注册 RAII `graceful_team_shutdown` 清理效应，
确保 `kernel.dispose_all()` 按 LIFO 逆序先优雅关停所有 Teammate 线程（零僵尸线程），
再由 Lab 08 清理遗弃 Worktree，最后卸载 Lab 07 TaskGraph！
"""

from __future__ import annotations

import json
from typing import Any

from labs.lab05_cordis_plugins.kernel.runtime import (
    PluginFactory,
    PluginScope,
    ToolSpec,
)
from labs.lab09_agent_teams.team_runtime import AgentTeamRuntime


def create_agent_team_plugin(
    runtime: AgentTeamRuntime,
    shutdown_ack_log: dict[str, bool] | None = None,
) -> PluginFactory:
    def setup(scope: PluginScope) -> None:
        # 空间依赖绑定：若 Lab 07 & Lab 08 已挂载，绑定级联依赖边（上游卸载必先停团队线程！）
        if "task_graph_store" in scope.kernel.service_names:
            scope.inject("task_graph_store")
        if "worktree_manager" in scope.kernel.service_names:
            scope.inject("worktree_manager")

        scope.provide("team_runtime", runtime)

        def _raii_shutdown() -> None:
            acks = runtime.graceful_shutdown(timeout_sec=5.0)
            if shutdown_ack_log is not None:
                shutdown_ack_log.update(acks)

        scope.effect("graceful_team_shutdown", _raii_shutdown)

        def team_status(args: dict[str, Any]) -> tuple[str, bool]:
            return (
                runtime.render_roster()
                + "\n\n"
                + runtime.coordinator.task_store.render_board()
                + "\n\n"
                + runtime.coordinator.worktree_mgr.render_table(),
                False,
            )

        def mailbox_send(args: dict[str, Any]) -> tuple[str, bool]:
            try:
                msg = runtime.mailbox.send(
                    sender=str(args.get("sender", runtime.lead_id)),
                    recipient=str(args["recipient"]),
                    msg_type=args.get("msg_type", "message"),
                    payload=dict(args.get("payload") or {}),
                )
                return (
                    json.dumps({"msg_id": msg.msg_id, "seq": msg.seq, "recipient": msg.recipient}, ensure_ascii=False),
                    False,
                )
            except Exception as e:
                return f"ERROR: {e}", True

        def mailbox_read(args: dict[str, Any]) -> tuple[str, bool]:
            agent_id = str(args.get("agent_id", runtime.lead_id))
            drain = bool(args.get("drain", True))
            msgs = runtime.mailbox.drain_unread(agent_id) if drain else runtime.mailbox.read_all(agent_id)
            return json.dumps([m.model_dump() for m in msgs], indent=2, ensure_ascii=False), False

        def team_wake_all(args: dict[str, Any]) -> tuple[str, bool]:
            runtime.mailbox.wake_all()
            return "OK: Broadcast wake-up signal sent to all IDLE teammates.", False

        def team_shutdown(args: dict[str, Any]) -> tuple[str, bool]:
            acks = runtime.graceful_shutdown(timeout_sec=5.0)
            return f"OK: Graceful shutdown completed. ACKs={json.dumps(acks)}", False

        scope.register_tool(
            ToolSpec(
                name="team_status",
                description="Inspect live team roster (IDLE/WORKING/SHUTDOWN), shared DAG board, and worktree lanes.",
                parameters={"type": "object", "properties": {}, "required": []},
                handler=team_status,
                risk_level="read_only",
            )
        )
        scope.register_tool(
            ToolSpec(
                name="mailbox_send",
                description="Send a persistent JSONL mailbox message to a teammate and wake it if IDLE.",
                parameters={
                    "type": "object",
                    "properties": {
                        "recipient": {"type": "string"},
                        "sender": {"type": "string"},
                        "msg_type": {"type": "string"},
                        "payload": {"type": "object"},
                    },
                    "required": ["recipient"],
                },
                handler=mailbox_send,
                risk_level="write",
            )
        )
        scope.register_tool(
            ToolSpec(
                name="mailbox_read",
                description="Read unread (or full audit) messages from an agent's JSONL mailbox.",
                parameters={
                    "type": "object",
                    "properties": {
                        "agent_id": {"type": "string"},
                        "drain": {"type": "boolean"},
                    },
                    "required": [],
                },
                handler=mailbox_read,
                risk_level="read_only",
            )
        )
        scope.register_tool(
            ToolSpec(
                name="team_wake_all",
                description="Broadcast a Condition wake-up signal to all sleeping IDLE teammates.",
                parameters={"type": "object", "properties": {}, "required": []},
                handler=team_wake_all,
                risk_level="write",
            )
        )
        scope.register_tool(
            ToolSpec(
                name="team_shutdown",
                description="Execute graceful shutdown_request/shutdown_response handshake across all teammates.",
                parameters={"type": "object", "properties": {}, "required": []},
                handler=team_shutdown,
                risk_level="write",
            )
        )

    return setup
