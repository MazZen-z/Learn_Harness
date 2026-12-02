"""
Lab 09 · 统一演示 CLI (`demo_runner.py`)

支持两种模式：
  1. --demo-offline (零 API 成本)：
     在真实临时 Git 仓库中同时挂载 Lab 07 + Lab 08 + Lab 09 三大插件到 Lab 05 AgentKernel，
     启动 2 个并行自主 Worker + 1 个独立 Verifier：
       - Worker 1 & 2 原子 CAS 抢单 T1 & T2（零重复认领），各自开辟隔离 git worktree；
       - T1 首轮故意提交有缺陷代码 → 独立 Verifier 跑测试打回 REJECTED → Worker 按诊断修复重提 → APPROVED！
       - T1 & T2 全部验收通过 → 自动解锁 T3 → 休眠中的 IDLE 队友被条件变量瞬间唤醒抢单交付 T3！
       - kernel.dispose_all() 按 LIFO 逆序优雅握手停机全部线程（0 僵尸线程）、保留全部 KEPT 成果分支！
  2. 默认实跑模式 (DeepSeek API)：
     Lead Agent 由真实 DeepSeek 驱动，通过 team_status / mailbox_read / team_shutdown 协调真实异步团队完成交付。
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

try:
    from dotenv import load_dotenv
except ImportError:
    load_dotenv = None

from labs.lab05_cordis_plugins.kernel.loop import DeepSeekTransport, KernelAgentLoop
from labs.lab05_cordis_plugins.kernel.runtime import AgentKernel
from labs.lab05_cordis_plugins.plugins.telemetry_plugin import (
    LiveTelemetryProjection,
    create_telemetry_plugin,
)
from labs.lab07_taskgraph_bg.plugins import create_task_graph_plugin
from labs.lab07_taskgraph_bg.task_graph import TaskGraphStore, TaskNode
from labs.lab08_worktree_lanes.worktree_manager import WorktreeLane, WorktreeLaneManager
from labs.lab08_worktree_lanes.worktree_plugin import create_worktree_lanes_plugin
from labs.lab09_agent_teams.mailbox import JsonlMailboxStore
from labs.lab09_agent_teams.team_plugin import create_agent_team_plugin
from labs.lab09_agent_teams.team_runtime import AgentTeamRuntime, TeamBoardCoordinator


def init_team_sandbox_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    (repo_dir / "math_ops.py").write_text(
        "def add_with_bonus(a: int, b: int) -> int:\n    # BUG: missing +10 bonus!\n    return a + b\n",
        encoding="utf-8",
    )
    (repo_dir / "string_ops.py").write_text(
        "def make_slug(text: str) -> str:\n    # BUG: does not lowercase or replace spaces!\n    return text\n",
        encoding="utf-8",
    )
    (repo_dir / "release_note.py").write_text(
        "def build_banner() -> str:\n    return 'UNREADY'\n",
        encoding="utf-8",
    )
    for cmd in [
        ["git", "init", "-b", "main"],
        ["git", "config", "user.name", "Team Seed"],
        ["git", "config", "user.email", "seed@learn-harness.local"],
        ["git", "add", "."],
        ["git", "commit", "-m", "chore: initial buggy team sandbox repo"],
    ]:
        res = subprocess.run(cmd, cwd=str(repo_dir), capture_output=True, text=True, check=False)
        if res.returncode != 0:
            raise RuntimeError(f"Seed git command failed: {cmd} -> {res.stderr or res.stdout}")


def demo_solver(
    worker_id: str,
    task: TaskNode,
    lane: WorktreeLane,
    mgr: WorktreeLaneManager,
    feedback: str | None,
    attempt: int,
) -> str:
    if task.id == "T1":
        if attempt == 1:
            # 故意在首轮提交一个 off-by-one 缺陷（+9 而非 +10），检验独立 Verifier 的拦截能力！
            mgr.write_file_in_lane(
                lane.name,
                "math_ops.py",
                "def add_with_bonus(a: int, b: int) -> int:\n    return a + b + 9  # subtle bug!\n",
            )
            return "First attempt at math_ops.py bonus"
        # 收到 Verifier 打回诊断后，修正为正确的 +10！
        mgr.write_file_in_lane(
            lane.name,
            "math_ops.py",
            "def add_with_bonus(a: int, b: int) -> int:\n    return a + b + 10\n",
        )
        return f"Fixed math_ops.py after verifier feedback: {feedback}"

    if task.id == "T2":
        mgr.write_file_in_lane(
            lane.name,
            "string_ops.py",
            "def make_slug(text: str) -> str:\n    return '-'.join(text.strip().lower().split())\n",
        )
        return "Implemented lowercase hyphen slugify in string_ops.py"

    if task.id == "T3":
        mgr.write_file_in_lane(
            lane.name,
            "release_note.py",
            "def build_banner() -> str:\n    return 'RELEASE_READY:T1+T2_VERIFIED'\n",
        )
        return "Generated release_note.py after T1 & T2 unlocked T3"

    raise ValueError(f"Unexpected task {task.id}")


def demo_independent_verifier(
    task: TaskNode,
    lane: WorktreeLane,
    mgr: WorktreeLaneManager,
) -> tuple[bool, str]:
    """独立验收器：绝不相信 Worker 自报，直接在目标隔离 Worktree 中运行确定性断言！"""
    if task.id == "T1":
        rc, out = mgr.run_in_lane(
            lane.name,
            [sys.executable, "-c", "import math_ops; v = math_ops.add_with_bonus(3, 4); assert v == 17, f'expected 17 got {v}'; print('OK:17')"],
        )
        return (rc == 0), out
    if task.id == "T2":
        rc, out = mgr.run_in_lane(
            lane.name,
            [sys.executable, "-c", "import string_ops; s = string_ops.make_slug('  Hello UE5 Harness '); assert s == 'hello-ue5-harness', f'got {s}'; print('OK:' + s)"],
        )
        return (rc == 0), out
    if task.id == "T3":
        rc, out = mgr.run_in_lane(
            lane.name,
            [sys.executable, "-c", "import release_note; b = release_note.build_banner(); assert b == 'RELEASE_READY:T1+T2_VERIFIED'; print('OK:' + b)"],
        )
        return (rc == 0), out
    return False, f"Unknown task {task.id}"


def run_offline_demo() -> None:
    print("=== Lab 09 Offline Demo: Async Agent Team (DAG + Worktrees + JSONL Mailbox + Independent Verifier) ===")
    with tempfile.TemporaryDirectory(prefix="lab09_demo_") as tmp:
        root = Path(tmp)
        repo_dir = root / "sandbox_repo"
        init_team_sandbox_repo(repo_dir)

        store = TaskGraphStore(root / "task_graph.json")
        store.create_task("T1", "Fix add_with_bonus (+10) in math_ops.py")
        store.create_task("T2", "Fix make_slug in string_ops.py")
        store.create_task("T3", "Generate verified release_note.py", blocked_by=["T1", "T2"])

        mgr = WorktreeLaneManager(repo_dir)
        mailbox = JsonlMailboxStore(root / ".team")
        coord = TeamBoardCoordinator(store, mgr)
        runtime = AgentTeamRuntime(coord, mailbox)
        shutdown_acks: dict[str, bool] = {}

        # 一次性把 Lab 07 + Lab 08 + Lab 09 全套插件零修改挂载到 Lab 05 AgentKernel！
        kernel = AgentKernel()
        kernel.mount("task_graph", create_task_graph_plugin(store))
        kernel.mount("worktree_lanes", create_worktree_lanes_plugin(mgr))
        kernel.mount("agent_team", create_agent_team_plugin(runtime, shutdown_ack_log=shutdown_acks))

        runtime.spawn_verifier(demo_independent_verifier)
        runtime.spawn_worker("worker-a", demo_solver)
        runtime.spawn_worker("worker-b", demo_solver)

        done = runtime.wait_until_all_done(timeout_sec=20.0)
        assert done, "Team did not complete all tasks before timeout!"

        print("\n1) Execution Timeline (Watch T1 REJECT -> Retry -> PASS -> T3 Auto-Unlock!):")
        for line in runtime.timeline:
            print("  ", line)

        print("\n2) Triggering Cordis LIFO RAII kernel.dispose_all() (Graceful Shutdown Handshake):")
        kernel.dispose_all()
        print(f"   Shutdown ACKs:      {shutdown_acks}")
        print(f"   Alive threads:      {runtime.alive_thread_count()} (0 zombies ✓)")
        print(f"   Main git status:    '{mgr.main_repo_status_short()}' (100% CLEAN ✓)")
        print(f"   Total JSONL msgs:   {mailbox.total_message_count()} (durable audit log ✓)")

        print("\n3) Final Team Roster, DAG Board & Kept Worktree Lanes:")
        print(runtime.render_roster())
        print(store.render_board())
        print(mgr.render_table())


def run_live_demo(model: str, out_dir: Path) -> None:
    api_key = os.getenv("DEEPSEEK_API_KEY")
    if not api_key or api_key.startswith("sk-your-"):
        raise SystemExit("Missing valid DEEPSEEK_API_KEY in .env.")
    base_url = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")

    out_dir.mkdir(parents=True, exist_ok=True)
    repo_dir = out_dir / "sandbox_repo"
    if not (repo_dir / ".git").exists():
        init_team_sandbox_repo(repo_dir)

    store = TaskGraphStore(out_dir / "task_graph.json")
    if not store.tasks:
        store.create_task("T1", "Fix add_with_bonus (+10) in math_ops.py")
        store.create_task("T2", "Fix make_slug in string_ops.py")
        store.create_task("T3", "Generate verified release_note.py", blocked_by=["T1", "T2"])

    mgr = WorktreeLaneManager(repo_dir)
    mailbox = JsonlMailboxStore(out_dir / ".team")
    coord = TeamBoardCoordinator(store, mgr)
    runtime = AgentTeamRuntime(coord, mailbox)
    proj = LiveTelemetryProjection()

    kernel = AgentKernel()
    kernel.mount("telemetry", create_telemetry_plugin(proj, trace_md_path=out_dir / "trace_readable.md", verbose=True))
    kernel.mount("task_graph", create_task_graph_plugin(store))
    kernel.mount("worktree_lanes", create_worktree_lanes_plugin(mgr))
    kernel.mount("agent_team", create_agent_team_plugin(runtime))

    try:
        runtime.spawn_verifier(demo_independent_verifier)
        runtime.spawn_worker("worker-a", demo_solver)
        runtime.spawn_worker("worker-b", demo_solver)
        runtime.wait_until_all_done(timeout_sec=20.0)

        transport = DeepSeekTransport(api_key=api_key, model=model, base_url=base_url)
        loop = KernelAgentLoop(kernel=kernel, transport=transport)
        goal = (
            "You are the Team Lead coordinating an async multi-agent team.\n"
            "1. Call team_status and mailbox_read(agent_id='lead', drain=false) to audit all review verdicts, "
            "the DAG board, and the promoted git worktree lanes.\n"
            "2. Call team_shutdown to execute the graceful shutdown handshake.\n"
            "3. Produce a concise release engineering summary noting which task was rejected & retried, "
            "and list the verified commit SHAs for T1, T2, and T3."
        )
        print(f"=== Lab 09 Live Lead Audit & Graceful Shutdown | model={model} ===")
        loop.run(user_goal=goal, events_path=out_dir / "events.jsonl", max_turns=8)
        print(f"\nArtifacts saved to: {out_dir}")
    finally:
        kernel.dispose_all()


def main() -> None:
    if load_dotenv is not None:
        load_dotenv(REPO_ROOT / ".env")
    parser = argparse.ArgumentParser(description="Lab 09: Async Multi-Agent Teams")
    parser.add_argument("--demo-offline", action="store_true", help="[Zero API Cost] Run live multi-threaded team + verifier demo.")
    parser.add_argument("--model", type=str, default=None)
    parser.add_argument("--out-dir", type=Path, default=REPO_ROOT / "traces" / "lab09_agent_teams")
    args = parser.parse_args()

    if args.demo_offline:
        run_offline_demo()
    else:
        run_live_demo(model=args.model or os.getenv("DEEPSEEK_MODEL", "deepseek-chat"), out_dir=args.out_dir)


if __name__ == "__main__":
    main()
