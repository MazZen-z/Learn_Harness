"""
Lab 06 · 统一演示 CLI (`demo_runner.py`)

支持 3 种运行模式：
  1. --demo-mcp   (零 API 成本)：真实拉起 mcp_server.py 子进程，完整演示 JSON-RPC 2.0 握手、
     Tools/Resources/Prompts 三原语、挂载到 Lab 05 AgentKernel 以及 RAII 卸载自动关闭子进程！
  2. --demo-gate  (零 API 成本)：演示 HarnessDev K=3 多轮去噪门禁、单桶退化拦截、Token 红线
     以及 K=1 vs K=3 vs K=5 误晋级率蒙特卡洛统计对比！
  3. 默认实跑模式 (DeepSeek API)：主 Agent 通过 MCP + Sub-agent 上下文隔离协同排查线上故障日志！
"""

from __future__ import annotations

import argparse
import json
import os
import sys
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
from labs.lab06_mcp_subagent.denoised_eval import (
    GateConfig,
    TrialOutcome,
    aggregate_task_trials,
    evaluate_promotion_gate,
    simulate_single_vs_k3_false_positive,
    summarize_suite,
)
from labs.lab06_mcp_subagent.mcp_plugin import create_mcp_bridge_plugin
from labs.lab06_mcp_subagent.subagent_plugin import (
    SubagentTracker,
    create_subagent_isolation_plugin,
)


LAB_DIR = Path(__file__).resolve().parent
MCP_SERVER_SCRIPT = LAB_DIR / "mcp_server.py"
KB_DIR = LAB_DIR / "fixtures" / "knowledge_base"


def run_offline_mcp_demo() -> None:
    print("=== Demo 1: Native JSON-RPC 2.0 stdio MCP Server + Lab 05 RAII Kernel ===")
    kernel = AgentKernel()
    cmd = [sys.executable, str(MCP_SERVER_SCRIPT), "--kb-dir", str(KB_DIR)]
    scope = kernel.mount("mcp_kb", create_mcp_bridge_plugin("kb", command=cmd))
    client = kernel._services["mcp_client:kb"][1]

    try:
        print(f"Server Info       : {client.server_info}")
        print(f"Dynamic MCP Tools : {kernel.tool_names}")
        print(f"MCP Resources     : {[r['uri'] for r in client.list_resources()]}")
        print(f"MCP Prompts       : {[p['name'] for p in client.list_prompts()]}")

        out_search, _, _ = kernel.dispatch_tool("mcp__kb__search_docs", json.dumps({"query": "ROOT_CAUSE_CODE"}))
        print(f"\n[tools/call search_docs('ROOT_CAUSE_CODE')]\n{out_search}")

        out_sla, _, _ = kernel.dispatch_tool("mcp__kb__calc_sla", json.dumps({"error_count": 184, "total_requests": 10000}))
        print(f"\n[tools/call calc_sla(184, 10000)]\n{out_sla}")

        print(f"\nRecorded JSON-RPC 2.0 wire frames: {len(client.wire_frames)}")
        print(f"Subprocess alive before dispose(): {client.is_running}")
    finally:
        scope.dispose()
        print(f"Subprocess alive after  dispose(): {client.is_running}")
        print(f"Remaining kernel tools           : {kernel.tool_names}")


def run_offline_gate_demo() -> None:
    print("=== Demo 2: HarnessDev K=3 Denoised Promotion Gate & Variance Simulation ===")
    sim = simulate_single_vs_k3_false_positive(num_experiments=500, num_tasks=8, true_pass_prob=0.70, min_delta=0.05)
    print("\n1) Monte Carlo False-Positive Promotion Rate (0 true gain, 500 runs):")
    print(json.dumps(sim, indent=2))

    cfg = GateConfig(min_trials_k=3, min_score_delta=0.03, max_bucket_regression=0.0, max_token_cost_ratio=1.25)
    baseline = summarize_suite(
        "gen_000",
        [
            aggregate_task_trials("t_mcp", "mcp_protocol", [TrialOutcome(trial_idx=i, passed=(i < 2), score=1.0 if i < 2 else 0.0, tokens=3000) for i in range(3)]),
            aggregate_task_trials("t_log", "log_forensics", [TrialOutcome(trial_idx=i, passed=(i < 2), score=1.0 if i < 2 else 0.0, tokens=3200) for i in range(3)]),
        ],
        cfg.bucket_weights,
    )
    # 候选 A：单桶偏科（修好了 log_forensics 但弄坏了 mcp_protocol -> 必被拒！）
    cand_regressed = summarize_suite(
        "gen_001_regressed",
        [
            aggregate_task_trials("t_mcp", "mcp_protocol", [TrialOutcome(trial_idx=i, passed=(i == 0), score=1.0 if i == 0 else 0.0, tokens=3100) for i in range(3)]),
            aggregate_task_trials("t_log", "log_forensics", [TrialOutcome(trial_idx=i, passed=True, score=1.0, tokens=3100) for i in range(3)]),
        ],
        cfg.bucket_weights,
    )
    # 候选 B：两桶均衡提升且省 Token -> 晋级！
    cand_good = summarize_suite(
        "gen_002_promoted",
        [
            aggregate_task_trials("t_mcp", "mcp_protocol", [TrialOutcome(trial_idx=i, passed=True, score=1.0, tokens=2900) for i in range(3)]),
            aggregate_task_trials("t_log", "log_forensics", [TrialOutcome(trial_idx=i, passed=True, score=1.0, tokens=2800) for i in range(3)]),
        ],
        cfg.bucket_weights,
    )

    print("\n2) Candidate A (Bucket Regression) Gate Decision:")
    print(evaluate_promotion_gate(baseline, cand_regressed, cfg).model_dump_json(indent=2))
    print("\n3) Candidate B (Balanced Improvement) Gate Decision:")
    print(evaluate_promotion_gate(baseline, cand_good, cfg).model_dump_json(indent=2))


def run_live_orchestration(model: str, out_dir: Path) -> None:
    api_key = os.getenv("DEEPSEEK_API_KEY")
    if not api_key or api_key.startswith("sk-your-"):
        raise SystemExit("Missing valid DEEPSEEK_API_KEY in .env.")
    base_url = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")

    out_dir.mkdir(parents=True, exist_ok=True)
    mcp_cmd = [sys.executable, str(MCP_SERVER_SCRIPT), "--kb-dir", str(KB_DIR)]
    tracker = SubagentTracker()
    parent_telemetry = LiveTelemetryProjection()

    parent_kernel = AgentKernel()
    try:
        parent_kernel.mount(
            "telemetry",
            create_telemetry_plugin(parent_telemetry, trace_md_path=out_dir / "parent_trace.md", verbose=True),
        )
        # 主 Agent 仅挂载 spawn_subagent，把高噪音日志探索完全隔离在子 Agent 内！
        parent_kernel.mount(
            "subagent",
            create_subagent_isolation_plugin(
                child_transport_factory=lambda: DeepSeekTransport(api_key=api_key, model=model, base_url=base_url),
                child_plugins_installer=lambda ck: ck.mount("mcp_kb", create_mcp_bridge_plugin("kb", command=mcp_cmd)),
                tracker=tracker,
                trace_root=out_dir,
            ),
        )

        transport = DeepSeekTransport(api_key=api_key, model=model, base_url=base_url)
        loop = KernelAgentLoop(kernel=parent_kernel, transport=transport)
        goal = (
            "We had a production 503 outage. Delegate the noisy log investigation to `spawn_subagent` "
            "(it has read-only MCP tools over the incident logs and `calc_sla`). "
            "Ask it to check runbook.md and all incident logs, isolate the exact ROOT_CAUSE_CODE, "
            "leaked_connections root cause, and exact availability_pct SLA, then deliver a concise postmortem."
        )
        print(f"=== Lab 06 Live MCP + Sub-agent Orchestration | model={model} ===")
        store = loop.run(
            user_goal=goal,
            events_path=out_dir / "parent_events.jsonl",
            max_turns=6,
        )
        print("\n=== Sub-agent Isolation Metrics ===")
        for r in tracker.runs:
            print(
                f"  [{r.subagent_id}] turns={r.child_turns} tools={r.child_tool_calls} | "
                f"child_noise={r.child_internal_chars}c -> summary={r.returned_summary_chars}c "
                f"({r.noise_shielded_pct:.1f}% shielded!) | tokens={r.child_total_tokens}"
            )
        print(f"\nParent trace: {out_dir / 'parent_trace.md'} (events={len(store.events)})")
    finally:
        parent_kernel.dispose_all()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Lab 06: MCP, Sub-agent Isolation & K=3 Denoised Eval")
    parser.add_argument("--demo-mcp", action="store_true", help="[Zero API Cost] Run real stdio MCP server/client + RAII lifecycle demo.")
    parser.add_argument("--demo-gate", action="store_true", help="[Zero API Cost] Run HarnessDev K=3 gate & Monte Carlo variance demo.")
    parser.add_argument("--model", type=str, default=None)
    parser.add_argument("--out-dir", type=Path, default=REPO_ROOT / "traces" / "lab06_mcp_subagent")
    return parser.parse_args()


def main() -> None:
    if load_dotenv is not None:
        load_dotenv(REPO_ROOT / ".env")
    args = parse_args()
    if args.demo_mcp:
        run_offline_mcp_demo()
    elif args.demo_gate:
        run_offline_gate_demo()
    else:
        model = args.model or os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
        run_live_orchestration(model=model, out_dir=args.out_dir)


if __name__ == "__main__":
    main()
