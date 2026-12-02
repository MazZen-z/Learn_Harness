"""
Lab 06 · Module 3: 挂载到 Lab 05 AgentKernel 的可逆 MCP 桥接插件

把 Lab 05 的 Cordis RAII 微内核与开放协议 MCP 无缝结合：
  - 挂载时：启动 StdioMcpClient -> 握手 -> 动态发现远端 tools/list -> 映射为内核 ToolSpec；
  - 卸载时（scope.dispose()）：
      1. LIFO 自动撤销所有动态发现的 `mcp__<server>__*` 工具；
      2. 自动触发 scope.effect("close_mcp_subprocess", client.close) 优雅关闭 MCP 子进程，
         彻底杜绝孤儿进程与工具泄漏！
"""

from __future__ import annotations

from typing import Any

from labs.lab05_cordis_plugins.kernel.runtime import PluginFactory, PluginScope, ToolSpec
from labs.lab06_mcp_subagent.mcp_client import StdioMcpClient


def create_mcp_bridge_plugin(
    server_alias: str,
    command: list[str],
    cwd: str | None = None,
) -> PluginFactory:
    def setup(scope: PluginScope) -> None:
        client = StdioMcpClient(command=command, cwd=cwd)
        client.start()

        # 关键 RAII 副作用登记：无论正常退出还是中途异常，scope.dispose() 必干净关闭子进程！
        scope.effect(f"close_mcp_subprocess:{server_alias}", client.close)
        scope.provide(f"mcp_client:{server_alias}", client)

        # 动态发现远端 Tools 并按命名空间注册到内核（防跨 Server 工具重名冲突）
        for remote_tool in client.list_tools():
            remote_name = remote_tool["name"]
            namespaced = f"mcp__{server_alias}__{remote_name}"

            def _make_handler(r_name: str):
                def _handler(args: dict[str, Any]) -> tuple[str, bool]:
                    return client.call_tool(r_name, args)

                return _handler

            scope.register_tool(
                ToolSpec(
                    name=namespaced,
                    description=f"[MCP:{server_alias}] {remote_tool.get('description', '')}",
                    parameters=remote_tool.get("inputSchema", {"type": "object", "properties": {}}),
                    handler=_make_handler(remote_name),
                    risk_level="read_only",
                )
            )

        # 同时暴露 MCP Resources 只读读取工具
        resources = client.list_resources()
        if resources:
            uri_list = ", ".join(r["uri"] for r in resources[:8])

            def _read_res(args: dict[str, Any]) -> tuple[str, bool]:
                try:
                    return client.read_resource(str(args["uri"])), False
                except Exception as e:
                    return f"ERROR: {e}", True

            scope.register_tool(
                ToolSpec(
                    name=f"mcp__{server_alias}__read_resource",
                    description=f"[MCP:{server_alias}] Read a read-only MCP resource URI. Known URIs: {uri_list}",
                    parameters={
                        "type": "object",
                        "properties": {"uri": {"type": "string"}},
                        "required": ["uri"],
                    },
                    handler=_read_res,
                    risk_level="read_only",
                )
            )

    return setup
