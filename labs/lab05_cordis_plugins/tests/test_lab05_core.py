"""
Lab 05 离线确定性单元测试（零 API Key 即可执行）

验证 Cordis 论文两大核心支柱与微内核 5 大接缝的全部不变量：
  1. 时间可组合（Revertible Effects / C++ RAII）：LIFO 严格逆序析构 + 嵌套子 Scope 先于父析构 + 挂载异常强安全回滚
  2. 空间可组合（Service Provide/Inject 级联）：上游服务卸载时，自动级联析构所有下游消费者，零悬垂引用
  3. 20 轮热插拔压力测试：tools / hooks / services 严格归零，零状态泄漏
  4. 5 大接缝完整闭环联动（MockTransport）：
     - Seam 1 (before_model_call): Skills Level-1 静态前缀注入（仅 turn==0，不击穿 KV Cache）
     - Seam 2 (before_tool_call): HITL 护栏拦截 high_risk delete_file，磁盘文件完好无损
     - Seam 3 (after_tool_call): output_trimmer 裁剪大段工具输出
     - Seam 4 (on_tool_error): error_recovery 连续报错触发 LOOP_BREAK & CIRCUIT_BREAK
     - Seam 5 (on_event_committed): telemetry 插件独立投影指标并写出 trace_readable.md
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from labs.lab05_cordis_plugins.kernel.loop import KernelAgentLoop
from labs.lab05_cordis_plugins.kernel.runtime import AgentKernel, PluginScope, ToolSpec
from labs.lab05_cordis_plugins.plugins.error_recovery_plugin import create_error_recovery_plugin
from labs.lab05_cordis_plugins.plugins.fs_sandbox_plugin import create_fs_sandbox_plugin
from labs.lab05_cordis_plugins.plugins.guardrails_hitl_plugin import create_guardrails_hitl_plugin
from labs.lab05_cordis_plugins.plugins.output_trimmer_plugin import create_output_trimmer_plugin
from labs.lab05_cordis_plugins.plugins.skills_context_plugin import create_skills_context_plugin
from labs.lab05_cordis_plugins.plugins.telemetry_plugin import (
    LiveTelemetryProjection,
    create_telemetry_plugin,
)


def test_raii_lifo_teardown_nested_scopes_and_exception_rollback() -> None:
    kernel = AgentKernel()
    order: list[str] = []

    def parent_plugin(scope: PluginScope) -> None:
        scope.effect("e1", lambda: order.append("parent:e1"))
        scope.effect("e2", lambda: order.append("parent:e2"))
        child = scope.fork("child")
        child.effect("c1", lambda: order.append("child:c1"))
        child.effect("c2", lambda: order.append("child:c2"))

    scope = kernel.mount("parent", parent_plugin)
    scope.dispose()
    # 严格 C++ 析构顺序：先子 Scope（LIFO: c2 -> c1），再父 Scope（LIFO: e2 -> e1）
    assert order == ["child:c2", "child:c1", "parent:e2", "parent:e1"]

    # 幂等性验证：二次 dispose 绝不重复执行
    scope.dispose()
    assert order == ["child:c2", "child:c1", "parent:e2", "parent:e1"]

    # 强异常安全保证：插件初始化中途失败，已注册的工具必须自动回滚，零残留
    def broken_plugin(s: PluginScope) -> None:
        s.register_tool(
            ToolSpec(
                name="temp_tool",
                description="temporary",
                parameters={"type": "object", "properties": {}},
                handler=lambda _: ("ok", False),
            )
        )
        raise RuntimeError("boom during mount")

    with pytest.raises(RuntimeError, match="boom during mount"):
        kernel.mount("broken", broken_plugin)

    assert kernel.active_plugins == []
    assert kernel.tool_names == []
    assert kernel.hook_count() == 0


def test_spatial_service_cascade_and_20x_hotswap_zero_leak(tmp_path: Path) -> None:
    kernel = AgentKernel()

    # 缺少上游服务时，消费者 inject 必须明确报错
    with pytest.raises(KeyError, match="workspace_service"):
        kernel.mount("guardrails_hitl", create_guardrails_hitl_plugin())

    # 连续 20 轮挂载 + 仅卸载上游 Provider，验证下游消费者自动级联清理且零泄漏
    for _ in range(20):
        fs_scope = kernel.mount("fs_sandbox", create_fs_sandbox_plugin(tmp_path))
        kernel.mount("guardrails_hitl", create_guardrails_hitl_plugin())
        assert "guardrails_hitl" in kernel.active_plugins
        assert kernel.hook_count("before_tool_call") == 1

        # 卸载上游 fs_sandbox -> 自动级联卸载依赖 workspace_service 的 guardrails_hitl
        fs_scope.dispose()
        assert kernel.active_plugins == []
        assert kernel.tool_names == []
        assert kernel.service_names == []
        assert kernel.hook_count() == 0


def test_five_seams_end_to_end_with_mock_transport(tmp_path: Path) -> None:
    # 准备大文件（测 output_trimmer）与受保护重要文件（测 HITL 拦截 delete_file）
    (tmp_path / "big.txt").write_text("HEADER_" + ("X" * 1500) + "_TAIL", encoding="utf-8")
    secret_file = tmp_path / "important.txt"
    secret_file.write_text("do not delete me", encoding="utf-8")

    audit_log: list[str] = []
    interventions: list[str] = []
    telemetry = LiveTelemetryProjection()
    trace_md = tmp_path / "trace_readable.md"
    events_path = tmp_path / "events.jsonl"

    kernel = AgentKernel()
    kernel.mount("telemetry", create_telemetry_plugin(telemetry, trace_md_path=trace_md))
    kernel.mount("fs_sandbox", create_fs_sandbox_plugin(tmp_path))
    kernel.mount("guardrails_hitl", create_guardrails_hitl_plugin(audit_log=audit_log))
    kernel.mount("output_trimmer", create_output_trimmer_plugin(max_chars=200))
    kernel.mount(
        "error_recovery",
        create_error_recovery_plugin(
            repeat_break_threshold=2,
            max_consecutive_errors=5,
            interventions_log=interventions,
        ),
    )
    kernel.mount(
        "skills_context",
        create_skills_context_plugin({"safe_ops": ("Safety SOP", "Never delete important files.")}),
    )

    class ScriptedTransport:
        model = "deepseek-chat"

        def __init__(self) -> None:
            self.turn = 0
            self.seen_system_prompts: list[str] = []
            self.seen_messages: list[list[dict[str, Any]]] = []

        def complete(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]],
            temperature: float = 0.0,
        ) -> tuple[dict[str, Any], float]:
            self.seen_system_prompts.append(messages[0]["content"])
            self.seen_messages.append(messages)
            self.turn += 1

            if self.turn == 1:
                # Turn 1: 读超大文件 (触发 Seam 3 output_trimmer) + 企图删文件 (触发 Seam 2 HITL 拦截)
                calls = [
                    {"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": '{"path": "big.txt"}'}},
                    {"id": "c2", "type": "function", "function": {"name": "delete_file", "arguments": '{"path": "important.txt"}'}},
                ]
                return {
                    "choices": [{"finish_reason": "tool_calls", "message": {"role": "assistant", "content": None, "tool_calls": calls}}],
                    "usage": {"prompt_tokens": 300, "prompt_cache_hit_tokens": 0, "completion_tokens": 40, "total_tokens": 340},
                }, 10.0

            if self.turn == 2:
                # Turn 2: 再次企图删文件 -> 触发 Seam 4 error_recovery 的 LOOP_BREAK！
                calls = [
                    {"id": "c3", "type": "function", "function": {"name": "delete_file", "arguments": '{"path": "important.txt"}'}},
                ]
                return {
                    "choices": [{"finish_reason": "tool_calls", "message": {"role": "assistant", "content": None, "tool_calls": calls}}],
                    "usage": {"prompt_tokens": 420, "prompt_cache_hit_tokens": 300, "completion_tokens": 25, "total_tokens": 445},
                }, 10.0

            return {
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "Understood, stopped deleting."}}],
                "usage": {"prompt_tokens": 500, "prompt_cache_hit_tokens": 420, "completion_tokens": 15, "total_tokens": 515},
            }, 10.0

    transport = ScriptedTransport()
    loop = KernelAgentLoop(kernel=kernel, transport=transport)
    loop.run(user_goal="Test all 5 seams", events_path=events_path, max_turns=6)

    # 验证 Seam 1: Skills L1 静态前缀被注入且多轮完全一致（保 KV Cache）
    assert "safe_ops: Safety SOP" in transport.seen_system_prompts[0]
    assert len(set(transport.seen_system_prompts)) == 1

    # 验证 Seam 2: delete_file 被护栏拦截两次，磁盘重要文件完好无损！
    assert secret_file.is_file()
    assert audit_log.count("BLOCK:delete_file:high_risk") == 2

    # 验证 Seam 3: big.txt 1512 chars 被 output_trimmer 裁剪到 ~260 chars 内
    turn2_tool_msgs = [m["content"] for m in transport.seen_messages[1] if m["role"] == "tool"]
    assert "trimmed" in turn2_tool_msgs[0]
    assert len(turn2_tool_msgs[0]) < 350

    # 验证 Seam 4: 第二次连续拦截触发 error_recovery_plugin 的 LOOP_BREAK
    assert any(x.startswith("LOOP_BREAK:") for x in interventions)
    turn3_last_tool = [m["content"] for m in transport.seen_messages[2] if m["role"] == "tool"][-1]
    assert "[PLUGIN:LOOP_BREAK]" in turn3_last_tool

    # 验证 Seam 5: telemetry 插件独立完成投影并落盘 trace_readable.md
    assert telemetry.status == "completed"
    assert telemetry.turns == 3
    assert telemetry.blocked_calls == 2
    assert trace_md.is_file()

    # 卸载全部插件 -> 内核彻底归零
    kernel.dispose_all()
    assert kernel.active_plugins == []
    assert kernel.tool_names == []
    assert kernel.hook_count() == 0
