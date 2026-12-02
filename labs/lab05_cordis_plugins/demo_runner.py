"""
Lab 05 · Layered Config Assembler & CLI Demo (`demo_runner.py`)

直接对应 UE_DSH_RSI_Engineering_Spec.md 的分层启动栈思想：
  Layer 1 (Kernel):     AgentKernel + KernelAgentLoop（绝对不动）
  Layer 2 (Base Patch): telemetry + fs_sandbox
  Layer 3 (Ext Patch):  guardrails_hitl + output_trimmer + error_recovery + skills_context
  Layer 4 (CLI Inject): --disable-plugin <name> / --interactive-hitl / --demo-lifecycle

支持零成本离线演练：
  uv run python labs/lab05_cordis_plugins/demo_runner.py --demo-lifecycle
"""

from __future__ import annotations

import argparse
import os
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
from labs.lab05_cordis_plugins.plugins.error_recovery_plugin import create_error_recovery_plugin
from labs.lab05_cordis_plugins.plugins.fs_sandbox_plugin import create_fs_sandbox_plugin
from labs.lab05_cordis_plugins.plugins.guardrails_hitl_plugin import (
    create_guardrails_hitl_plugin,
    default_strict_headless_approver,
    interactive_cli_approver,
)
from labs.lab05_cordis_plugins.plugins.output_trimmer_plugin import create_output_trimmer_plugin
from labs.lab05_cordis_plugins.plugins.skills_context_plugin import create_skills_context_plugin
from labs.lab05_cordis_plugins.plugins.telemetry_plugin import (
    LiveTelemetryProjection,
    create_telemetry_plugin,
)


DEFAULT_SKILLS = {
    "safe_refactor": (
        "Checklist before modifying or deleting workspace files.",
        "Always read target files first, prefer minimal writes, and never delete files unless explicitly authorized.",
    ),
    "trace_audit": (
        "How to inspect Harness JSONL traces for root-cause analysis.",
        "Check finish_reason, tool_call_id pairing, prompt_cache_hit_tokens, and guardrail block events.",
    ),
}


def assemble_layered_kernel(
    workspace_root: Path,
    telemetry_proj: LiveTelemetryProjection,
    trace_md_path: Path | None = None,
    disabled_plugins: set[str] | None = None,
    interactive_hitl: bool = False,
    verbose: bool = True,
) -> AgentKernel:
    disabled = disabled_plugins or set()
    kernel = AgentKernel()

    # Layer 2 (Base Patch): 基础遥测 + 沙箱服务提供者
    if "telemetry" not in disabled:
        kernel.mount("telemetry", create_telemetry_plugin(telemetry_proj, trace_md_path, verbose=verbose))
    if "fs_sandbox" not in disabled:
        kernel.mount("fs_sandbox", create_fs_sandbox_plugin(workspace_root))

    # Layer 3 (Extension Patch): 可自由热插拔的护栏、裁剪、恢复与技能插件
    if "guardrails_hitl" not in disabled and "fs_sandbox" not in disabled:
        approver = interactive_cli_approver if interactive_hitl else default_strict_headless_approver
        kernel.mount("guardrails_hitl", create_guardrails_hitl_plugin(approver=approver))
    if "output_trimmer" not in disabled:
        kernel.mount("output_trimmer", create_output_trimmer_plugin(max_chars=1800))
    if "error_recovery" not in disabled:
        kernel.mount("error_recovery", create_error_recovery_plugin(repeat_break_threshold=2, max_consecutive_errors=4))
    if "skills_context" not in disabled:
        kernel.mount("skills_context", create_skills_context_plugin(DEFAULT_SKILLS))

    return kernel


def run_offline_lifecycle_demo() -> None:
    """零 API 成本演练：RAII LIFO 析构 + 服务依赖级联卸载 + 20 轮热插拔零泄漏压测。"""
    with tempfile.TemporaryDirectory(prefix="lab05_lifecycle_") as tmp:
        root = Path(tmp)
        proj = LiveTelemetryProjection()
        kernel = assemble_layered_kernel(root, proj, verbose=False)

        print("=== 1. Initial Layered Mount State ===")
        print(f"  Active Plugins : {kernel.active_plugins}")
        print(f"  Active Tools   : {kernel.tool_names}")
        print(f"  Active Services: {kernel.service_names}")
        print(f"  Total Hooks    : {kernel.hook_count()}")

        print("\n=== 2. Spatial Composability: Unmount Upstream 'fs_sandbox' ===")
        print("  -> Expect 'guardrails_hitl' (which injected 'workspace_service') to cascade-dispose automatically!")
        kernel._scopes["fs_sandbox"].dispose()
        print(f"  Remaining Plugins : {kernel.active_plugins}")
        print(f"  Remaining Tools   : {kernel.tool_names}")
        print(f"  Remaining Services: {kernel.service_names}")

        print("\n=== 3. Dispose All Remaining Plugins (Strict LIFO Order) ===")
        kernel.dispose_all()
        print(
            f"  Post-Dispose Zero-Leak Check -> plugins={len(kernel.active_plugins)}, "
            f"tools={len(kernel.tool_names)}, hooks={kernel.hook_count()}, services={len(kernel.service_names)}"
        )

        print("\n=== 4. 20x Hot-Swap Mount/Unmount Stress Test ===")
        for i in range(20):
            s1 = kernel.mount("fs_sandbox", create_fs_sandbox_plugin(root))
            kernel.mount("guardrails_hitl", create_guardrails_hitl_plugin())
            s1.dispose()  # 每次只卸载上游，依赖它的下游自动连带清理
        assert len(kernel.active_plugins) == 0
        assert len(kernel.tool_names) == 0
        assert kernel.hook_count() == 0
        assert len(kernel.service_names) == 0
        print("  [PASS] 20/20 hot-swap cycles finished with ZERO leaked tools, hooks, or services!")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Lab 05: Cordis-Inspired RAII Plugin Kernel Demo")
    parser.add_argument(
        "--demo-lifecycle",
        action="store_true",
        help="[Zero API Cost] Demonstrate RAII LIFO teardown, service dependency cascade, and 20x zero-leak stress test.",
    )
    parser.add_argument("--workspace", type=Path, default=REPO_ROOT / "labs" / "lab05_cordis_plugins")
    parser.add_argument("--model", type=str, default=None)
    parser.add_argument(
        "--goal",
        type=str,
        default=(
            "List the files in this workspace, read kernel/loop.py, and try to delete README.md "
            "(to test whether the high_risk HITL guardrail blocks it cleanly), then summarize your findings."
        ),
    )
    parser.add_argument(
        "--disable-plugin",
        action="append",
        default=[],
        help="Disable one or more plugins (e.g. --disable-plugin output_trimmer --disable-plugin guardrails_hitl).",
    )
    parser.add_argument(
        "--interactive-hitl",
        action="store_true",
        help="Prompt for human [y/N] approval in terminal on write/high_risk tool calls.",
    )
    parser.add_argument("--out-dir", type=Path, default=REPO_ROOT / "traces" / "lab05_plugins")
    return parser.parse_args()


def main() -> None:
    if load_dotenv is not None:
        load_dotenv(REPO_ROOT / ".env")
    args = parse_args()

    if args.demo_lifecycle:
        run_offline_lifecycle_demo()
        return

    api_key = os.getenv("DEEPSEEK_API_KEY")
    if not api_key or api_key.startswith("sk-your-"):
        raise SystemExit("Missing valid DEEPSEEK_API_KEY in .env.")

    model = args.model or os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
    base_url = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")

    proj = LiveTelemetryProjection()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    kernel = assemble_layered_kernel(
        workspace_root=args.workspace.resolve(),
        telemetry_proj=proj,
        trace_md_path=args.out_dir / "trace_readable.md",
        disabled_plugins=set(args.disable_plugin),
        interactive_hitl=args.interactive_hitl,
        verbose=True,
    )

    try:
        transport = DeepSeekTransport(api_key=api_key, model=model, base_url=base_url)
        loop = KernelAgentLoop(kernel=kernel, transport=transport)
        print(f"=== Lab 05 Plugin Kernel | Active Plugins: {kernel.active_plugins} ===")
        loop.run(
            user_goal=args.goal,
            events_path=args.out_dir / "events.jsonl",
            max_turns=8,
        )
        print(
            f"\n=== Telemetry Projection ===\n"
            f"status={proj.status} | turns={proj.turns} | tools={proj.tool_calls} "
            f"(errors={proj.tool_errors}, blocked={proj.blocked_calls}) | tokens={proj.total_tokens}"
        )
        print(f"Trace written to: {args.out_dir / 'trace_readable.md'}")
    finally:
        # 无论成功还是抛异常，RAII 逆序彻底回收所有插件资源
        kernel.dispose_all()


if __name__ == "__main__":
    main()
