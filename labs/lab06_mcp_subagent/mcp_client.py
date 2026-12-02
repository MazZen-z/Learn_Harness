"""
Lab 06 · Module 2: 原生 JSON-RPC 2.0 stdio MCP Client

演示 Host/Client 如何通过标准输入/输出管道与外部 MCP Server 交互：
  1. 启动子进程并完成 `initialize` -> `notifications/initialized` 握手；
  2. 统一封装 `list_tools` / `call_tool` / `list_resources` / `read_resource` / `list_prompts` / `get_prompt`；
  3. 记录完整 JSON-RPC 协议帧（wire_frames）方便学习与排障；
  4. 提供幂等 `close()`，配合 Lab 05 的 PluginScope.effect() 确保子进程零泄漏！
"""

from __future__ import annotations

import json
import subprocess
from typing import Any


class StdioMcpClient:
    def __init__(self, command: list[str], cwd: str | None = None) -> None:
        self.command = command
        self.cwd = cwd
        self._proc: subprocess.Popen[str] | None = None
        self._next_id = 1
        self.server_info: dict[str, Any] = {}
        self.wire_frames: list[dict[str, Any]] = []

    @property
    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def start(self) -> dict[str, Any]:
        if self._proc is not None:
            return self.server_info
        self._proc = subprocess.Popen(
            self.command,
            cwd=self.cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        init_res = self._rpc(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "clientInfo": {"name": "learn-harness-mcp-client", "version": "0.1.0"},
                "capabilities": {},
            },
        )
        self.server_info = init_res.get("serverInfo", {})
        self._notify("notifications/initialized", {})
        return init_res

    def _notify(self, method: str, params: dict[str, Any]) -> None:
        assert self._proc is not None and self._proc.stdin is not None
        frame = {"jsonrpc": "2.0", "method": method, "params": params}
        self.wire_frames.append({"dir": "client->server", "frame": frame})
        self._proc.stdin.write(json.dumps(frame, ensure_ascii=False) + "\n")
        self._proc.stdin.flush()

    def _rpc(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
        req_id = self._next_id
        self._next_id += 1
        frame = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}
        self.wire_frames.append({"dir": "client->server", "frame": frame})
        self._proc.stdin.write(json.dumps(frame, ensure_ascii=False) + "\n")
        self._proc.stdin.flush()

        raw_resp = self._proc.stdout.readline()
        if not raw_resp:
            stderr_tail = self._proc.stderr.read() if self._proc.stderr else ""
            raise RuntimeError(f"MCP server closed stdout unexpectedly on '{method}': {stderr_tail}")
        resp = json.loads(raw_resp)
        self.wire_frames.append({"dir": "server->client", "frame": resp})
        if "error" in resp:
            raise RuntimeError(f"MCP RPC error on '{method}': {resp['error']}")
        return resp["result"]

    def list_tools(self) -> list[dict[str, Any]]:
        return self._rpc("tools/list").get("tools", [])

    def call_tool(self, name: str, arguments: dict[str, Any]) -> tuple[str, bool]:
        res = self._rpc("tools/call", {"name": name, "arguments": arguments})
        chunks = [c.get("text", "") for c in res.get("content", []) if c.get("type") == "text"]
        return "\n".join(chunks), bool(res.get("isError", False))

    def list_resources(self) -> list[dict[str, Any]]:
        return self._rpc("resources/list").get("resources", [])

    def read_resource(self, uri: str) -> str:
        res = self._rpc("resources/read", {"uri": uri})
        return "\n".join(c.get("text", "") for c in res.get("contents", []))

    def list_prompts(self) -> list[dict[str, Any]]:
        return self._rpc("prompts/list").get("prompts", [])

    def get_prompt(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._rpc("prompts/get", {"name": name, "arguments": arguments or {}})

    def close(self) -> None:
        if self._proc is None:
            return
        try:
            if self._proc.stdin:
                self._proc.stdin.close()
            self._proc.wait(timeout=2.0)
        except Exception:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=2.0)
            except Exception:
                self._proc.kill()
        finally:
            if self._proc.stdout:
                self._proc.stdout.close()
            if self._proc.stderr:
                self._proc.stderr.close()
            self._proc = None
