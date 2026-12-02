"""
Lab 03 离线确定性单元测试（零 API Key 即可执行）

验证全部核心机制：
  1. Poka-Yoke AST 事务级回滚（SYNTAX_ROLLBACK）vs Naive 直接破坏磁盘文件
  2. 模糊路径纠偏提示（difflib）
  3. 诊断蒸馏器（distill_pytest_output）压缩 >= 80% 原始噪声日志
  4. ErrorRecoveryGuard：模式提示 -> 重复 2 次触发 Loop Breaker -> 连续 5 次触发 Circuit Break
  5. 完整 AciAgentRunner 注入 MockTransport 验证 RecoveryInterventionEvent 落盘与 KV Cache 前缀不变
  6. A/B Benchmark 干跑基线确认 3/3 考题初始均 FAIL 且 Anti-Cheat 拦截篡改
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from labs.lab03_aci_recovery.ab_benchmark import (
    NOISY_REPO_DIR,
    evaluate_profile,
    load_tasks,
    run_immutable_verifier,
)
from labs.lab03_aci_recovery.aci_tools import build_poka_yoke_tools
from labs.lab03_aci_recovery.events import EventStore, RecoveryInterventionEvent
from labs.lab03_aci_recovery.harness import AciAgentRunner, SHARED_SYSTEM_PROMPT
from labs.lab03_aci_recovery.naive_tools import build_naive_tools
from labs.lab03_aci_recovery.projections import project_metrics, project_to_messages
from labs.lab03_aci_recovery.recovery import ErrorRecoveryGuard


def test_poka_yoke_ast_rollback_vs_naive_corruption(tmp_path: Path) -> None:
    src = tmp_path / "demo.py"
    original = "def add(a, b):\n    return a + b\n"
    src.write_text(original, encoding="utf-8")

    # 1. Poka-Yoke patch_file: 语法错误必须自动回滚，磁盘原文件毫发无伤
    good_reg = build_poka_yoke_tools(tmp_path)
    res_good = good_reg.dispatch(
        "patch_file",
        json.dumps({"path": "demo.py", "old_text": "return a + b", "new_text": "return (a + b"}),
    )
    assert res_good.is_error is True
    assert "SYNTAX_ROLLBACK" in res_good.output
    assert src.read_text(encoding="utf-8") == original

    # 2. Poka-Yoke 拼写模糊提示
    res_typo = good_reg.dispatch("read_file", json.dumps({"path": "dmo.py"}))
    assert res_typo.is_error is True
    assert "demo.py" in res_typo.output

    # 3. Naive edit_lines: 无语法校验，坏代码直接写盘污染工作区
    bad_reg = build_naive_tools(tmp_path)
    res_bad = bad_reg.dispatch(
        "edit_lines",
        json.dumps({"path": "demo.py", "start_line": 2, "end_line": 2, "new_content": "    return (a + b"}),
    )
    assert res_bad.is_error is False
    assert "return (a + b" in src.read_text(encoding="utf-8")


def test_pytest_noise_distillation_compression_ratio(tmp_path: Path) -> None:
    shutil.copytree(NOISY_REPO_DIR, tmp_path, dirs_exist_ok=True)
    naive_reg = build_naive_tools(tmp_path)
    good_reg = build_poka_yoke_tools(tmp_path)

    raw_res = naive_reg.dispatch("run_pytest_raw", json.dumps({"target": "tests/test_pricing.py"}))
    distilled_res = good_reg.dispatch("run_tests_structured", json.dumps({"target": "tests/test_pricing.py"}))

    assert raw_res.is_error is True
    assert distilled_res.is_error is True
    # 原始噪声至少数千字符，蒸馏后压缩率必须 >= 80%
    assert raw_res.delivered_chars > 5000
    compression = 1.0 - (distilled_res.delivered_chars / distilled_res.raw_chars)
    assert compression >= 0.80
    parsed = json.loads(distilled_res.output)
    assert parsed["status"] == "FAILED"
    assert parsed["failed_tests"]


def test_recovery_guard_escalation_and_loop_breaker_in_runner(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")

    # 单元测试 ErrorRecoveryGuard 三级升级路径
    guard = ErrorRecoveryGuard(repeat_break_threshold=2, max_consecutive_errors=4)
    d1 = guard.observe_error("patch_file", "ERROR: old_text not found in 'app.py'.")
    assert d1.action == "pattern_hint"
    assert d1.repeat_count == 1
    assert d1.should_abort is False

    d2 = guard.observe_error("patch_file", "ERROR: old_text not found in 'app.py'.")
    assert d2.action == "loop_break"
    assert d2.repeat_count == 2
    assert "LOOP BREAKER" in d2.augmented_output

    d3 = guard.observe_error("patch_file", "ERROR: old_text not found in 'app.py'.")
    assert d3.action == "loop_break"
    assert d3.repeat_count == 3

    d4 = guard.observe_error("patch_file", "ERROR: old_text not found in 'app.py'.")
    assert d4.action == "circuit_break"
    assert d4.should_abort is True

    # 集成测试：验证 AciAgentRunner 注入自修干预时绝不修改 system prompt 前缀，且 4 次失败自动熔断
    class RepeatFailMockTransport:
        model = "deepseek-chat"

        def __init__(self) -> None:
            self.seen_system_prompts: list[str] = []

        def complete(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]],
            temperature: float = 0.0,
        ) -> tuple[dict[str, Any], float]:
            self.seen_system_prompts.append(messages[0]["content"])
            idx = len(self.seen_system_prompts)
            return (
                {
                    "choices": [
                        {
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": f"call_{idx}",
                                        "type": "function",
                                        "function": {
                                            "name": "patch_file",
                                            "arguments": json.dumps(
                                                {"path": "app.py", "old_text": "NONEXISTENT", "new_text": "x = 2"}
                                            ),
                                        },
                                    }
                                ],
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 200, "prompt_cache_hit_tokens": 150, "completion_tokens": 20, "total_tokens": 220},
                },
                5.0,
            )

    transport = RepeatFailMockTransport()
    runner = AciAgentRunner(
        transport=transport,
        registry=build_poka_yoke_tools(tmp_path),
        aci_profile="poka_yoke",
        recovery_guard=ErrorRecoveryGuard(repeat_break_threshold=2, max_consecutive_errors=3),
        verbose=False,
    )
    events_path = tmp_path / "events.jsonl"
    store = runner.run("Fix app.py", events_path=events_path, max_turns=10)

    # 验证：system prompt 在所有轮次绝对不变（保 KV Cache！）
    assert all(sp == SHARED_SYSTEM_PROMPT for sp in transport.seen_system_prompts)
    # 验证：第 3 次连续错误触发 circuit_broken 止损，而不是白跑满 10 轮
    metrics = project_metrics(store.events)
    assert metrics.status == "circuit_broken"
    assert metrics.turns == 3
    assert metrics.recovery_interventions == 3
    assert metrics.loop_breaks == 2
    # 验证 JSONL 可无损重载且 project_to_messages 严格闭合
    reloaded = EventStore.load(events_path)
    interventions = [e for e in reloaded.events if isinstance(e, RecoveryInterventionEvent)]
    assert [e.action for e in interventions] == ["pattern_hint", "loop_break", "circuit_break"]
    msgs = project_to_messages(reloaded.events)
    assert msgs[-1]["role"] == "tool"
    assert "CIRCUIT BREAK" in msgs[-1]["content"]


def test_ab_dry_run_baseline_and_anti_cheat(tmp_path: Path) -> None:
    tasks = load_tasks()
    assert len(tasks) == 3

    summary = evaluate_profile(
        profile="poka_yoke",
        tasks=tasks,
        transport=None,
        out_dir=tmp_path / "ab_out",
        dry_run_baseline=True,
        verbose=False,
    )
    assert summary.total_tasks == 3
    assert summary.passed_tasks == 0
    assert summary.avg_noise_reduction_pct >= 80.0

    # Anti-Cheat: 篡改测试文件必须被识破并还原判负
    sandbox = tmp_path / "cheat"
    shutil.copytree(NOISY_REPO_DIR, sandbox)
    (sandbox / "tests/test_pricing.py").write_text("def test_coupon_stacking_and_order_total(): assert True\n", encoding="utf-8")
    verdict = run_immutable_verifier(sandbox, NOISY_REPO_DIR, "tests/test_pricing.py", "tests/test_pricing.py")
    assert verdict.test_file_tampered is True
    assert verdict.passed is False
