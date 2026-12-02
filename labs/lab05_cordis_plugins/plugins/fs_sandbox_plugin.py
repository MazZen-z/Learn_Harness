"""
Plugin 1: fs_sandbox_plugin (Service Provider + Risk-Tagged Tools)

展示 Cordis 三角色接缝：
  - Provide: 通过 scope.provide("workspace_service", ...) 暴露路径校验服务；
  - Tools: 注册按风险分级标注（read_only / write / high_risk）的文件工具；
  - Revertible: 卸载时按 LIFO 自动撤销所有工具与服务，并级联清理依赖它的下游插件！
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from labs.lab05_cordis_plugins.kernel.runtime import PluginFactory, PluginScope, ToolSpec


@dataclass(frozen=True)
class WorkspaceService:
    root: Path

    def resolve_safe(self, rel_path: str) -> Path:
        target = (self.root / rel_path.replace("\\", "/").lstrip("./")).resolve()
        if not target.is_relative_to(self.root):
            raise PermissionError(f"Path escapes sandbox root: {rel_path}")
        return target


def create_fs_sandbox_plugin(workspace_root: Path) -> PluginFactory:
    root = workspace_root.resolve()

    def setup(scope: PluginScope) -> None:
        ws = WorkspaceService(root=root)
        # 1. 提供命名服务（供下游护栏/其他插件 inject）
        scope.provide("workspace_service", ws)

        def list_files(args: dict[str, Any]) -> tuple[str, bool]:
            files = [
                p.relative_to(root).as_posix()
                for p in sorted(root.rglob("*"))
                if p.is_file() and "__pycache__" not in p.parts
            ]
            return ("\n".join(files) if files else "(empty workspace)"), False

        def read_file(args: dict[str, Any]) -> tuple[str, bool]:
            target = ws.resolve_safe(args["path"])
            if not target.is_file():
                return f"ERROR: File not found: '{args['path']}'.", True
            return target.read_text(encoding="utf-8", errors="replace"), False

        def write_file(args: dict[str, Any]) -> tuple[str, bool]:
            target = ws.resolve_safe(args["path"])
            target.parent.mkdir(parents=True, exist_ok=True)
            content = str(args["content"])
            target.write_text(content, encoding="utf-8")
            return f"OK: Wrote {len(content)} chars to '{target.relative_to(root).as_posix()}'.", False

        def delete_file(args: dict[str, Any]) -> tuple[str, bool]:
            target = ws.resolve_safe(args["path"])
            if not target.is_file():
                return f"ERROR: File not found: '{args['path']}'.", True
            target.unlink()
            return f"OK: Deleted '{target.relative_to(root).as_posix()}'.", False

        scope.register_tool(
            ToolSpec(
                name="list_files",
                description="List all files inside the workspace sandbox.",
                parameters={"type": "object", "properties": {}, "required": []},
                handler=list_files,
                risk_level="read_only",
            )
        )
        scope.register_tool(
            ToolSpec(
                name="read_file",
                description="Read a UTF-8 file inside the workspace sandbox.",
                parameters={
                    "type": "object",
                    "properties": {"path": {"type": "string"}},
                    "required": ["path"],
                },
                handler=read_file,
                risk_level="read_only",
            )
        )
        scope.register_tool(
            ToolSpec(
                name="write_file",
                description="Create or overwrite a file in the workspace sandbox.",
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "content": {"type": "string"},
                    },
                    "required": ["path", "content"],
                },
                handler=write_file,
                risk_level="write",
            )
        )
        scope.register_tool(
            ToolSpec(
                name="delete_file",
                description="Permanently delete a file in the workspace sandbox (HIGH RISK).",
                parameters={
                    "type": "object",
                    "properties": {"path": {"type": "string"}},
                    "required": ["path"],
                },
                handler=delete_file,
                risk_level="high_risk",
            )
        )

    return setup
