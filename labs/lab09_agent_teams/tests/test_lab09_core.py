"""
Lab 09 离线端到端核心单元测试（零 API Key，真实多线程 + 真实 git worktree + 持久化 JSONL 邮箱）：
  1. JSONL 邮箱持久化、游标 Exactly-Once 投递、重启恢复与优雅停机握手相关性；
  2. 4 并发 Worker 抢 6 个 DAG 任务：严格 CAS 零重复抢单 + 下游解锁唤醒 IDLE 线程 + 0 僵尸线程；
  3. 四章合体大联调（Lab 05 微内核 + Lab 07 DAG + Lab 08 Worktree + Lab 09 团队）：
     首轮缺陷被独立 Verifier REJECT → Worker 修复重提 → APPROVED → 自动解锁 T3 → 主工作区 100% 干净 → RAII 零泄漏！
"""

from __future__ import annotations

from pathlib import Path

from labs.lab05_cordis_plugins.kernel.runtime import AgentKernel
from labs.lab07_taskgraph_bg.plugins import create_task_graph_plugin
from labs.lab07_taskgraph_bg.task_graph import TaskGraphStore, TaskNode
from labs.lab08_worktree_lanes.worktree_manager import WorktreeLane, WorktreeLaneManager
from labs.lab08_worktree_lanes.worktree_plugin import create_worktree_lanes_plugin
from labs.lab09_agent_teams.demo_runner import (
    demo_independent_verifier,
    demo_solver,
    init_team_sandbox_repo,
)
from labs.lab09_agent_teams.mailbox import JsonlMailboxStore
from labs.lab09_agent_teams.team_plugin import create_agent_team_plugin
from labs.lab09_agent_teams.team_runtime import AgentTeamRuntime, TeamBoardCoordinator


def test_jsonl_mailbox_durable_cursor_exact_once_and_reload(tmp_path: Path) -> None:
    mb = JsonlMailboxStore(tmp_path / ".team")
    m1 = mb.send("lead", "worker-a", "message", {"text": "hello"})
    m2 = mb.send("lead", "worker-a", "shutdown_request", {"reason": "done"})
    assert mb.unread_count("worker-a") == 2

    # 首次 drain 拿到两条；再次 drain 应为 0（Exactly-Once），但磁盘审计历史完整保留！
    first_batch = mb.drain_unread("worker-a")
    assert [m.msg_id for m in first_batch] == [m1.msg_id, m2.msg_id]
    assert mb.drain_unread("worker-a") == []
    assert len(mb.read_all("worker-a")) == 2

    # 模拟进程重启：重新加载 JsonlMailboxStore，游标与 seq 必须无缝衔接
    reloaded = JsonlMailboxStore(tmp_path / ".team")
    assert reloaded.unread_count("worker-a") == 0
    m3 = reloaded.send("verifier", "worker-a", "review_verdict", {"verdict": "APPROVED"}, correlation_id=m1.msg_id)
    assert m3.seq == 3
    drained = reloaded.drain_unread("worker-a")
    assert len(drained) == 1 and drained[0].correlation_id == m1.msg_id


def test_concurrent_cas_claim_zero_double_claim_and_idle_wake(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    init_team_sandbox_repo(repo)
    store = TaskGraphStore(tmp_path / "task_graph.json")
    # 4 个并行根节点 + 2 个被依赖锁住的汇合节点，验证并发抢单零冲突 + IDLE 唤醒
    for i in range(1, 5):
        store.create_task(f"R{i}", f"Root task {i}")
    store.create_task("J1", "Join 1", blocked_by=["R1", "R2"])
    store.create_task("J2", "Join 2", blocked_by=["R3", "R4"])

    mgr = WorktreeLaneManager(repo)
    mb = JsonlMailboxStore(tmp_path / ".team")
    coord = TeamBoardCoordinator(store, mgr)
    rt = AgentTeamRuntime(coord, mb)

    def quick_solver(
        worker_id: str,
        task: TaskNode,
        lane: WorktreeLane,
        w_mgr: WorktreeLaneManager,
        feedback: str | None,
        attempt: int,
    ) -> str:
        w_mgr.write_file_in_lane(lane.name, f"{task.id}.txt", f"solved by {worker_id}\n")
        return f"wrote {task.id}.txt"

    def quick_verifier(task: TaskNode, lane: WorktreeLane, w_mgr: WorktreeLaneManager) -> tuple[bool, str]:
        text = w_mgr.read_file_in_lane(lane.name, f"{task.id}.txt")
        return ("solved by" in text), f"checked {task.id}.txt"

    rt.spawn_verifier(quick_verifier)
    for wid in ("w1", "w2", "w3", "w4"):
        rt.spawn_worker(wid, quick_solver)

    assert rt.wait_until_all_done(timeout_sec=25.0)
    acks = rt.graceful_shutdown(timeout_sec=5.0)
    assert all(acks.values())
    assert rt.alive_thread_count() == 0

    # 关键并发不变量：6 个任务恰好被认领 6 次，绝无重复认领！
    claimed_ids = [tid for tid, _ in coord.claim_history]
    assert len(claimed_ids) == 6
    assert len(set(claimed_ids)) == 6


def test_full_team_worktrees_verifier_rejection_retry_and_raii(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    init_team_sandbox_repo(repo)

    store = TaskGraphStore(tmp_path / "task_graph.json")
    store.create_task("T1", "Fix add_with_bonus (+10)")
    store.create_task("T2", "Fix make_slug")
    store.create_task("T3", "Generate release_note", blocked_by=["T1", "T2"])

    mgr = WorktreeLaneManager(repo)
    mb = JsonlMailboxStore(tmp_path / ".team")
    coord = TeamBoardCoordinator(store, mgr)
    rt = AgentTeamRuntime(coord, mb)
    shutdown_acks: dict[str, bool] = {}

    kernel = AgentKernel()
    kernel.mount("task_graph", create_task_graph_plugin(store))
    kernel.mount("worktree_lanes", create_worktree_lanes_plugin(mgr))
    kernel.mount("agent_team", create_agent_team_plugin(rt, shutdown_ack_log=shutdown_acks))

    rt.spawn_verifier(demo_independent_verifier)
    rt.spawn_worker("worker-a", demo_solver)
    rt.spawn_worker("worker-b", demo_solver)

    assert rt.wait_until_all_done(timeout_sec=25.0)

    # 1. 验证反自我打分闭环：T1 确实被独立 Verifier 打回 1 次并成功修复重提！
    lead_msgs = mb.read_all("lead")
    verdicts = [(m.payload.get("task_id"), m.payload.get("verdict")) for m in lead_msgs if m.msg_type == "review_verdict"]
    assert ("T1", "REJECTED") in verdicts
    assert ("T1", "APPROVED") in verdicts
    assert ("T2", "APPROVED") in verdicts
    assert ("T3", "APPROVED") in verdicts

    # 2. 验证三个任务均已晋级 KEPT 且拥有真实提交 SHA，主工作区 100% 干净
    assert mgr.main_repo_status_short() == ""
    kept_lanes = [ln for ln in mgr.lanes.values() if ln.status == "kept"]
    assert len(kept_lanes) == 3
    assert all(ln.commit_sha is not None for ln in kept_lanes)

    # 3. 验证 Cordis RAII LIFO 卸载：全员优雅停机、0 僵尸线程、0 内核泄漏！
    kernel.dispose_all()
    assert shutdown_acks == {"verifier": True, "worker-a": True, "worker-b": True}
    assert rt.alive_thread_count() == 0
    assert kernel.tool_names == []
    assert kernel.service_names == []
