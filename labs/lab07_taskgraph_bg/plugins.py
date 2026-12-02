"""
Lab 07 · Module 3: 挂载到 Lab 05 AgentKernel 的两大可逆插件

展示我们自研微内核的真正威力：
  不需要修改 Lab 05 `kernel/loop.py` 的一行代码！
  仅通过 mount() 挂载下面两个插件，Harness 立刻获得：
    1. create_task_graph_plugin: DAG 依赖任务图（防成环、自动解锁、共享 Service 供 Lab 09 复用）；
    2. create_background_tasks_plugin: 非阻塞后台子进程 + 双保险通知回流（after_tool_call 持久化写入
       EventStore 保 KV Cache + before_model_call 兜底回流）+ RAII 卸载自动清理残留进程！
"""

from __future__ import annotations

import json
import sys
from typing import Any

from labs.lab05_cordis_plugins.kernel.runtime import (
    ModelCallContext,
    PluginFactory,
    PluginScope,
    ToolResultContext,
    ToolSpec,
)
from labs.lab07_taskgraph_bg.bg_runner import BackgroundTaskManager
from labs.lab07_taskgraph_bg.task_graph import TaskGraphStore


def create_task_graph_plugin(store: TaskGraphStore) -> PluginFactory:
    def setup(scope: PluginScope) -> None:
        # 暴露服务，供 Lab 09 的 Agent Teams 多个 Teammate 共享消费
        scope.provide("task_graph_store", store)

        def task_create(args: dict[str, Any]) -> tuple[str, bool]:
            try:
                node = store.create_task(
                    task_id=str(args["task_id"]),
                    title=str(args["title"]),
                    description=str(args.get("description", "")),
                    blocked_by=list(args.get("blocked_by") or []),
                )
                return f"OK: Created task '{node.id}' (blocked_by={list(node.blocked_by)}).", False
            except Exception as e:
                return f"ERROR: {e}", True

        def task_list(args: dict[str, Any]) -> tuple[str, bool]:
            return store.render_board(), False

        def task_claim(args: dict[str, Any]) -> tuple[str, bool]:
            try:
                node = store.claim_task(
                    task_id=str(args["task_id"]),
                    owner=str(args.get("owner", "main_agent")),
                )
                return f"OK: Claimed '{node.id}' ({node.title}) for owner='{node.owner}'.", False
            except Exception as e:
                return f"ERROR: {e}", True

        def task_complete(args: dict[str, Any]) -> tuple[str, bool]:
            try:
                node, unlocked = store.complete_task(
                    task_id=str(args["task_id"]),
                    result_summary=str(args.get("result_summary", "")),
                )
                note = f" Newly unlocked READY tasks: {unlocked}" if unlocked else " No new tasks unlocked."
                return f"OK: Completed '{node.id}'.{note}", False
            except Exception as e:
                return f"ERROR: {e}", True

        scope.register_tool(
            ToolSpec(
                name="task_create",
                description="Create a DAG task node with optional blocked_by dependencies (cycle-checked).",
                parameters={
                    "type": "object",
                    "properties": {
                        "task_id": {"type": "string"},
                        "title": {"type": "string"},
                        "description": {"type": "string"},
                        "blocked_by": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["task_id", "title"],
                },
                handler=task_create,
                risk_level="write",
            )
        )
        scope.register_tool(
            ToolSpec(
                name="task_list",
                description="Show the DAG Task Board with DONE/RUNNING/READY/BLOCKED status.",
                parameters={"type": "object", "properties": {}, "required": []},
                handler=task_list,
                risk_level="read_only",
            )
        )
        scope.register_tool(
            ToolSpec(
                name="task_claim",
                description="Claim a READY task (rejects tasks whose blocked_by dependencies are unfinished).",
                parameters={
                    "type": "object",
                    "properties": {
                        "task_id": {"type": "string"},
                        "owner": {"type": "string"},
                    },
                    "required": ["task_id"],
                },
                handler=task_claim,
                risk_level="write",
            )
        )
        scope.register_tool(
            ToolSpec(
                name="task_complete",
                description="Mark a task completed and report any newly unlocked downstream READY tasks.",
                parameters={
                    "type": "object",
                    "properties": {
                        "task_id": {"type": "string"},
                        "result_summary": {"type": "string"},
                    },
                    "required": ["task_id"],
                },
                handler=task_complete,
                risk_level="write",
            )
        )

    return setup


def create_background_tasks_plugin(
    manager: BackgroundTaskManager,
    delivered_log: list[str] | None = None,
) -> PluginFactory:
    """
    非阻塞后台任务插件：
      - 提供 bg_run_python / bg_status / bg_wait 三个原子工具；
      - Seam 3 (after_tool_call): 若有已完成的后台任务，顺手把通知追加在当前 tool 结果尾部
        （永久记入 EventStore，且绝不改 system 前缀，KV Cache 100% 稳定！）；
      - Seam 1 (before_model_call): 兜底检查在工具返回之后才刚刚结束的后台任务，注入尾端消息；
      - RAII effect: 插件卸载时自动 shutdown_all() 清理所有尚未退出的后台子进程！
    """

    def setup(scope: PluginScope) -> None:
        scope.provide("bg_task_manager", manager)
        scope.effect("shutdown_bg_subprocesses", lambda: manager.shutdown_all())

        def bg_run_python(args: dict[str, Any]) -> tuple[str, bool]:
            code = str(args["python_code"])
            label = str(args.get("label", "python_job"))
            timeout_sec = min(float(args.get("timeout_sec", 30.0)), 120.0)
            job = manager.start_job([sys.executable, "-c", code], label=label, timeout_sec=timeout_sec)
            return (
                json.dumps(
                    {"job_id": job.job_id, "label": job.label, "status": "running", "note": "Non-blocking; you may continue other work."},
                    ensure_ascii=False,
                ),
                False,
            )

        def bg_status(args: dict[str, Any]) -> tuple[str, bool]:
            jobs = manager.list_jobs()
            if not jobs:
                return "(No background jobs started)", False
            rows = [
                {
                    "job_id": j.job_id,
                    "label": j.label,
                    "status": j.status,
                    "exit_code": j.exit_code,
                    "duration_sec": j.duration_sec,
                }
                for j in jobs
            ]
            return json.dumps(rows, indent=2, ensure_ascii=False), False

        def bg_wait(args: dict[str, Any]) -> tuple[str, bool]:
            job_id = str(args["job_id"])
            timeout_sec = min(float(args.get("timeout_sec", 15.0)), 60.0)
            try:
                job = manager.wait_for_job(job_id, wait_timeout=timeout_sec)
                return (
                    f"job={job.job_id} status={job.status} exit={job.exit_code} "
                    f"time={job.duration_sec:.2f}s\n{job.output_tail}",
                    (job.status != "completed"),
                )
            except Exception as e:
                return f"ERROR: {e}", True

        def drain_into_tool_result(ctx: ToolResultContext) -> None:
            notes = manager.drain_notifications()
            if not notes:
                return
            block = "\n".join(n.format_compact() for n in notes)
            ctx.output = f"{ctx.output}\n\n[BACKGROUND NOTIFICATIONS]\n{block}"
            if delivered_log is not None:
                delivered_log.extend(n.job_id for n in notes)

        def drain_before_model(ctx: ModelCallContext) -> None:
            if ctx.turn == 0:
                return
            notes = manager.drain_notifications()
            if not notes:
                return
            block = "\n".join(n.format_compact() for n in notes)
            ctx.messages.append(
                {
                    "role": "user",
                    "content": f"[BACKGROUND TASK COMPLETED NOTIFICATION]\n{block}",
                }
            )
            if delivered_log is not None:
                delivered_log.extend(n.job_id for n in notes)

        scope.register_tool(
            ToolSpec(
                name="bg_run_python",
                description="Start a non-blocking background Python snippet (returns job_id immediately).",
                parameters={
                    "type": "object",
                    "properties": {
                        "python_code": {"type": "string", "description": "Python code executed in background subprocess."},
                        "label": {"type": "string", "description": "Short job label (e.g. 'unit_tests' or 'ubt_build')."},
                        "timeout_sec": {"type": "number", "description": "Timeout in seconds (default 30)."},
                    },
                    "required": ["python_code"],
                },
                handler=bg_run_python,
                risk_level="write",
            )
        )
        scope.register_tool(
            ToolSpec(
                name="bg_status",
                description="List all background jobs and their current status without blocking.",
                parameters={"type": "object", "properties": {}, "required": []},
                handler=bg_status,
                risk_level="read_only",
            )
        )
        scope.register_tool(
            ToolSpec(
                name="bg_wait",
                description="Explicitly wait for a background job_id to finish and inspect its output.",
                parameters={
                    "type": "object",
                    "properties": {
                        "job_id": {"type": "string"},
                        "timeout_sec": {"type": "number"},
                    },
                    "required": ["job_id"],
                },
                handler=bg_wait,
                risk_level="read_only",
            )
        )
        scope.on("after_tool_call", drain_into_tool_result, priority=80)
        scope.on("before_model_call", drain_before_model, priority=80)

    return setup
