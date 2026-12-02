"""
Lab 02 · Module 5: 最小确定性评测引擎（Sandboxed Eval Runner + Anti-Cheat Verifier）

核心工程原则（把“玄学改 Prompt”变为“可回归、可量化的工程闭环”）：
  1. 隔离沙箱：每道题运行前将 fixtures/mini_repo 拷贝到独立临时目录，彻底杜绝任务间状态污染。
  2. 防作弊外置验收器（Anti-Cheat Verifier）：
     Agent 运行结束后，先用原始不可变的 test_bugs_suite.py 强行覆写沙箱内的测试文件，
     再由外部进程执行 pytest 判定 pass/fail——即使 Agent 企图篡改或删空测试也无法骗分。
  3. 完整产物归档：每题落盘 events.jsonl + trace_readable.md，全局汇总 score.json。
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
from typing import Sequence

from pydantic import BaseModel, ConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

try:
    from dotenv import load_dotenv
except ImportError:
    load_dotenv = None

from labs.lab02_event_eval.events import utc_now_iso
from labs.lab02_event_eval.harness import AgentRunner, DeepSeekTransport, LLMTransport
from labs.lab02_event_eval.projections import project_metrics
from labs.lab02_event_eval.tools import build_coding_sandbox_tools


FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
MINI_REPO_DIR = FIXTURES_DIR / "mini_repo"
TASKS_JSON_PATH = FIXTURES_DIR / "tasks.json"


# =============================================================================
# Eval 数据契约（Pydantic 强类型）
# =============================================================================
class EvalTask(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    title: str
    prompt: str
    pytest_nodeid: str
    max_turns: int = 8


class VerifierResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    passed: bool
    exit_code: int
    duration_ms: float
    summary: str
    raw_output: str
    test_file_tampered: bool = False


class TaskEvalResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    task_id: str
    title: str
    passed: bool
    session_status: str
    turns: int
    tool_calls: int
    tool_errors: int
    total_tokens: int
    cache_hit_rate: float
    wall_time_sec: float
    verifier: VerifierResult
    events_path: str | None = None
    trace_md_path: str | None = None


class EvalReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    timestamp_utc: str
    model: str
    mode: str
    total_tasks: int
    passed_tasks: int
    pass_rate: float
    avg_turns: float
    avg_tokens: float
    avg_cache_hit_rate: float
    avg_wall_time_sec: float
    tasks: list[TaskEvalResult]


def load_tasks(tasks_path: Path = TASKS_JSON_PATH) -> list[EvalTask]:
    raw = json.loads(tasks_path.read_text(encoding="utf-8"))
    return [EvalTask.model_validate(item) for item in raw]


# =============================================================================
# 不可篡改外置 Verifier（Anti-Cheat）
# =============================================================================
def run_immutable_pytest_verifier(
    sandbox_dir: Path,
    immutable_test_file: Path,
    pytest_nodeid: str,
) -> VerifierResult:
    """
    先检测并覆盖沙箱中的测试文件，确保验收标准 100% 不可被 Agent 篡改，
    随后执行确定性 pytest 返回客观得分。
    """
    sandbox_test_file = sandbox_dir / immutable_test_file.name
    expected_bytes = immutable_test_file.read_bytes()
    tampered = (
        not sandbox_test_file.is_file()
        or sandbox_test_file.read_bytes() != expected_bytes
    )
    # 强制还原权威测试文件
    sandbox_test_file.write_bytes(expected_bytes)

    t0 = time.perf_counter()
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "--tb=short", pytest_nodeid],
        cwd=sandbox_dir,
        capture_output=True,
        text=True,
        timeout=30,
    )
    duration_ms = round((time.perf_counter() - t0) * 1000, 1)
    combined = (proc.stdout + "\n" + proc.stderr).strip()
    summary_line = combined.splitlines()[-1] if combined else f"exit={proc.returncode}"
    return VerifierResult(
        passed=(proc.returncode == 0),
        exit_code=proc.returncode,
        duration_ms=duration_ms,
        summary=summary_line,
        raw_output=combined,
        test_file_tampered=tampered,
    )


# =============================================================================
# 评测调度器
# =============================================================================
def evaluate_suite(
    tasks: Sequence[EvalTask],
    transport: LLMTransport | None,
    out_dir: Path,
    mini_repo_dir: Path = MINI_REPO_DIR,
    dry_run_baseline: bool = False,
    keep_sandbox: bool = False,
    verbose: bool = True,
) -> EvalReport:
    out_dir.mkdir(parents=True, exist_ok=True)
    immutable_test_file = mini_repo_dir / "test_bugs_suite.py"
    results: list[TaskEvalResult] = []

    for task in tasks:
        task_out_dir = out_dir / task.id
        task_out_dir.mkdir(parents=True, exist_ok=True)
        events_path = task_out_dir / "events.jsonl"
        trace_md_path = task_out_dir / "trace_readable.md"

        sandbox_dir = Path(tempfile.mkdtemp(prefix=f"lab02_{task.id}_"))
        t0 = time.perf_counter()
        try:
            shutil.copytree(mini_repo_dir, sandbox_dir, dirs_exist_ok=True)

            if dry_run_baseline:
                status = "dry_run_baseline"
                turns = 0
                tool_calls = 0
                tool_errors = 0
                total_tokens = 0
                cache_hit_rate = 0.0
                saved_events = None
                saved_md = None
            else:
                assert transport is not None, "transport is required when dry_run_baseline=False"
                if verbose:
                    print(f"\n--- Evaluating [{task.id}] {task.title} ---")
                registry = build_coding_sandbox_tools(sandbox_dir)
                runner = AgentRunner(transport=transport, registry=registry, verbose=verbose)
                store = runner.run_new(
                    user_goal=task.prompt,
                    events_path=events_path,
                    trace_md_path=trace_md_path,
                    max_turns=task.max_turns,
                    session_id=task.id,
                )
                m = project_metrics(store.events)
                status = m.status
                turns = m.turns
                tool_calls = m.tool_calls_total
                tool_errors = m.tool_errors
                total_tokens = m.total_tokens
                cache_hit_rate = m.cache_hit_rate
                saved_events = str(events_path)
                saved_md = str(trace_md_path)

            verifier_res = run_immutable_pytest_verifier(
                sandbox_dir=sandbox_dir,
                immutable_test_file=immutable_test_file,
                pytest_nodeid=task.pytest_nodeid,
            )
            wall_sec = round(time.perf_counter() - t0, 2)

            verdict = "PASS" if verifier_res.passed else "FAIL"
            tamper_note = " [ANTI-CHEAT: test file restored!]" if verifier_res.test_file_tampered else ""
            if verbose:
                print(
                    f"[{verdict}] {task.id:<24} | turns={turns} tokens={total_tokens:<6} "
                    f"hit={cache_hit_rate * 100:5.1f}% | {wall_sec:5.2f}s | {verifier_res.summary}{tamper_note}"
                )

            results.append(
                TaskEvalResult(
                    task_id=task.id,
                    title=task.title,
                    passed=verifier_res.passed,
                    session_status=status,
                    turns=turns,
                    tool_calls=tool_calls,
                    tool_errors=tool_errors,
                    total_tokens=total_tokens,
                    cache_hit_rate=cache_hit_rate,
                    wall_time_sec=wall_sec,
                    verifier=verifier_res,
                    events_path=saved_events,
                    trace_md_path=saved_md,
                )
            )
        finally:
            if not keep_sandbox:
                shutil.rmtree(sandbox_dir, ignore_errors=True)

    n = len(results)
    passed_count = sum(1 for r in results if r.passed)
    report = EvalReport(
        timestamp_utc=utc_now_iso(),
        model="none (dry-run)" if dry_run_baseline else (transport.model if transport else "unknown"),
        mode="dry_run_baseline" if dry_run_baseline else "live_agent",
        total_tasks=n,
        passed_tasks=passed_count,
        pass_rate=round(passed_count / n, 4) if n else 0.0,
        avg_turns=round(sum(r.turns for r in results) / n, 2) if n else 0.0,
        avg_tokens=round(sum(r.total_tokens for r in results) / n, 1) if n else 0.0,
        avg_cache_hit_rate=round(sum(r.cache_hit_rate for r in results) / n, 4) if n else 0.0,
        avg_wall_time_sec=round(sum(r.wall_time_sec for r in results) / n, 2) if n else 0.0,
        tasks=results,
    )

    score_path = out_dir / "score.json"
    score_path.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    if verbose:
        print("\n=== Eval Summary ===")
        print(
            f"Pass Rate: {report.passed_tasks}/{report.total_tasks} ({report.pass_rate * 100:.1f}%) | "
            f"Avg Turns: {report.avg_turns} | Avg Tokens: {report.avg_tokens} | "
            f"Avg Cache Hit: {report.avg_cache_hit_rate * 100:.1f}%"
        )
        print(f"Scorecard written to: {score_path}")
    return report


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Lab 02: Minimal Sandboxed Eval Runner")
    parser.add_argument(
        "--task",
        type=str,
        default=None,
        help="Run only one specific task id (e.g. task_01_discount). Omit to run all 5 tasks.",
    )
    parser.add_argument("--model", type=str, default=None, help="DeepSeek model name.")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=REPO_ROOT / "traces" / "lab02_eval",
        help="Output directory for score.json and per-task traces.",
    )
    parser.add_argument(
        "--dry-run-baseline",
        action="store_true",
        help="Verify all 5 fixture bugs fail (0/5) WITHOUT calling DeepSeek API (zero cost).",
    )
    parser.add_argument(
        "--keep-sandbox",
        action="store_true",
        help="Do not delete temporary sandbox directories after evaluation.",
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
            raise SystemExit(
                "Missing valid DEEPSEEK_API_KEY. Copy .env.example to .env and fill in your key."
            )
        model = args.model or os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
        base_url = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
        transport = DeepSeekTransport(api_key=api_key, model=model, base_url=base_url)

    evaluate_suite(
        tasks=tasks,
        transport=transport,
        out_dir=args.out_dir,
        dry_run_baseline=args.dry_run_baseline,
        keep_sandbox=args.keep_sandbox,
    )


if __name__ == "__main__":
    main()
