"""
Lab 06 离线端到端确定性单元测试（零 API Key 即可执行）

覆盖全部三大收官支柱：
  1. 真实拉起 mcp_server.py 子进程，验证 JSON-RPC 2.0 握手 + Tools / Resources / Prompts 三原语
     + 挂载到 Lab 05 AgentKernel + RAII dispose() 自动关闭子进程零残留！
  2. Sub-agent 上下文隔离插件端到端联调（使用真实 MCP 子进程工具 + 脚本化 MockTransport）：
     验证子智能体读取全部 3 份高噪音日志并算准 SLA (98.16%)，主上下文仅收到精炼摘要，噪声屏蔽率 > 75% 且子内核彻底释放！
  3. HarnessDev K=3 去噪门禁：验证 pass@k vs pass^k、不足 K 次拦截、单桶退化拦截、Token 超预算拦截、合规晋级以及 K=3 压制误晋级率！
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from labs.lab05_cordis_plugins.kernel.loop import KernelAgentLoop
from labs.lab05_cordis_plugins.kernel.runtime import AgentKernel
from labs.lab06_mcp_subagent.demo_runner import KB_DIR, MCP_SERVER_SCRIPT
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


def test_real_stdio_mcp_three_primitives_and_raii_cleanup() -> None:
    kernel = AgentKernel()
    cmd = [sys.executable, str(MCP_SERVER_SCRIPT), "--kb-dir", str(KB_DIR)]
    scope = kernel.mount("mcp_kb", create_mcp_bridge_plugin("kb", command=cmd))
    client = kernel._services["mcp_client:kb"][1]

    assert client.is_running is True
    assert client.server_info["name"] == "learn-harness-demo-mcp"

    # 1. Tools 原语动态发现与调用
    assert "mcp__kb__search_docs" in kernel.tool_names
    assert "mcp__kb__read_doc" in kernel.tool_names
    assert "mcp__kb__calc_sla" in kernel.tool_names
    assert "mcp__kb__read_resource" in kernel.tool_names

    out_search, is_err, _ = kernel.dispatch_tool("mcp__kb__search_docs", json.dumps({"query": "DB_POOL_EXHAUSTED_503"}))
    assert is_err is False
    assert "incident_03_db_pool.txt" in out_search

    out_sla, is_err, _ = kernel.dispatch_tool("mcp__kb__calc_sla", json.dumps({"error_count": 184, "total_requests": 10000}))
    assert is_err is False
    parsed_sla = json.loads(out_sla)
    assert parsed_sla["availability_pct"] == 98.16
    assert parsed_sla["breached_99_9_sla"] is True

    # 2. Resources 原语
    res_out, is_err, _ = kernel.dispatch_tool("mcp__kb__read_resource", json.dumps({"uri": "memo://kb/runbook.md"}))
    assert is_err is False
    assert "Studio Incident Triage Runbook" in res_out

    # 3. Prompts 原语
    prompts = client.list_prompts()
    assert prompts[0]["name"] == "incident_triage"
    prompt_body = client.get_prompt("incident_triage", {"service": "order-db-pool"})
    assert "order-db-pool" in prompt_body["messages"][0]["content"]["text"]

    # 4. Cordis RAII 卸载：工具清空 + 子进程彻底关闭无孤儿！
    scope.dispose()
    assert client.is_running is False
    assert kernel.tool_names == []
    assert kernel.service_names == []
    assert kernel.active_plugins == []


def test_subagent_isolates_noisy_mcp_logs_from_parent(tmp_path: Path) -> None:
    mcp_cmd = [sys.executable, str(MCP_SERVER_SCRIPT), "--kb-dir", str(KB_DIR)]
    tracker = SubagentTracker()

    class ChildMockTransport:
        model = "deepseek-chat-mini"

        def __init__(self) -> None:
            self.step = 0

        def complete(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]],
            temperature: float = 0.0,
        ) -> tuple[dict[str, Any], float]:
            # 安全最小权限校验：子 Agent 绝不能拥有 spawn_subagent（防递归）或写/删工具
            tool_names = {t["function"]["name"] for t in tools}
            assert "spawn_subagent" not in tool_names
            assert "mcp__kb__read_doc" in tool_names
            self.step += 1

            if self.step == 1:
                # 子 Agent 读完 3 份高噪音日志 + 调 calc_sla（吞下全部原始噪音）
                calls = [
                    {"id": "sub_c1", "type": "function", "function": {"name": "mcp__kb__read_doc", "arguments": '{"filename": "incident_01_auth_log.txt"}'}},
                    {"id": "sub_c2", "type": "function", "function": {"name": "mcp__kb__read_doc", "arguments": '{"filename": "incident_02_cache_log.txt"}'}},
                    {"id": "sub_c3", "type": "function", "function": {"name": "mcp__kb__read_doc", "arguments": '{"filename": "incident_03_db_pool.txt"}'}},
                    {"id": "sub_c4", "type": "function", "function": {"name": "mcp__kb__calc_sla", "arguments": '{"error_count": 184, "total_requests": 10000}'}},
                ]
                return {
                    "choices": [{"finish_reason": "tool_calls", "message": {"role": "assistant", "content": None, "tool_calls": calls}}],
                    "usage": {"prompt_tokens": 300, "completion_tokens": 80, "total_tokens": 380},
                }, 8.0

            return {
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": "Root cause: DB_POOL_EXHAUSTED_503 in incident_03_db_pool.txt (47 leaked conns); SLA=98.16% (<99.9%).",
                        },
                    }
                ],
                "usage": {"prompt_tokens": 950, "completion_tokens": 35, "total_tokens": 985},
            }, 8.0

    class ParentMockTransport:
        model = "deepseek-reasoner"

        def __init__(self) -> None:
            self.step = 0
            self.parent_received_msgs: list[list[dict[str, Any]]] = []

        def complete(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]],
            temperature: float = 0.0,
        ) -> tuple[dict[str, Any], float]:
            self.parent_received_msgs.append(messages)
            self.step += 1
            if self.step == 1:
                return {
                    "choices": [
                        {
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "reasoning_content": "Delegate noisy log triage to isolated sub-agent.",
                                "tool_calls": [
                                    {
                                        "id": "p_c1",
                                        "type": "function",
                                        "function": {
                                            "name": "spawn_subagent",
                                            "arguments": json.dumps({"objective": "Find root cause and exact SLA across all incident logs."}),
                                        },
                                    }
                                ],
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 200, "completion_tokens": 40, "total_tokens": 240},
                }, 10.0

            return {
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "Postmortem ready: DB_POOL_EXHAUSTED_503, SLA 98.16%."}}],
                "usage": {"prompt_tokens": 320, "completion_tokens": 25, "total_tokens": 345},
            }, 10.0

    parent_kernel = AgentKernel()
    parent_kernel.mount(
        "subagent",
        create_subagent_isolation_plugin(
            child_transport_factory=ChildMockTransport,
            child_plugins_installer=lambda ck: ck.mount("mcp_kb", create_mcp_bridge_plugin("kb", command=mcp_cmd)),
            tracker=tracker,
            trace_root=tmp_path,
        ),
    )

    try:
        parent_transport = ParentMockTransport()
        loop = KernelAgentLoop(kernel=parent_kernel, transport=parent_transport)
        loop.run(user_goal="Investigate 503 outage", events_path=tmp_path / "parent.jsonl", max_turns=4)
    finally:
        parent_kernel.dispose_all()

    assert len(tracker.runs) == 1
    run_rec = tracker.runs[0]
    assert run_rec.child_status == "completed"
    assert run_rec.child_tool_calls == 4
    # 验证噪音隔离效果：子 Agent 内部读了 ~2500+ 字符原始心跳日志，父上下文只收 ~100 字符精炼结论（屏蔽 > 90%！）
    assert run_rec.noise_shielded_pct >= 85.0
    # 确认父上下文完全不含 [HEARTBEAT] 噪声行，只含精炼根因与 SLA！
    parent_tool_text = [m["content"] for m in parent_transport.parent_received_msgs[1] if m["role"] == "tool"][0]
    assert "[HEARTBEAT]" not in parent_tool_text
    assert "DB_POOL_EXHAUSTED_503" in parent_tool_text
    assert "98.16%" in parent_tool_text
    assert (tmp_path / "sub_01_events.jsonl").is_file()


def test_harnessdev_k3_denoised_promotion_gate() -> None:
    cfg = GateConfig(min_trials_k=3, min_score_delta=0.03, max_bucket_regression=0.0, max_token_cost_ratio=1.25)

    # pass@k vs pass^k 验证：3 次里通过 2 次 -> pass@3=True, pass^3=False
    t_flaky = aggregate_task_trials(
        "flaky",
        "mcp_protocol",
        [
            TrialOutcome(trial_idx=0, passed=True, score=1.0, tokens=2000),
            TrialOutcome(trial_idx=1, passed=True, score=1.0, tokens=2000),
            TrialOutcome(trial_idx=2, passed=False, score=0.0, tokens=2000),
        ],
    )
    assert t_flaky.pass_at_k is True
    assert t_flaky.pass_pow_k is False
    assert t_flaky.std_score > 0.4

    baseline = summarize_suite(
        "base",
        [
            aggregate_task_trials("t1", "mcp_protocol", [TrialOutcome(trial_idx=i, passed=(i < 2), score=1.0 if i < 2 else 0.0, tokens=3000) for i in range(3)]),
            aggregate_task_trials("t2", "log_forensics", [TrialOutcome(trial_idx=i, passed=(i < 2), score=1.0 if i < 2 else 0.0, tokens=3000) for i in range(3)]),
        ],
        cfg.bucket_weights,
    )

    # Case 1: K=1 试验次数不足 -> 必须拒绝
    cand_k1 = summarize_suite(
        "cand_k1",
        [
            aggregate_task_trials("t1", "mcp_protocol", [TrialOutcome(trial_idx=0, passed=True, score=1.0, tokens=3000)]),
            aggregate_task_trials("t2", "log_forensics", [TrialOutcome(trial_idx=0, passed=True, score=1.0, tokens=3000)]),
        ],
        cfg.bucket_weights,
    )
    d_k1 = evaluate_promotion_gate(baseline, cand_k1, cfg)
    assert d_k1.decision == "REJECT"
    assert any("INSUFFICIENT_TRIALS" in r for r in d_k1.reasons)

    # Case 2: 单桶退化（偏科过拟合） -> 必须拒绝
    cand_skewed = summarize_suite(
        "cand_skewed",
        [
            aggregate_task_trials("t1", "mcp_protocol", [TrialOutcome(trial_idx=i, passed=(i == 0), score=1.0 if i == 0 else 0.0, tokens=3000) for i in range(3)]),
            aggregate_task_trials("t2", "log_forensics", [TrialOutcome(trial_idx=i, passed=True, score=1.0, tokens=3000) for i in range(3)]),
        ],
        cfg.bucket_weights,
    )
    d_skew = evaluate_promotion_gate(baseline, cand_skewed, cfg)
    assert d_skew.decision == "REJECT"
    assert any("BUCKET_REGRESSION" in r for r in d_skew.reasons)

    # Case 3: Token 暴涨 1.6x 超红线 -> 必须拒绝
    cand_expensive = summarize_suite(
        "cand_expensive",
        [
            aggregate_task_trials("t1", "mcp_protocol", [TrialOutcome(trial_idx=i, passed=True, score=1.0, tokens=4800) for i in range(3)]),
            aggregate_task_trials("t2", "log_forensics", [TrialOutcome(trial_idx=i, passed=True, score=1.0, tokens=4800) for i in range(3)]),
        ],
        cfg.bucket_weights,
    )
    d_exp = evaluate_promotion_gate(baseline, cand_expensive, cfg)
    assert d_exp.decision == "REJECT"
    assert any("TOKEN_BUDGET_EXCEEDED" in r for r in d_exp.reasons)

    # Case 4: K=3 均衡提升且省 Token -> 晋级 PROMOTE！
    cand_ok = summarize_suite(
        "cand_ok",
        [
            aggregate_task_trials("t1", "mcp_protocol", [TrialOutcome(trial_idx=i, passed=True, score=1.0, tokens=2800) for i in range(3)]),
            aggregate_task_trials("t2", "log_forensics", [TrialOutcome(trial_idx=i, passed=True, score=1.0, tokens=2700) for i in range(3)]),
        ],
        cfg.bucket_weights,
    )
    d_ok = evaluate_promotion_gate(baseline, cand_ok, cfg)
    assert d_ok.decision == "PROMOTE"
    assert d_ok.weighted_delta > 0.30

    # 蒙特卡洛验证：K=3 的误晋级率显著低于 K=1
    sim = simulate_single_vs_k3_false_positive(num_experiments=400, num_tasks=8, true_pass_prob=0.70, min_delta=0.05)
    assert sim["k3_false_positive_rate_pct"] < sim["k1_false_positive_rate_pct"]
