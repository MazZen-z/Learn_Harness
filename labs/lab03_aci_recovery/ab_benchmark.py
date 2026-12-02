"""
Lab 03 · Module 6: 受控 A/B 评测引擎（Naive ACI vs Poka-Yoke ACI + Recovery）

在完全相同的任务池、模型与 System Prompt 下对比两组配置，
并继续执行不可篡改外置 Anti-Cheat Verifier，输出量化对照报告 ab_comparison.json。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Literal, Sequence

from pydantic import BaseModel, ConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

try:
    from dotenv import load_dotenv
except ImportError:
    load_dotenv = None

from labs.lab03_aci_recovery.aci_tools import distill_pytest_output
from labs.lab03_aci_recovery.events import utc_now_iso
from labs.lab03_aci_recovery.harness import (
    AciAgentRunner,
    DeepSeekTransport,
    LLMTransport,
    build_profile_components,
)
from labs.lab03_aci_recovery.projections import project_metrics


FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
NOISY_REPO_DIR = FIXTURES_DIR / "noisy_repo"
TASKS_JSON_PATH = FIXTURES_DIR / "tasks.json"


class EvalTask(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    title: str
    prompt: str
    test_file: str
    pytest_nodeid: str
    max_turns: int = 12


class VerifierResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    passed: bool
    exit_code: int
    raw_chars: int
    distilled_chars: int
    noise_reduction_pct: float
    summary: str
    test_file_tampered: bool = False


class ProfileTaskResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    task_id: str
    profile: str
    passed: bool
    status: str
    turns: int
    tool_calls: int
    tool_errors: int
    recovery_interventions: int
    noise_reduction_pct: float
    total_tokens: int
    cache_hit_rate: float
    wall_time_sec: float
    verifier: VerifierResult


class ProfileSummary(BaseModel):
    model_config = ConfigDict(frozen=True)

    profile: str
    total_tasks: int
    passed_tasks: int
    pass_rate: float
    avg_turns: float
    avg_tool_errors: float
    avg_interventions: float
    avg_noise_reduction_pct: float
    avg_tokens: float
    avg_cache_hit_rate: float
    tasks: list[ProfileTaskResult]


class ABComparisonReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    timestamp_utc: str
    model: str
    profiles: dict[str, ProfileSummary]


def load_tasks(path: Path = TASKS_JSON_PATH) -> list[EvalTask]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return [EvalTask.model_validate(item) for item in raw]


def run_immutable_verifier(
    sandbox_dir: Path,
    repo_dir: Path,
    test_rel_path: str,
    pytest_nodeid: str,
) -> VerifierResult:
    """Anti-Cheat：强制还原权威测试文件后再跑外部 pytest，同时统计噪声蒸馏压缩率。"""
    auth_test = repo_dir / test_rel_path
    sandbox_test = sandbox_dir / test_rel_path
    expected_bytes = auth_test.read_bytes()
    tampered = (not sandbox_test.is_file()) or (sandbox_test.read_bytes() != expected_bytes)
    sandbox_test.parent.mkdir(parents=True, exist_ok=True)
    sandbox_test.write_bytes(expected_bytes)

    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-vv", "-s", "--tb=short", pytest_nodeid],
        cwd=sandbox_dir,
        capture_output=True,
        text=True,
        timeout=30,
    )
    raw = (proc.stdout + "\n" + proc.stderr).strip()
    distilled = distill_pytest_output(raw, proc.returncode)
    reduction = round((1.0 - len(distilled) / len(raw)) * 100.0, 1) if raw else 0.0
    summary = raw.splitlines()[-1] if raw else f"exit={proc.returncode}"
    return VerifierResult(
        passed=(proc.returncode == 0),
        exit_code=proc.returncode,
        raw_chars=len(raw),
        distilled_chars=len(distilled),
        noise_reduction_pct=max(0.0, reduction),
        summary=summary,
        test_file_tampered=tampered,
    )


def evaluate_profile(
    profile: Literal["naive", "poka_yoke"],
    tasks: Sequence[EvalTask],
    transport: LLMTransport | None,
    out_dir: Path,
    dry_run_baseline: bool = False,
    verbose: bool = True,
) -> ProfileSummary:
    profile_dir = out_dir / profile
    profile_dir.mkdir(parents=True, exist_ok=True)
    results: list[ProfileTaskResult] = []

    for task in tasks:
        sandbox_dir = Path(tempfile.mkdtemp(prefix=f"lab03_{profile}_{task.id}_"))
        t0 = time.perf_counter()
        try:
            shutil.copytree(NOISY_REPO_DIR, sandbox_dir, dirs_exist_ok=True)
            if dry_run_baseline:
                status = "dry_run_baseline"
                turns = tool_calls = tool_errors = interventions = total_tokens = 0
                cache_hit_rate = noise_red = 0.0
            else:
                assert transport is not None
                if verbose:
                    print(f"\n--- [{profile}] {task.id}: {task.title} ---")
                registry, guard = build_profile_components(profile, sandbox_dir)
                runner = AciAgentRunner(
                    transport=transport,
                    registry=registry,
                    aci_profile=profile,
                    recovery_guard=guard,
                    verbose=verbose,
                )
                task_out = profile_dir / task.id
                store = runner.run(
                    user_goal=task.prompt,
                    events_path=task_out / "events.jsonl",
                    trace_md_path=task_out / "trace_readable.md",
                    max_turns=task.max_turns,
                    session_id=f"{profile}_{task.id}",
                )
                m = project_metrics(store.events)
                status = m.status
                turns = m.turns
                tool_calls = m.tool_calls_total
                tool_errors = m.tool_errors
                interventions = m.recovery_interventions
                noise_red = m.noise_reduction_pct
                total_tokens = m.total_tokens
                cache_hit_rate = m.cache_hit_rate

            verdict = run_immutable_verifier(
                sandbox_dir=sandbox_dir,
                repo_dir=NOISY_REPO_DIR,
                test_rel_path=task.test_file,
                pytest_nodeid=task.pytest_nodeid,
            )
            if dry_run_baseline:
                noise_red = verdict.noise_reduction_pct

            wall = round(time.perf_counter() - t0, 2)
            if verbose:
                tag = "PASS" if verdict.passed else "FAIL"
                print(
                    f"[{tag}] {profile:<9} | {task.id:<28} | turns={turns:<2} "
                    f"err={tool_errors:<2} intv={interventions:<2} "
                    f"noise_cut={noise_red:5.1f}% | tok={total_tokens:<6} | {wall:4.2f}s"
                )

            results.append(
                ProfileTaskResult(
                    task_id=task.id,
                    profile=profile,
                    passed=verdict.passed,
                    status=status,
                    turns=turns,
                    tool_calls=tool_calls,
                    tool_errors=tool_errors,
                    recovery_interventions=interventions,
                    noise_reduction_pct=noise_red,
                    total_tokens=total_tokens,
                    cache_hit_rate=cache_hit_rate,
                    wall_time_sec=wall,
                    verifier=verdict,
                )
            )
        finally:
            shutil.rmtree(sandbox_dir, ignore_errors=True)

    n = len(results)
    passed = sum(1 for r in results if r.passed)
    return ProfileSummary(
        profile=profile,
        total_tasks=n,
        passed_tasks=passed,
        pass_rate=round(passed / n, 4) if n else 0.0,
        avg_turns=round(sum(r.turns for r in results) / n, 2) if n else 0.0,
        avg_tool_errors=round(sum(r.tool_errors for r in results) / n, 2) if n else 0.0,
        avg_interventions=round(sum(r.recovery_interventions for r in results) / n, 2) if n else 0.0,
        avg_noise_reduction_pct=round(sum(r.noise_reduction_pct for r in results) / n, 1) if n else 0.0,
        avg_tokens=round(sum(r.total_tokens for r in results) / n, 1) if n else 0.0,
        avg_cache_hit_rate=round(sum(r.cache_hit_rate for r in results) / n, 4) if n else 0.0,
        tasks=results,
    )


def print_ab_table(report: ABComparisonReport) -> None:
    print("\n================ Lab 03 A/B Benchmark Summary ================")
    header = f"{'Profile':<12} {'PassRate':<12} {'AvgTurns':<10} {'AvgErr':<8} {'Interv':<8} {'NoiseCut':<10} {'AvgTokens':<10}"
    print(header)
    print("-" * len(header))
    for name, s in report.profiles.items():
        print(
            f"{name:<12} {s.passed_tasks}/{s.total_tasks} ({s.pass_rate*100:4.0f}%)  "
            f"{s.avg_turns:<10.2f} {s.avg_tool_errors:<8.2f} {s.avg_interventions:<8.2f} "
            f"{s.avg_noise_reduction_pct:<9.1f}% {s.avg_tokens:<10.1f}"
        )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Lab 03: Controlled A/B ACI Benchmark")
    parser.add_argument(
        "--profile",
        choices=["naive", "poka_yoke", "both"],
        default="both",
        help="Which ACI profile(s) to evaluate.",
    )
    parser.add_argument("--task", type=str, default=None, help="Run only one task id.")
    parser.add_argument("--model", type=str, default=None, help="DeepSeek model name.")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=REPO_ROOT / "traces" / "lab03_ab",
        help="Output directory for traces and ab_comparison.json.",
    )
    parser.add_argument(
        "--dry-run-baseline",
        action="store_true",
        help="Verify all 3 noisy_repo tasks fail (0/3) and measure pytest noise distillation ratio (zero API cost).",
    )
    return parser.parse_args()


def main() -> None:
    if load_dotenv is not None:
        load_dotenv(REPO_ROOT / ".env")
    args = parse_args()

    tasks = load_tasks()
    if args.task:
        tasks = [t for t in tasks if t.id == args.task]
        if not tasks:
            raise SystemExit(f"Unknown task id: {args.task}")

    transport: DeepSeekTransport | None = None
    if not args.dry_run_baseline:
        api_key = os.getenv("DEEPSEEK_API_KEY")
        if not api_key or api_key.startswith("sk-your-"):
            raise SystemExit("Missing valid DEEPSEEK_API_KEY in .env.")
        model = args.model or os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
        base_url = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
        transport = DeepSeekTransport(api_key=api_key, model=model, base_url=base_url)

    selected: list[Literal["naive", "poka_yoke"]] = (
        ["poka_yoke"]
        if args.dry_run_baseline
        else (["naive", "poka_yoke"] if args.profile == "both" else [args.profile])
    )
    summaries: dict[str, ProfileSummary] = {}
    for prof in selected:
        summaries[prof] = evaluate_profile(
            profile=prof,
            tasks=tasks,
            transport=transport,
            out_dir=args.out_dir,
            dry_run_baseline=args.dry_run_baseline,
        )

    report = ABComparisonReport(
        timestamp_utc=utc_now_iso(),
        model="none (dry-run)" if args.dry_run_baseline else (transport.model if transport else "unknown"),
        profiles=summaries,
    )
    args.out_dir.mkdir(parents=True, exist_ok=True)
    out_file = args.out_dir / "ab_comparison.json"
    out_file.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    print_ab_table(report)
    print(f"\nReport saved to: {out_file}")


if __name__ == "__main__":
    main()
