"""
Lab 02 离线确定性单元测试（零 API Key 即可执行）

验证全部核心工程不变量：
  1. EventStore 只增不减 + 单调序列校验 + JSONL 往返重建
  2. project_to_messages 确定性投影 + reasoning_content 无损保留 + 时间旅行切片
  3. 崩溃恢复：在 LlmResponseEvent(tool_calls) 后、工具执行前崩溃 -> --resume 补齐缺失工具而不触发 HTTP 400
  4. EvalRunner 零成本基线校验（5 道 Bug 初始 0/5）+ Anti-Cheat 防止篡改测试文件骗分
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from labs.lab02_event_eval.eval_runner import (
    MINI_REPO_DIR,
    evaluate_suite,
    load_tasks,
    run_immutable_pytest_verifier,
)
from labs.lab02_event_eval.events import (
    EventStore,
    LlmResponseEvent,
    SessionStartEvent,
    TokenUsage,
    ToolCallRecord,
    ToolResultEvent,
)
from labs.lab02_event_eval.harness import AgentRunner, SimulatedCrashError
from labs.lab02_event_eval.projections import (
    find_pending_tool_calls,
    project_metrics,
    project_to_messages,
    render_trace_md,
)
from labs.lab02_event_eval.tools import build_coding_sandbox_tools


class ScriptedMockTransport:
    """确定性脚本化 Mock LLM，按序返回预设响应并记录收到的每次 messages[]。"""

    def __init__(self, responses: list[dict[str, Any]], model: str = "deepseek-reasoner") -> None:
        self.model = model
        self._responses = list(responses)
        self.seen_messages: list[list[dict[str, Any]]] = []

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        temperature: float = 0.0,
    ) -> tuple[dict[str, Any], float]:
        # 校验严格的 tool_calls <-> role='tool' 1:1 配对不变量（模拟 DeepSeek 400 校验）
        for idx, msg in enumerate(messages):
            if msg["role"] == "assistant" and msg.get("tool_calls"):
                if "reasoner" in self.model and "reasoning_content" not in msg:
                    raise RuntimeError("Mock HTTP 400: missing reasoning_content in tool loop")
                expected_ids = [tc["id"] for tc in msg["tool_calls"]]
                actual_ids = [
                    m["tool_call_id"]
                    for m in messages[idx + 1 : idx + 1 + len(expected_ids)]
                    if m["role"] == "tool"
                ]
                if actual_ids != expected_ids:
                    raise RuntimeError(
                        f"Mock HTTP 400: unpaired tool_call_ids expected={expected_ids} actual={actual_ids}"
                    )

        self.seen_messages.append(json.loads(json.dumps(messages)))
        if not self._responses:
            raise AssertionError("ScriptedMockTransport ran out of scripted responses")
        return self._responses.pop(0), 12.5


def test_event_store_roundtrip_and_time_travel_projection(tmp_path: Path) -> None:
    events_path = tmp_path / "events.jsonl"
    store = EventStore(path=events_path, overwrite=True)

    store.append(
        SessionStartEvent(
            seq=0,
            session_id="s1",
            model="deepseek-reasoner",
            system_prompt="SYS",
            user_goal="Fix bug",
        )
    )
    store.append(
        LlmResponseEvent(
            seq=1,
            turn=1,
            finish_reason="tool_calls",
            content="",
            reasoning_content="Let me list the files first.",
            tool_calls=(ToolCallRecord(id="call_1", name="list_dir", arguments_raw='{"path": "."}'),),
            usage=TokenUsage(
                prompt_tokens=200,
                prompt_cache_hit_tokens=0,
                prompt_cache_miss_tokens=200,
                completion_tokens=40,
                total_tokens=240,
            ),
            latency_ms=100.0,
        )
    )
    store.append(
        ToolResultEvent(
            seq=2,
            turn=1,
            tool_call_id="call_1",
            tool_name="list_dir",
            arguments_raw='{"path": "."}',
            output="[FILE] bugs_suite.py",
            is_error=False,
            duration_ms=2.0,
        )
    )

    # 验证单调递增 seq 保护
    with pytest.raises(ValueError):
        store.append(
            ToolResultEvent(
                seq=99,
                turn=1,
                tool_call_id="call_x",
                tool_name="list_dir",
                arguments_raw="{}",
                output="",
            )
        )

    # JSONL 落盘后完整重建
    reloaded = EventStore.load(events_path)
    assert reloaded.events == store.events

    # 时间旅行切片：seq=0 只有 system + user
    msgs_at_0 = project_to_messages(reloaded.events[:1])
    assert [m["role"] for m in msgs_at_0] == ["system", "user"]

    # 完整投影：保留 reasoning_content 与 tool_calls 配对
    msgs_full = project_to_messages(reloaded.events)
    assert [m["role"] for m in msgs_full] == ["system", "user", "assistant", "tool"]
    assert msgs_full[2]["reasoning_content"] == "Let me list the files first."
    assert msgs_full[3]["tool_call_id"] == "call_1"

    # Markdown 投影与 Metrics 投影
    md = render_trace_md(reloaded.events)
    assert "Reasoning Content (Thinking)" in md
    assert "list_dir" in md
    metrics = project_metrics(reloaded.events)
    assert metrics.turns == 1
    assert metrics.tool_calls_total == 1
    assert metrics.total_tokens == 240


def test_crash_before_tool_and_clean_resume(tmp_path: Path) -> None:
    """
    核心崩溃恢复验证：
    模拟 Turn 1 提交 LlmResponseEvent(tool_calls=[call_1]) 后、执行工具前进程崩溃；
    --resume 重载 events.jsonl 后必须先补齐 ToolResultEvent(call_1)，再安全发起 Turn 2。
    """
    sandbox = tmp_path / "workspace"
    sandbox.mkdir()
    (sandbox / "hello.txt").write_text("hello harness\n", encoding="utf-8")

    events_path = tmp_path / "session" / "events.jsonl"
    trace_md = tmp_path / "session" / "trace_readable.md"
    registry = build_coding_sandbox_tools(sandbox)

    turn1_resp = {
        "choices": [
            {
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": None,
                    "reasoning_content": "Need to read hello.txt",
                    "tool_calls": [
                        {
                            "id": "call_read_1",
                            "type": "function",
                            "function": {
                                "name": "read_file",
                                "arguments": '{"path": "hello.txt"}',
                            },
                        }
                    ],
                },
            }
        ],
        "usage": {
            "prompt_tokens": 150,
            "prompt_cache_hit_tokens": 0,
            "prompt_cache_miss_tokens": 150,
            "completion_tokens": 30,
            "total_tokens": 180,
        },
    }
    turn2_resp = {
        "choices": [
            {
                "finish_reason": "stop",
                "message": {
                    "role": "assistant",
                    "content": "File contains: hello harness",
                    "reasoning_content": "Got the file content.",
                },
            }
        ],
        "usage": {
            "prompt_tokens": 210,
            "prompt_cache_hit_tokens": 150,
            "prompt_cache_miss_tokens": 60,
            "completion_tokens": 20,
            "total_tokens": 230,
        },
    }

    # 第一次运行：故意在提交 LlmResponseEvent 后、执行工具前崩溃
    transport_1 = ScriptedMockTransport([turn1_resp], model="deepseek-reasoner")
    runner_1 = AgentRunner(transport=transport_1, registry=registry, verbose=False)
    with pytest.raises(SimulatedCrashError):
        runner_1.run_new(
            user_goal="Read hello.txt",
            events_path=events_path,
            trace_md_path=trace_md,
            demo_crash_after_turn=1,
            demo_crash_before_tool=True,
        )

    # 验证崩溃现场：events.jsonl 里确实存在 1 个未完成的 pending tool_call
    partial = EventStore.load(events_path)
    pending_turn, pending_calls = find_pending_tool_calls(partial.events)
    assert pending_turn == 1
    assert [tc.id for tc in pending_calls] == ["call_read_1"]

    # 第二次运行（新进程 --resume）：自动补齐 tool_result 后无缝进入 Turn 2，且不触发 Mock HTTP 400
    transport_2 = ScriptedMockTransport([turn2_resp], model="deepseek-reasoner")
    runner_2 = AgentRunner(transport=transport_2, registry=registry, verbose=False)
    resumed = runner_2.resume(events_path=events_path, trace_md_path=trace_md, max_turns=5)

    metrics = project_metrics(resumed.events)
    assert metrics.status == "completed"
    assert metrics.turns == 2
    assert metrics.tool_calls_total == 1
    assert metrics.cache_hit_tokens == 150
    assert trace_md.is_file()
    assert "File contains: hello harness" in trace_md.read_text(encoding="utf-8")


def test_eval_dry_run_baseline_and_anti_cheat_verifier(tmp_path: Path) -> None:
    tasks = load_tasks()
    assert len(tasks) == 5

    # 1. 基线干跑：未修复代码必须 0/5 全部判负，证明考题有效
    report = evaluate_suite(
        tasks=tasks,
        transport=None,
        out_dir=tmp_path / "eval_out",
        dry_run_baseline=True,
        verbose=False,
    )
    assert report.total_tasks == 5
    assert report.passed_tasks == 0
    assert report.pass_rate == 0.0
    assert (tmp_path / "eval_out" / "score.json").is_file()

    # 2. Anti-Cheat 验证：即使 Agent 把沙箱里的测试文件改成永远 pass，外置 Verifier 也会覆盖还原并判负
    sandbox = tmp_path / "tamper_sandbox"
    sandbox.mkdir()
    (sandbox / "bugs_suite.py").write_bytes((MINI_REPO_DIR / "bugs_suite.py").read_bytes())
    (sandbox / "test_bugs_suite.py").write_text("def test_tiered_discount(): assert True\n", encoding="utf-8")

    verdict = run_immutable_pytest_verifier(
        sandbox_dir=sandbox,
        immutable_test_file=MINI_REPO_DIR / "test_bugs_suite.py",
        pytest_nodeid="test_bugs_suite.py::test_tiered_discount",
    )
    assert verdict.test_file_tampered is True
    assert verdict.passed is False
