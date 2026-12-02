"""
Lab 08 · 统一演示 CLI (`demo_runner.py`)

支持两种模式：
  1. --demo-offline (零 API 成本)：
     在临时真实 Git 仓库中，同时挂载 Lab 07 TaskGraph + Lab 08 WorktreeLanes 到 Lab 05 AgentKernel，
     演示：两个并发 Worktree 通道同时改同一份文件零冲突、主工作区 100% 干净、
     绑定任务完成自动解锁 T3、以及 RAII 卸载时只回收遗弃 active 通道而完整保留 kept 成果通道！
  2. 默认实跑模式 (DeepSeek API)：
     在临时沙盒 Git 仓库中，让 DeepSeek 开辟独立 Worktree 通道修复 Bug、跑测试、抽 Diff 并提交保留。
"""

from __future__ import annotations

import argparse
import json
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
from labs.lab07_taskgraph_bg.task_graph import TaskGraphStore
from labs.lab08_worktree_lanes.worktree_manager import WorktreeLaneManager
from labs.lab08_worktree_lanes.worktree_plugin import create_worktree_lanes_plugin


SEED_CALC_PY = '''"""Pricing module with seeded bug."""


def total_price(subtotal: float, tax_rate: float = 0.1) -> float:
    # BUG: subtracts tax instead of adding it!
    return round(subtotal * (1.0 - tax_rate), 2)
'''


def init_sandbox_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    (repo_dir / "pricing.py").write_text(SEED_CALC_PY, encoding="utf-8")
    for cmd in [
        ["git", "init", "-b", "main"],
        ["git", "config", "user.name", "Demo Seed"],
        ["git", "config", "user.email", "seed@learn-harness.local"],
        ["git", "add", "."],
        ["git", "commit", "-m", "chore: initial seeded pricing module"],
    ]:
        res = subprocess.run(cmd, cwd=str(repo_dir), capture_output=True, text=True, check=False)
        if res.returncode != 0:
            raise RuntimeError(f"Seed git command failed: {cmd} -> {res.stderr or res.stdout}")


def run_offline_demo() -> None:
    print("=== Lab 08 Offline Demo: Production Git Worktree Execution Lanes ===")
    with tempfile.TemporaryDirectory(prefix="lab08_demo_") as tmp:
        repo_dir = Path(tmp) / "sandbox_repo"
        init_sandbox_git_repo(repo_dir)

        store = TaskGraphStore(Path(tmp) / "task_graph.json")
        store.create_task("T1", "Fix tax bug in pricing.py")
        store.create_task("T2", "Try experimental 20% promo in pricing.py")
        store.create_task("T3", "Final release check", blocked_by=["T1", "T2"])

        mgr = WorktreeLaneManager(repo_dir)
        cleaned_log: list[str] = []

        kernel = AgentKernel()
        kernel.mount("task_graph", create_task_graph_plugin(store))
        kernel.mount("worktree_lanes", create_worktree_lanes_plugin(mgr, raii_cleaned_log=cleaned_log))

        print("\n1) Control-Plane Guard: attempt opening lane for blocked T3:")
        out_blk, is_err, _ = kernel.dispatch_tool(
            "lane_create", json.dumps({"name": "early-release", "task_id": "T3"})
        )
        print(f"   [BLOCKED={is_err}] {out_blk}")

        print("\n2) Spawn Two Parallel Lanes Editing the EXACT SAME FILE (pricing.py):")
        kernel.dispatch_tool("lane_create", json.dumps({"name": "fix-tax", "task_id": "T1"}))
        kernel.dispatch_tool("lane_create", json.dumps({"name": "exp-promo", "task_id": "T2"}))

        fixed_code = SEED_CALC_PY.replace("1.0 - tax_rate", "1.0 + tax_rate").replace(
            "# BUG: subtracts tax instead of adding it!", "# FIXED: add tax correctly"
        )
        promo_code = SEED_CALC_PY.replace("1.0 - tax_rate", "0.8 * (1.0 + tax_rate)")
        kernel.dispatch_tool(
            "lane_write_file", json.dumps({"lane": "fix-tax", "rel_path": "pricing.py", "content": fixed_code})
        )
        kernel.dispatch_tool(
            "lane_write_file", json.dumps({"lane": "exp-promo", "rel_path": "pricing.py", "content": promo_code})
        )

        # 在各自隔离通道中运行测试，验证同一文件呈现完全不同的结果！
        out_l1, _, _ = kernel.dispatch_tool(
            "lane_run_python",
            json.dumps({"lane": "fix-tax", "python_code": "import pricing; print('fix-tax:', pricing.total_price(100, 0.1))"}),
        )
        out_l2, _, _ = kernel.dispatch_tool(
            "lane_run_python",
            json.dumps({"lane": "exp-promo", "python_code": "import pricing; print('exp-promo:', pricing.total_price(100, 0.1))"}),
        )
        print(f"   Lane 1 test -> {out_l1.splitlines()[-1]}")
        print(f"   Lane 2 test -> {out_l2.splitlines()[-1]}")
        print(f"   Main repo git status --short: '{mgr.main_repo_status_short()}' (100% CLEAN!)")

        print("\n3) Promote Lane 1 (KEEP + commit) & Discard Lane 2 (REMOVE) -> Auto-Unlock T3:")
        diff_l1 = mgr.extract_diff("fix-tax")
        print(f"   fix-tax changed_files={diff_l1['changed_files']} | diff_stat={diff_l1['diff_stat']}")
        out_c1, _, _ = kernel.dispatch_tool(
            "lane_close",
            json.dumps({
                "lane": "fix-tax",
                "action": "keep",
                "commit_message": "fix: add tax_rate instead of subtracting",
                "summary": "Verified 110.0 on subtotal=100",
                "complete_bound_task": True,
            }),
        )
        out_c2, _, _ = kernel.dispatch_tool(
            "lane_close",
            json.dumps({
                "lane": "exp-promo",
                "action": "remove",
                "summary": "Discarded experiment after review",
                "complete_bound_task": True,
            }),
        )
        print(f"   {out_c1}")
        print(f"   {out_c2}")

        print("\n4) RAII Selective Teardown (kill abandoned active lane, preserve kept lane):")
        kernel.dispatch_tool("lane_create", json.dumps({"name": "abandoned-wip"}))
        print(f"   Before dispose_all(): worktree_count={len(mgr.git_worktree_list())}, active={[l.name for l in mgr.active_lanes()]}")
        kernel.dispose_all()
        print(f"   After  dispose_all(): worktree_count={len(mgr.git_worktree_list())}, cleaned={cleaned_log}")
        print(f"   Kept lane 'fix-tax' still exists on disk: {Path(mgr.get_lane('fix-tax').path).is_dir()} ✓")
        print(f"   Abandoned lane 'abandoned-wip' removed:   {not Path(mgr.get_lane('abandoned-wip').path).exists()} ✓")

        print("\n5) Final State:")
        print(mgr.render_table())
        print(store.render_board())


def run_live_demo(model: str, out_dir: Path) -> None:
    api_key = os.getenv("DEEPSEEK_API_KEY")
    if not api_key or api_key.startswith("sk-your-"):
        raise SystemExit("Missing valid DEEPSEEK_API_KEY in .env.")
    base_url = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")

    out_dir.mkdir(parents=True, exist_ok=True)
    repo_dir = out_dir / "sandbox_repo"
    if not (repo_dir / ".git").exists():
        init_sandbox_git_repo(repo_dir)

    store = TaskGraphStore(out_dir / "task_graph.json")
    if "T1" not in store.tasks:
        store.create_task("T1", "Fix tax calculation bug in pricing.py inside an isolated worktree lane")
    mgr = WorktreeLaneManager(repo_dir)
    proj = LiveTelemetryProjection()

    kernel = AgentKernel()
    kernel.mount("telemetry", create_telemetry_plugin(proj, trace_md_path=out_dir / "trace_readable.md", verbose=True))
    kernel.mount("task_graph", create_task_graph_plugin(store))
    kernel.mount("worktree_lanes", create_worktree_lanes_plugin(mgr))

    try:
        transport = DeepSeekTransport(api_key=api_key, model=model, base_url=base_url)
        loop = KernelAgentLoop(kernel=kernel, transport=transport)
        goal = (
            "1. Create an isolated worktree lane named 'fix-tax' bound to task_id='T1' using lane_create.\n"
            "2. Read pricing.py via lane_read_file, fix the tax calculation bug via lane_write_file so total_price(100, 0.1) == 110.0.\n"
            "3. Verify with lane_run_python and inspect with lane_diff.\n"
            "4. Close the lane with action='keep', a concise commit_message, and complete_bound_task=true."
        )
        print(f"=== Lab 08 Live Git Worktree Lanes | model={model} ===")
        loop.run(user_goal=goal, events_path=out_dir / "events.jsonl", max_turns=10)
        print("\n" + mgr.render_table())
        print("\n" + store.render_board())
        print(f"\nArtifacts saved to: {out_dir}")
    finally:
        kernel.dispose_all()


def main() -> None:
    if load_dotenv is not None:
        load_dotenv(REPO_ROOT / ".env")
    parser = argparse.ArgumentParser(description="Lab 08: Production Git Worktree Execution Lanes")
    parser.add_argument("--demo-offline", action="store_true", help="[Zero API Cost] Run real git worktree isolation & RAII demo.")
    parser.add_argument("--model", type=str, default=None)
    parser.add_argument("--out-dir", type=Path, default=REPO_ROOT / "traces" / "lab08_worktree_lanes")
    args = parser.parse_args()

    if args.demo_offline:
        run_offline_demo()
    else:
        run_live_demo(model=args.model or os.getenv("DEEPSEEK_MODEL", "deepseek-chat"), out_dir=args.out_dir)


if __name__ == "__main__":
    main()
