"""
Lab 09 · Module 2: 异步多 Agent 团队运行时（Shared TaskBoard + Idle/Wake FSM + 独立 Verifier）

将 Phase 1 & 2A 全部组件真正组装为工业级多 Agent Harness：
  1. TeamBoardCoordinator（线程安全控制面 × 执行面协调器）：
     - 粗粒度锁保护 CAS 原子抢单 `claim_next_ready(worker_id)`（杜绝多线程重复认领同一任务）；
     - 锁保护 `.git` 元数据变更（`worktree add/remove/keep`），同时释放锁让各通道文件读写与测试真正多核并发！
  2. AutonomousTeammate（自主抢单 + Idle/Wake 休眠唤醒 + 优雅停机握手 FSM）：
     - 状态机：WORKING ↔ IDLE → SHUTDOWN；
     - 收到 `review_verdict(REJECTED)` 自动留在同一 Worktree 通道按诊断反馈修复重提；
     - 无 READY 任务且无未读邮件时进入 `IDLE`，挂起在 `Condition` 上（零空转、零 Token 浪费）；
     - 收到 `shutdown_request` 完成当前临界区后回复 `shutdown_response(approved=True)` 优雅退出。
  3. IndependentVerifier（反自我打分独立验收器）：
     - 独立监听 `inbox/verifier.jsonl` 里的 `review_request`；
     - 绝不轻信 Worker 自称“已修复”，亲自在 Worker 的隔离 Worktree 中执行独立测试校验函数；
     - 失败 → 发 `review_verdict(REJECTED)` 打回重做（DAG 任务绝不标记 completed！）；
     - 通过 → 隔离提交并晋级 `KEPT` + 原子完成 DAG 任务 + 广播 `task_ready` 唤醒空闲队友！
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Literal

from labs.lab07_taskgraph_bg.task_graph import TaskGraphStore, TaskNode
from labs.lab08_worktree_lanes.worktree_manager import WorktreeLane, WorktreeLaneManager
from labs.lab09_agent_teams.mailbox import JsonlMailboxStore


AgentState = Literal["IDLE", "WORKING", "SHUTDOWN"]

# Worker 实现回调：(worker_id, task, lane, mgr, feedback_or_none, attempt) -> summary_str
WorkerSolverFn = Callable[[str, TaskNode, WorktreeLane, WorktreeLaneManager, str | None, int], str]

# 独立 Verifier 校验回调：(task, lane, mgr) -> (passed: bool, diagnostic_report: str)
VerifierCheckFn = Callable[[TaskNode, WorktreeLane, WorktreeLaneManager], tuple[bool, str]]


@dataclass
class TeammateStatus:
    agent_id: str
    role: Literal["worker", "verifier"]
    state: AgentState = "IDLE"
    current_task: str | None = None
    completed_count: int = 0
    rejected_count: int = 0
    idle_cycles: int = 0
    shutdown_ack: bool = False


class TeamBoardCoordinator:
    """线程安全封装 Lab 07 TaskGraphStore 与 Lab 08 WorktreeLaneManager。"""

    def __init__(self, task_store: TaskGraphStore, worktree_mgr: WorktreeLaneManager) -> None:
        self.task_store = task_store
        self.worktree_mgr = worktree_mgr
        self._board_lock = threading.RLock()
        self._git_lock = threading.RLock()
        self._claim_history: list[tuple[str, str]] = []  # (task_id, owner) 用于测试验证零重复抢单

    def claim_next_ready(self, owner: str) -> TaskNode | None:
        """原子 CAS 抢单：多线程并发调用绝不会把同一个 READY 任务分给两个 Worker。"""
        with self._board_lock:
            ready = self.task_store.get_ready_tasks()
            if not ready:
                return None
            target = ready[0]
            claimed = self.task_store.claim_task(target.id, owner=owner)
            self._claim_history.append((claimed.id, owner))
            return claimed

    def get_task(self, task_id: str) -> TaskNode:
        with self._board_lock:
            return self.task_store.tasks[task_id]

    def complete_task(self, task_id: str, result_summary: str) -> tuple[TaskNode, list[str]]:
        with self._board_lock:
            return self.task_store.complete_task(task_id, result_summary=result_summary)

    def all_tasks_done(self) -> bool:
        with self._board_lock:
            tasks = self.task_store.tasks
            return bool(tasks) and all(t.status == "completed" for t in tasks.values())

    def open_lane_safe(self, lane_name: str, task_id: str, base_ref: str = "HEAD") -> WorktreeLane:
        with self._git_lock:
            return self.worktree_mgr.create_lane(name=lane_name, task_id=task_id, base_ref=base_ref)

    def keep_lane_safe(self, lane_name: str, summary: str, commit_message: str) -> WorktreeLane:
        with self._git_lock:
            return self.worktree_mgr.keep_lane(lane_name, summary=summary, commit_message=commit_message)

    def get_lane_safe(self, lane_name: str) -> WorktreeLane:
        with self._git_lock:
            return self.worktree_mgr.get_lane(lane_name)

    @property
    def claim_history(self) -> list[tuple[str, str]]:
        with self._board_lock:
            return list(self._claim_history)


class AgentTeamRuntime:
    """多 Agent 团队运行时：管理 Worker 池、独立 Verifier、JSONL 邮箱与优雅 RAII 关停。"""

    def __init__(
        self,
        coordinator: TeamBoardCoordinator,
        mailbox: JsonlMailboxStore,
        lead_id: str = "lead",
        verifier_id: str = "verifier",
    ) -> None:
        self.coordinator = coordinator
        self.mailbox = mailbox
        self.lead_id = lead_id
        self.verifier_id = verifier_id

        self._lock = threading.RLock()
        self._statuses: dict[str, TeammateStatus] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._stop_fallback = threading.Event()
        self.timeline: list[str] = []

    def _log(self, line: str) -> None:
        with self._lock:
            self.timeline.append(line)

    def _set_status(self, agent_id: str, **updates: Any) -> None:
        with self._lock:
            st = self._statuses[agent_id]
            for k, v in updates.items():
                setattr(st, k, v)

    def snapshot_statuses(self) -> dict[str, TeammateStatus]:
        with self._lock:
            return {
                k: TeammateStatus(
                    agent_id=v.agent_id,
                    role=v.role,
                    state=v.state,
                    current_task=v.current_task,
                    completed_count=v.completed_count,
                    rejected_count=v.rejected_count,
                    idle_cycles=v.idle_cycles,
                    shutdown_ack=v.shutdown_ack,
                )
                for k, v in self._statuses.items()
            }

    def member_ids(self) -> list[str]:
        with self._lock:
            return list(self._statuses.keys())

    # -------------------------------------------------------------------------
    # 启动独立 Verifier 与自主 Worker 线程
    # -------------------------------------------------------------------------
    def spawn_verifier(self, check_fn: VerifierCheckFn) -> str:
        with self._lock:
            if self.verifier_id in self._threads:
                raise ValueError(f"Verifier '{self.verifier_id}' already spawned")
            self._statuses[self.verifier_id] = TeammateStatus(agent_id=self.verifier_id, role="verifier")
            t = threading.Thread(
                target=self._verifier_loop,
                args=(check_fn,),
                name=f"team-{self.verifier_id}",
                daemon=True,
            )
            self._threads[self.verifier_id] = t
            t.start()
        self._log(f"[spawn] independent verifier='{self.verifier_id}' started")
        return self.verifier_id

    def spawn_worker(self, worker_id: str, solver_fn: WorkerSolverFn) -> str:
        with self._lock:
            if worker_id in self._threads:
                raise ValueError(f"Worker '{worker_id}' already spawned")
            self._statuses[worker_id] = TeammateStatus(agent_id=worker_id, role="worker")
            t = threading.Thread(
                target=self._worker_loop,
                args=(worker_id, solver_fn),
                name=f"team-{worker_id}",
                daemon=True,
            )
            self._threads[worker_id] = t
            t.start()
        self._log(f"[spawn] worker='{worker_id}' started")
        return worker_id

    def _verifier_loop(self, check_fn: VerifierCheckFn) -> None:
        vid = self.verifier_id
        while not self._stop_fallback.is_set():
            epoch = self.mailbox.current_epoch()
            msgs = self.mailbox.drain_unread(vid)
            did_work = False

            for msg in msgs:
                if msg.msg_type == "shutdown_request":
                    self.mailbox.send(
                        sender=vid,
                        recipient=msg.sender,
                        msg_type="shutdown_response",
                        payload={"approved": True, "agent_id": vid},
                        correlation_id=msg.msg_id,
                    )
                    self._set_status(vid, state="SHUTDOWN", current_task=None, shutdown_ack=True)
                    self._log(f"[shutdown] {vid} acked {msg.msg_id}")
                    return

                if msg.msg_type == "review_request":
                    did_work = True
                    task_id = str(msg.payload["task_id"])
                    lane_name = str(msg.payload["lane"])
                    worker_id = msg.sender
                    attempt = int(msg.payload.get("attempt", 1))
                    self._set_status(vid, state="WORKING", current_task=task_id)

                    task = self.coordinator.get_task(task_id)
                    lane = self.coordinator.get_lane_safe(lane_name)
                    passed, diag = check_fn(task, lane, self.coordinator.worktree_mgr)

                    if passed:
                        kept = self.coordinator.keep_lane_safe(
                            lane_name,
                            summary=f"Verified by {vid}: {diag}",
                            commit_message=f"feat({task_id}): verified lane {lane_name}",
                        )
                        _, unlocked = self.coordinator.complete_task(
                            task_id, result_summary=f"APPROVED by {vid} (sha={kept.commit_sha}): {diag}"
                        )
                        with self._lock:
                            self._statuses[vid].completed_count += 1
                        verdict_payload = {
                            "task_id": task_id,
                            "lane": lane_name,
                            "verdict": "APPROVED",
                            "commit_sha": kept.commit_sha,
                            "diagnostic": diag,
                            "unlocked": unlocked,
                        }
                        self.mailbox.send(vid, worker_id, "review_verdict", verdict_payload, correlation_id=msg.msg_id)
                        self.mailbox.send(vid, self.lead_id, "review_verdict", verdict_payload, correlation_id=msg.msg_id)
                        self._log(f"[verify:PASS] {task_id} in {lane_name} (attempt={attempt}) -> unlocked={unlocked}")
                        if unlocked:
                            workers = [
                                aid for aid, st in self.snapshot_statuses().items()
                                if st.role == "worker" and st.state != "SHUTDOWN"
                            ]
                            self.mailbox.broadcast(
                                vid, workers, "task_ready", {"unlocked_tasks": unlocked}
                            )
                    else:
                        with self._lock:
                            self._statuses[vid].rejected_count += 1
                        reject_payload = {
                            "task_id": task_id,
                            "lane": lane_name,
                            "verdict": "REJECTED",
                            "diagnostic": diag,
                            "attempt": attempt,
                        }
                        self.mailbox.send(vid, worker_id, "review_verdict", reject_payload, correlation_id=msg.msg_id)
                        self.mailbox.send(vid, self.lead_id, "review_verdict", reject_payload, correlation_id=msg.msg_id)
                        self._log(f"[verify:REJECT] {task_id} in {lane_name} (attempt={attempt}) -> {diag}")

            if not did_work:
                self._set_status(vid, state="IDLE", current_task=None)
                with self._lock:
                    self._statuses[vid].idle_cycles += 1
                self.mailbox.wait_for_wakeup(epoch, timeout_sec=0.15)

    def _worker_loop(self, worker_id: str, solver_fn: WorkerSolverFn) -> None:
        # 追踪当前正在等待 Verifier 审核的任务/通道，收到 REJECTED 时在原通道直接修复重提！
        in_review: dict[str, tuple[WorktreeLane, int]] = {}

        while not self._stop_fallback.is_set():
            epoch = self.mailbox.current_epoch()
            msgs = self.mailbox.drain_unread(worker_id)
            did_work = False

            for msg in msgs:
                if msg.msg_type == "shutdown_request":
                    self.mailbox.send(
                        sender=worker_id,
                        recipient=msg.sender,
                        msg_type="shutdown_response",
                        payload={"approved": True, "agent_id": worker_id},
                        correlation_id=msg.msg_id,
                    )
                    self._set_status(worker_id, state="SHUTDOWN", current_task=None, shutdown_ack=True)
                    self._log(f"[shutdown] {worker_id} acked {msg.msg_id}")
                    return

                if msg.msg_type == "review_verdict":
                    task_id = str(msg.payload["task_id"])
                    verdict = str(msg.payload["verdict"])
                    if verdict == "APPROVED":
                        in_review.pop(task_id, None)
                        with self._lock:
                            self._statuses[worker_id].completed_count += 1
                        did_work = True
                    elif verdict == "REJECTED" and task_id in in_review:
                        did_work = True
                        lane, prev_attempt = in_review[task_id]
                        next_attempt = prev_attempt + 1
                        feedback = str(msg.payload.get("diagnostic", "Failed verification"))
                        with self._lock:
                            self._statuses[worker_id].rejected_count += 1
                        self._set_status(worker_id, state="WORKING", current_task=task_id)
                        task = self.coordinator.get_task(task_id)
                        summary = solver_fn(
                            worker_id, task, lane, self.coordinator.worktree_mgr, feedback, next_attempt
                        )
                        in_review[task_id] = (lane, next_attempt)
                        self.mailbox.send(
                            sender=worker_id,
                            recipient=self.verifier_id,
                            msg_type="review_request",
                            payload={
                                "task_id": task.id,
                                "lane": lane.name,
                                "attempt": next_attempt,
                                "summary": summary,
                            },
                        )
                        self._log(f"[retry] {worker_id} resubmitted {task.id} (attempt={next_attempt})")

            # 仅当手上没有等待验收的任务时，才去共享看板原子抢新单
            if not in_review:
                claimed = self.coordinator.claim_next_ready(owner=worker_id)
                if claimed is not None:
                    did_work = True
                    self._set_status(worker_id, state="WORKING", current_task=claimed.id)
                    lane_name = f"{worker_id}-{claimed.id.lower()}"
                    lane = self.coordinator.open_lane_safe(lane_name=lane_name, task_id=claimed.id)
                    self._log(f"[claim] {worker_id} claimed {claimed.id} -> lane '{lane.name}'")

                    summary = solver_fn(
                        worker_id, claimed, lane, self.coordinator.worktree_mgr, None, 1
                    )
                    in_review[claimed.id] = (lane, 1)
                    self.mailbox.send(
                        sender=worker_id,
                        recipient=self.verifier_id,
                        msg_type="review_request",
                        payload={
                            "task_id": claimed.id,
                            "lane": lane.name,
                            "attempt": 1,
                            "summary": summary,
                        },
                    )
                    self._log(f"[submit] {worker_id} sent review_request({claimed.id}) -> {self.verifier_id}")

            if not did_work:
                self._set_status(worker_id, state="IDLE", current_task=next(iter(in_review.keys()), None))
                with self._lock:
                    self._statuses[worker_id].idle_cycles += 1
                self.mailbox.wait_for_wakeup(epoch, timeout_sec=0.15)

    # -------------------------------------------------------------------------
    # 等待全图完成 & 优雅停机握手（RAII 清理）
    # -------------------------------------------------------------------------
    def wait_until_all_done(self, timeout_sec: float = 20.0) -> bool:
        deadline = time.perf_counter() + timeout_sec
        while time.perf_counter() < deadline:
            if self.coordinator.all_tasks_done():
                # 稍微等一下让最后一个 APPROVED 回流到 worker 状态统计
                time.sleep(0.08)
                return True
            time.sleep(0.05)
        return self.coordinator.all_tasks_done()

    def graceful_shutdown(self, timeout_sec: float = 5.0) -> dict[str, bool]:
        """向全体成员发送 shutdown_request 并等待 shutdown_response 握手 + join 所有线程。"""
        members = self.member_ids()
        for aid in members:
            self.mailbox.send(
                sender=self.lead_id,
                recipient=aid,
                msg_type="shutdown_request",
                payload={"reason": "team_session_complete"},
            )

        deadline = time.perf_counter() + timeout_sec
        for aid, thread in list(self._threads.items()):
            remaining = max(0.05, deadline - time.perf_counter())
            thread.join(timeout=remaining)

        # 兜底强制停止任何尚未退出的线程
        self._stop_fallback.set()
        self.mailbox.wake_all()
        for thread in list(self._threads.values()):
            if thread.is_alive():
                thread.join(timeout=1.0)

        snaps = self.snapshot_statuses()
        return {aid: snaps[aid].shutdown_ack for aid in members}

    def alive_thread_count(self) -> int:
        with self._lock:
            return sum(1 for t in self._threads.values() if t.is_alive())

    def render_roster(self) -> str:
        snaps = self.snapshot_statuses()
        if not snaps:
            return "(No teammates spawned)"
        lines = ["# Async Agent Team Roster"]
        for st in snaps.values():
            lines.append(
                f"- [{st.state:<8}] {st.agent_id} ({st.role}) | task={st.current_task or '-'} "
                f"| done={st.completed_count} | rejected={st.rejected_count} | idle={st.idle_cycles} | ack={st.shutdown_ack}"
            )
        return "\n".join(lines)
