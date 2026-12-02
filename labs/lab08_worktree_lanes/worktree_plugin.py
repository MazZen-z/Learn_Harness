"""
Lab 08 · Module 2: 挂载到 Lab 05 AgentKernel 的可逆 Git Worktree 执行通道插件

架构亮点（零修改 Lab 05 `kernel/loop.py`）：
  1. 空间可组合（Cordis Service Injection）：
     - 若内核已挂载 Lab 07 的 `task_graph` 插件，自动通过 `scope.inject("task_graph_store")`
       建立“控制面（DAG 任务图）× 执行面（Worktree 通道）”的活绑定与级联依赖边；
     - 若单独使用，也能独立运行，零强制耦合！
  2. 工具级控制面联动：
     - `lane_create(name, task_id=...)` 若绑定了 `task_id`，先执行 `task_store.claim_task()`，
       自动继承 Lab 07 的 `TASK_BLOCKED` 前置依赖守卫（上游未完绝不开通道！）；
     - `lane_close(lane, action="keep"|"remove", complete_bound_task=True)` 原子完成绑定任务并报告新解锁的 READY 任务；
  3. 时间可组合（Cordis RAII Selective Teardown）：
     - 挂载时注册 `scope.effect("cleanup_active_worktrees", ...)`；
     - 卸载/异常退出时只销毁未保留的临时 `active` 通道，完整保留已晋级的 `kept` 成果通道！
"""

from __future__ import annotations

import json
import sys
from typing import Any

from labs.lab05_cordis_plugins.kernel.runtime import (
    PluginFactory,
    PluginScope,
    ToolSpec,
)
from labs.lab07_taskgraph_bg.task_graph import TaskGraphStore
from labs.lab08_worktree_lanes.worktree_manager import WorktreeLaneManager


def create_worktree_lanes_plugin(
    manager: WorktreeLaneManager,
    auto_cleanup_active: bool = True,
    raii_cleaned_log: list[str] | None = None,
) -> PluginFactory:
    def setup(scope: PluginScope) -> None:
        # 1. 暴露执行面服务（供 Lab 09 Agent Teams 复用）
        scope.provide("worktree_manager", manager)

        # 2. 空间可组合：自动发现并注入 Lab 07 控制面服务（建立级联卸载依赖边）
        task_store: TaskGraphStore | None = None
        if "task_graph_store" in scope.kernel.service_names:
            task_store = scope.inject("task_graph_store")

        # 3. RAII 选择性清理效应：卸载时自动清理遗弃的 active 通道，保留 kept 通道
        if auto_cleanup_active:
            def _raii_cleanup() -> None:
                cleaned = manager.cleanup_active_lanes()
                if raii_cleaned_log is not None:
                    raii_cleaned_log.extend(cleaned)

            scope.effect("cleanup_active_worktrees", _raii_cleanup)

        # -- 7 个防呆 ACI 工具 --
        def lane_create(args: dict[str, Any]) -> tuple[str, bool]:
            name = str(args["name"])
            task_id = args.get("task_id")
            base_ref = str(args.get("base_ref", "HEAD"))
            try:
                if task_id is not None and task_store is not None:
                    task_store.claim_task(str(task_id), owner=f"lane:{name}")
                lane = manager.create_lane(name=name, task_id=str(task_id) if task_id else None, base_ref=base_ref)
                return (
                    json.dumps(
                        {
                            "lane": lane.name,
                            "branch": lane.branch,
                            "path": lane.path,
                            "task_id": lane.task_id,
                            "status": lane.status,
                        },
                        ensure_ascii=False,
                    ),
                    False,
                )
            except Exception as e:
                return f"ERROR: {e}", True

        def lane_list(args: dict[str, Any]) -> tuple[str, bool]:
            return manager.render_table(), False

        def lane_write_file(args: dict[str, Any]) -> tuple[str, bool]:
            try:
                target = manager.write_file_in_lane(
                    name=str(args["lane"]),
                    rel_path=str(args["rel_path"]),
                    content=str(args["content"]),
                )
                return f"OK: Wrote {target.name} inside isolated lane '{args['lane']}'.", False
            except Exception as e:
                return f"ERROR: {e}", True

        def lane_read_file(args: dict[str, Any]) -> tuple[str, bool]:
            try:
                text = manager.read_file_in_lane(
                    name=str(args["lane"]),
                    rel_path=str(args["rel_path"]),
                )
                return text, False
            except Exception as e:
                return f"ERROR: {e}", True

        def lane_run_python(args: dict[str, Any]) -> tuple[str, bool]:
            lane = str(args["lane"])
            code = str(args["python_code"])
            timeout_sec = min(float(args.get("timeout_sec", 20.0)), 60.0)
            try:
                rc, out = manager.run_in_lane(lane, [sys.executable, "-c", code], timeout_sec=timeout_sec)
                return f"[lane={lane} rc={rc}]\n{out}", (rc != 0)
            except Exception as e:
                return f"ERROR: {e}", True

        def lane_diff(args: dict[str, Any]) -> tuple[str, bool]:
            try:
                diff = manager.extract_diff(str(args["lane"]))
                return json.dumps(diff, indent=2, ensure_ascii=False), False
            except Exception as e:
                return f"ERROR: {e}", True

        def lane_close(args: dict[str, Any]) -> tuple[str, bool]:
            lane_name = str(args["lane"])
            action = str(args.get("action", "remove")).lower()
            summary = str(args.get("summary", ""))
            commit_msg = args.get("commit_message")
            complete_task = bool(args.get("complete_bound_task", False))

            if action not in ("keep", "remove"):
                return f"ERROR: action must be 'keep' or 'remove', got '{action}'", True

            try:
                if action == "keep":
                    lane = manager.keep_lane(
                        lane_name,
                        summary=summary,
                        commit_message=str(commit_msg) if commit_msg else None,
                    )
                else:
                    lane = manager.remove_lane(
                        lane_name,
                        delete_branch=True,
                        force=True,
                        summary=summary,
                    )

                unlocked_note = ""
                if complete_task and lane.task_id and task_store is not None:
                    _, unlocked = task_store.complete_task(
                        lane.task_id,
                        result_summary=summary or f"lane '{lane.name}' {lane.status}",
                    )
                    unlocked_note = f" Bound task '{lane.task_id}' completed; newly unlocked READY: {unlocked}."

                return (
                    f"OK: Lane '{lane.name}' -> status={lane.status} (branch={lane.branch}, sha={lane.commit_sha}).{unlocked_note}",
                    False,
                )
            except Exception as e:
                return f"ERROR: {e}", True

        scope.register_tool(
            ToolSpec(
                name="lane_create",
                description="Create an isolated git worktree execution lane (optionally binding & claiming a DAG task_id).",
                parameters={
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "description": "Short safe lane name (e.g. 'fix-tax')."},
                        "task_id": {"type": "string", "description": "Optional Lab 07 DAG task_id to claim & bind."},
                        "base_ref": {"type": "string", "description": "Git ref to branch from (default 'HEAD')."},
                    },
                    "required": ["name"],
                },
                handler=lane_create,
                risk_level="write",
            )
        )
        scope.register_tool(
            ToolSpec(
                name="lane_list",
                description="List all registered git worktree execution lanes and their status (ACTIVE/KEPT/REMOVED).",
                parameters={"type": "object", "properties": {}, "required": []},
                handler=lane_list,
                risk_level="read_only",
            )
        )
        scope.register_tool(
            ToolSpec(
                name="lane_write_file",
                description="Write a file strictly inside an isolated worktree lane (main workspace untouched).",
                parameters={
                    "type": "object",
                    "properties": {
                        "lane": {"type": "string"},
                        "rel_path": {"type": "string"},
                        "content": {"type": "string"},
                    },
                    "required": ["lane", "rel_path", "content"],
                },
                handler=lane_write_file,
                risk_level="write",
            )
        )
        scope.register_tool(
            ToolSpec(
                name="lane_read_file",
                description="Read a file strictly inside an isolated worktree lane.",
                parameters={
                    "type": "object",
                    "properties": {
                        "lane": {"type": "string"},
                        "rel_path": {"type": "string"},
                    },
                    "required": ["lane", "rel_path"],
                },
                handler=lane_read_file,
                risk_level="read_only",
            )
        )
        scope.register_tool(
            ToolSpec(
                name="lane_run_python",
                description="Run a Python snippet/test inside the isolated worktree lane's directory.",
                parameters={
                    "type": "object",
                    "properties": {
                        "lane": {"type": "string"},
                        "python_code": {"type": "string"},
                        "timeout_sec": {"type": "number"},
                    },
                    "required": ["lane", "python_code"],
                },
                handler=lane_run_python,
                risk_level="write",
            )
        )
        scope.register_tool(
            ToolSpec(
                name="lane_diff",
                description="Extract isolated git status, diff stat, changed files and unified patch for a lane.",
                parameters={
                    "type": "object",
                    "properties": {"lane": {"type": "string"}},
                    "required": ["lane"],
                },
                handler=lane_diff,
                risk_level="read_only",
            )
        )
        scope.register_tool(
            ToolSpec(
                name="lane_close",
                description="Close a lane by either keeping it ('keep', optional git commit) or discarding it ('remove'), and optionally completing its bound DAG task.",
                parameters={
                    "type": "object",
                    "properties": {
                        "lane": {"type": "string"},
                        "action": {"type": "string", "enum": ["keep", "remove"]},
                        "summary": {"type": "string"},
                        "commit_message": {"type": "string"},
                        "complete_bound_task": {"type": "boolean"},
                    },
                    "required": ["lane", "action"],
                },
                handler=lane_close,
                risk_level="write",
            )
        )

    return setup
