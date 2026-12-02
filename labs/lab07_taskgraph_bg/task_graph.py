"""
Lab 07 · Module 1: 持久化有向无环任务图（Persistent DAG TaskGraph）

C++ / UE 工程类比：
  相当于把 UE 的 FGraphEventRef 依赖图持久化到磁盘（task_graph.json）：
  - 每个任务节点声明 blocked_by 依赖边；
  - 写入前自动执行 DFS 环检测（防止 A -> B -> A 永久死锁）；
  - 严格前置校验：依赖未全部 completed 的任务禁止被 claim_task 认领；
  - complete_task() 自动计算并返回刚刚被解锁的下游 READY 任务清单；
  - 同时为 Lab 09 的异步多 Agent 团队（Agent Teams）提供并发安全认领地基。
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


TaskStatus = Literal["pending", "in_progress", "completed", "failed"]


class TaskNode(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    title: str
    description: str = ""
    status: TaskStatus = "pending"
    owner: str | None = None
    blocked_by: tuple[str, ...] = ()
    result_summary: str = ""


class TaskGraphSnapshot(BaseModel):
    tasks: dict[str, TaskNode] = Field(default_factory=dict)


class TaskGraphStore:
    def __init__(self, graph_path: Path) -> None:
        self.graph_path = graph_path.resolve()
        self.graph_path.parent.mkdir(parents=True, exist_ok=True)
        self._tasks: dict[str, TaskNode] = {}
        if self.graph_path.is_file():
            self._load()
        else:
            self._save()

    def _load(self) -> None:
        snap = TaskGraphSnapshot.model_validate_json(self.graph_path.read_text(encoding="utf-8"))
        self._tasks = dict(snap.tasks)

    def _save(self) -> None:
        snap = TaskGraphSnapshot(tasks=self._tasks)
        self.graph_path.write_text(snap.model_dump_json(indent=2), encoding="utf-8")

    @property
    def tasks(self) -> dict[str, TaskNode]:
        return dict(self._tasks)

    def _creates_cycle(self, new_id: str, blocked_by: tuple[str, ...]) -> bool:
        """DFS 检测在加入 new_id -> blocked_by 边后是否形成有向环。"""
        # 边方向：node 依赖 dep。若从任一 dep 出发顺着 blocked_by 能回到 new_id，即成环！
        visited: set[str] = set()
        stack = list(blocked_by)
        while stack:
            curr = stack.pop()
            if curr == new_id:
                return True
            if curr in visited:
                continue
            visited.add(curr)
            node = self._tasks.get(curr)
            if node is not None:
                stack.extend(node.blocked_by)
        return False

    def create_task(
        self,
        task_id: str,
        title: str,
        description: str = "",
        blocked_by: list[str] | None = None,
    ) -> TaskNode:
        tid = task_id.strip()
        if not tid:
            raise ValueError("task_id cannot be empty")
        if tid in self._tasks:
            raise ValueError(f"Task '{tid}' already exists")

        deps = tuple(dict.fromkeys(d.strip() for d in (blocked_by or []) if d.strip()))
        missing = [d for d in deps if d not in self._tasks]
        if missing:
            raise ValueError(f"Unknown blocked_by task id(s): {missing}")
        if self._creates_cycle(tid, deps):
            raise ValueError(f"CYCLE_DETECTED: adding blocked_by={list(deps)} for '{tid}' forms a cycle")

        node = TaskNode(id=tid, title=title.strip(), description=description.strip(), blocked_by=deps)
        self._tasks[tid] = node
        self._save()
        return node

    def add_dependency(self, task_id: str, depends_on: str) -> TaskNode:
        if task_id not in self._tasks or depends_on not in self._tasks:
            raise KeyError(f"Task not found: {task_id} or {depends_on}")
        node = self._tasks[task_id]
        new_deps = tuple(dict.fromkeys([*node.blocked_by, depends_on]))
        if self._creates_cycle(task_id, new_deps):
            raise ValueError(f"CYCLE_DETECTED: '{task_id}' cannot depend on '{depends_on}' (forms cycle)")
        updated = node.model_copy(update={"blocked_by": new_deps})
        self._tasks[task_id] = updated
        self._save()
        return updated

    def unmet_blockers(self, task_id: str) -> list[str]:
        node = self._tasks[task_id]
        return [
            dep for dep in node.blocked_by
            if dep in self._tasks and self._tasks[dep].status != "completed"
        ]

    def get_ready_tasks(self) -> list[TaskNode]:
        """返回所有 status=='pending' 且全部上游依赖均已 completed 的可认领任务。"""
        ready: list[TaskNode] = []
        for node in self._tasks.values():
            if node.status == "pending" and not self.unmet_blockers(node.id):
                ready.append(node)
        return ready

    def claim_task(self, task_id: str, owner: str = "main_agent") -> TaskNode:
        if task_id not in self._tasks:
            raise KeyError(f"Unknown task_id: '{task_id}'")
        node = self._tasks[task_id]
        if node.status == "completed":
            raise ValueError(f"Task '{task_id}' is already completed")
        if node.status == "in_progress" and node.owner != owner:
            raise ValueError(f"Task '{task_id}' is already claimed by '{node.owner}'")
        blockers = self.unmet_blockers(task_id)
        if blockers:
            raise ValueError(
                f"TASK_BLOCKED: cannot claim '{task_id}' until upstream task(s) complete: {blockers}"
            )
        updated = node.model_copy(update={"status": "in_progress", "owner": owner})
        self._tasks[task_id] = updated
        self._save()
        return updated

    def complete_task(self, task_id: str, result_summary: str = "") -> tuple[TaskNode, list[str]]:
        if task_id not in self._tasks:
            raise KeyError(f"Unknown task_id: '{task_id}'")
        before_ready = {t.id for t in self.get_ready_tasks()}
        updated = self._tasks[task_id].model_copy(
            update={"status": "completed", "result_summary": result_summary.strip()}
        )
        self._tasks[task_id] = updated
        self._save()
        after_ready = {t.id for t in self.get_ready_tasks()}
        newly_unlocked = sorted(after_ready - before_ready)
        return updated, newly_unlocked

    def fail_task(self, task_id: str, reason: str) -> TaskNode:
        if task_id not in self._tasks:
            raise KeyError(f"Unknown task_id: '{task_id}'")
        updated = self._tasks[task_id].model_copy(
            update={"status": "failed", "result_summary": f"FAILED: {reason}"}
        )
        self._tasks[task_id] = updated
        self._save()
        return updated

    def render_board(self) -> str:
        if not self._tasks:
            return "(TaskGraph is empty)"
        lines = ["# DAG Task Board"]
        for node in self._tasks.values():
            blockers = self.unmet_blockers(node.id)
            if node.status == "completed":
                tag = "[DONE]"
            elif node.status == "in_progress":
                tag = f"[RUNNING:{node.owner}]"
            elif node.status == "failed":
                tag = "[FAILED]"
            elif blockers:
                tag = f"[BLOCKED by {','.join(blockers)}]"
            else:
                tag = "[READY]"
            summary = f" — {node.result_summary}" if node.result_summary else ""
            lines.append(f"- {tag:<24} {node.id}: {node.title}{summary}")
        return "\n".join(lines)
