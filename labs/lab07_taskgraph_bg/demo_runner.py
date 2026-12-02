"""
Lab 07 · 统一演示 CLI (`demo_runner.py`)

支持两种模式：
  1. --demo-offline (零 API 成本)：演示 DAG 环检测、依赖解锁、真实后台非阻塞子进程并发运行与 RAII 强杀清理；
  2. 默认实跑模式 (DeepSeek API)：让 Agent 在 Lab 05 微内核上编排 3 节点 DAG 任务图并在后台异步跑耗时任务！
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import time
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
from labs.lab07_taskgraph_bg.bg_runner import BackgroundTaskManager
from labs.lab07_taskgraph_bg.plugins import (
    create_background_tasks_plugin,
    create_task_graph_plugin,
)
from labs.lab07_taskgraph_bg.task_graph import TaskGraphStore


def run_offline_demo() -> None:
    print("=== Lab 07 Offline Demo: DAG TaskGraph + Non-Blocking Background Tasks ===")
    with tempfile.TemporaryDirectory(prefix="lab07_demo_") as tmp:
        root = Path(tmp)
        store = TaskGraphStore(root / "task_graph.json")
        store.create_task("T1", "Compile Gameplay C++ Module")
        store.create_task("T2", "Validate Asset DataTables")
        store.create_task("T3", "Run Integration Smoke Tests", blocked_by=["T1", "T2"])

        print("\n1) Initial DAG Task Board:")
        print(store.render_board())

        print("\n2) Attempting Illegal Claim on Blocked T3 & Cycle T1 -> T3:")
        for action, fn in [
            ("claim T3 early", lambda: store.claim_task("T3")),
            ("cycle T1 -> T3", lambda: store.add_dependency("T1", "T3")),
        ]:
            try:
                fn()
            except ValueError as e:
                print(f"   [BLOCKED as expected] {action} => {e}")

        print("\n3) Launch Non-Blocking Background Job While Finishing T1 & T2:")
        mgr = BackgroundTaskManager(root)
        kernel = AgentKernel()
        kernel.mount("task_graph", create_task_graph_plugin(store))
        kernel.mount("bg_tasks", create_background_tasks_plugin(mgr))

        t0 = time.perf_counter()
        job = mgr.start_job([sys.executable, "-c", "import time; time.sleep(0.35); print('UBT_BUILD_OK')"], label="mock_ubt")
        print(f"   bg_run returned immediately in {(time.perf_counter()-t0)*1000:.1f}ms (job_id={job.job_id}, status={job.status})")

        # 在后台任务执行期间，主线程照常推进 T1、T2！
        store.claim_task("T1")
        _, u1 = store.complete_task("T1", "Compiled cleanly")
        store.claim_task("T2")
        _, u2 = store.complete_task("T2", "All tables valid")
        print(f"   Completed T1 & T2 -> Newly unlocked READY tasks: {u2}")

        finished = mgr.wait_for_job(job.job_id, wait_timeout=5.0)
        notes = mgr.drain_notifications()
        print(f"   Background job finished: {finished.status} ({finished.duration_sec}s) | drained={len(notes)}")
        print("\n4) Board After Auto-Unlock:")
        print(store.render_board())

        # 启动一个 60 秒长阻塞任务，验证 RAII dispose_all() 秒杀清理零孤儿
        long_job = mgr.start_job([sys.executable, "-c", "import time; time.sleep(60)"], label="orphan_guard_test")
        assert mgr.active_count() == 1
        kernel.dispose_all()
        assert mgr.active_count() == 0
        print(f"\n5) RAII Cleanup Verified: long job '{long_job.job_id}' terminated on kernel.dispose_all() (active=0) ✓")


def run_live_demo(model: str, out_dir: Path) -> None:
    api_key = os.getenv("DEEPSEEK_API_KEY")
    if not api_key or api_key.startswith("sk-your-"):
        raise SystemExit("Missing valid DEEPSEEK_API_KEY in .env.")
    base_url = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")

    out_dir.mkdir(parents=True, exist_ok=True)
    store = TaskGraphStore(out_dir / "task_graph.json")
    mgr = BackgroundTaskManager(out_dir)
    proj = LiveTelemetryProjection()

    kernel = AgentKernel()
    kernel.mount("telemetry", create_telemetry_plugin(proj, trace_md_path=out_dir / "trace_readable.md", verbose=True))
    kernel.mount("task_graph", create_task_graph_plugin(store))
    kernel.mount("bg_tasks", create_background_tasks_plugin(mgr))

    try:
        transport = DeepSeekTransport(api_key=api_key, model=model, base_url=base_url)
        loop = KernelAgentLoop(kernel=kernel, transport=transport)
        goal = (
            "1. Create a 3-node DAG using task_create: T1 ('Run background latency probe'), "
            "T2 ('Compute fibonacci(20) in background'), and T3 ('Final synthesis', blocked_by=['T1', 'T2']).\n"
            "2. Launch T1 and T2 asynchronously via bg_run_python (small python snippets printing results), "
            "claim and complete T1 & T2 once their outputs arrive (use bg_wait if still running), "
            "then claim and complete unlocked T3 with a concise summary."
        )
        print(f"=== Lab 07 Live DAG + Background Tasks | model={model} ===")
        loop.run(user_goal=goal, events_path=out_dir / "events.jsonl", max_turns=10)
        print("\n=== Final Persisted Task Board ===")
        print(store.render_board())
        print(f"\nArtifacts saved to: {out_dir}")
    finally:
        kernel.dispose_all()


def main() -> None:
    if load_dotenv is not None:
        load_dotenv(REPO_ROOT / ".env")
    parser = argparse.ArgumentParser(description="Lab 07: Persistent DAG TaskGraph & Background Tasks")
    parser.add_argument("--demo-offline", action="store_true", help="[Zero API Cost] Run DAG + async bg + RAII cleanup demo.")
    parser.add_argument("--model", type=str, default=None)
    parser.add_argument("--out-dir", type=Path, default=REPO_ROOT / "traces" / "lab07_taskgraph_bg")
    args = parser.parse_args()

    if args.demo_offline:
        run_offline_demo()
    else:
        run_live_demo(model=args.model or os.getenv("DEEPSEEK_MODEL", "deepseek-chat"), out_dir=args.out_dir)


if __name__ == "__main__":
    main()
