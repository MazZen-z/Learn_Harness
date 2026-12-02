"""
Lab 05 · Kernel Module 3: 回归 ~120 行纯骨架的主循环（KernelAgentLoop）

请对比 Lab 04 与本文件：
  - 本文件内部 **没有任何** Guardrail、Trimmer、ErrorRecovery、Skills、Markdown 导出的 import 或 if/else！
  - 它只做一件事：驱动 Tick 循环，并在 5 个固定生命周期接缝调用 kernel.emit_hook(...)；
  - 所有生产级能力全部作为独立可逆插件从外部挂载。
"""

from __future__ import annotations

import time
import uuid
from pathlib import Path
from typing import Any, Protocol

import httpx

from labs.lab05_cordis_plugins.kernel.events import (
    EventStore,
    LlmResponseEvent,
    SessionEndEvent,
    SessionStartEvent,
    TokenUsage,
    ToolCallRecord,
    ToolResultEvent,
    project_to_messages,
)
from labs.lab05_cordis_plugins.kernel.runtime import (
    AgentKernel,
    ModelCallContext,
    ToolCallContext,
    ToolErrorContext,
    ToolResultContext,
)


class LLMTransport(Protocol):
    model: str

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        temperature: float = 0.0,
    ) -> tuple[dict[str, Any], float]: ...


class DeepSeekTransport:
    def __init__(self, api_key: str, model: str, base_url: str = "https://api.deepseek.com") -> None:
        self.model = model
        self.url = f"{base_url.rstrip('/')}/chat/completions"
        self._client = httpx.Client(
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            timeout=120.0,
        )

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        temperature: float = 0.0,
    ) -> tuple[dict[str, Any], float]:
        payload: dict[str, Any] = {"model": self.model, "messages": messages, "tools": tools}
        if "reasoner" not in self.model:
            payload["temperature"] = temperature
        t0 = time.perf_counter()
        resp = self._client.post(self.url, json=payload)
        latency_ms = round((time.perf_counter() - t0) * 1000, 1)
        if resp.status_code != 200:
            raise RuntimeError(f"DeepSeek API HTTP {resp.status_code}: {resp.text}")
        return resp.json(), latency_ms


class KernelAgentLoop:
    """极薄纯骨架主循环：只消费 AgentKernel 的 5 个标准接缝，零业务耦合。"""

    def __init__(self, kernel: AgentKernel, transport: LLMTransport) -> None:
        self.kernel = kernel
        self.transport = transport

    def run(
        self,
        user_goal: str,
        base_system_prompt: str = "You are a precise software engineering agent.",
        events_path: Path | None = None,
        max_turns: int = 10,
        session_id: str | None = None,
    ) -> EventStore:
        sid = session_id or f"k5_{uuid.uuid4().hex[:6]}"

        # Seam 5: 所有事件落盘后自动广播给 on_event_committed 订阅者（如 Telemetry 插件）
        store = EventStore(
            path=events_path,
            on_commit=lambda ev: self.kernel.emit_hook("on_event_committed", ev),
            overwrite=True,
        )

        # 启动前通过 Seam 1 收集静态前缀扩展（如 Skills L1 元数据），锁定前缀以保 KV Cache
        boot_ctx = ModelCallContext(turn=0, system_prompt=base_system_prompt, messages=[])
        self.kernel.emit_hook("before_model_call", boot_ctx)
        final_system = base_system_prompt
        if boot_ctx.extra_system_sections:
            final_system = base_system_prompt + "\n\n" + "\n\n".join(boot_ctx.extra_system_sections)

        store.append(
            SessionStartEvent(
                seq=store.next_seq,
                session_id=sid,
                model=self.transport.model,
                system_prompt=final_system,
                user_goal=user_goal,
                active_plugins=tuple(self.kernel.active_plugins),
            )
        )

        try:
            for turn in range(1, max_turns + 1):
                messages = project_to_messages(store.events)
                # Seam 1: before_model_call（可做预算检查、上下文微调，不破坏静态 system[0]）
                m_ctx = ModelCallContext(turn=turn, system_prompt=final_system, messages=messages)
                self.kernel.emit_hook("before_model_call", m_ctx)

                resp_payload, latency_ms = self.transport.complete(
                    m_ctx.messages, self.kernel.wire_tool_schemas()
                )
                choice = resp_payload["choices"][0]
                finish_reason = choice["finish_reason"]
                raw_msg = choice["message"]
                parsed_calls = tuple(
                    ToolCallRecord(
                        id=tc["id"],
                        name=tc["function"]["name"],
                        arguments_raw=tc["function"]["arguments"],
                    )
                    for tc in (raw_msg.get("tool_calls") or [])
                )

                store.append(
                    LlmResponseEvent(
                        seq=store.next_seq,
                        turn=turn,
                        finish_reason=finish_reason,
                        content=raw_msg.get("content"),
                        reasoning_content=raw_msg.get("reasoning_content"),
                        tool_calls=parsed_calls,
                        usage=TokenUsage.from_api_dict(resp_payload.get("usage")),
                        latency_ms=latency_ms,
                    )
                )

                if not parsed_calls:
                    status = "truncated" if finish_reason == "length" else "completed"
                    store.append(
                        SessionEndEvent(
                            seq=store.next_seq,
                            status=status,
                            final_answer=raw_msg.get("content") or "",
                        )
                    )
                    return store

                abort_reason: str | None = None
                for tc in parsed_calls:
                    # Seam 2: before_tool_call（权限分级护栏 / HITL 人工审批拦截）
                    pre_ctx = ToolCallContext(
                        turn=turn,
                        tool_call_id=tc.id,
                        tool_name=tc.name,
                        arguments_raw=tc.arguments_raw,
                    )
                    self.kernel.emit_hook("before_tool_call", pre_ctx)

                    if pre_ctx.blocked:
                        output = f"ERROR: BLOCKED_BY_GUARDRAIL — {pre_ctx.block_reason}"
                        is_err = True
                        dur_ms = 0.0
                    else:
                        output, is_err, dur_ms = self.kernel.dispatch_tool(tc.name, tc.arguments_raw)

                    # Seam 3: after_tool_call（输出裁剪 / 结构化格式化）
                    post_ctx = ToolResultContext(
                        turn=turn,
                        tool_call_id=tc.id,
                        tool_name=tc.name,
                        output=output,
                        is_error=is_err,
                        duration_ms=dur_ms,
                    )
                    self.kernel.emit_hook("after_tool_call", post_ctx)

                    # Seam 4: on_tool_error（错误指纹归类 / 死循环打断 / 熔断）
                    if post_ctx.is_error:
                        err_ctx = ToolErrorContext(
                            turn=turn,
                            tool_call_id=tc.id,
                            tool_name=tc.name,
                            output=post_ctx.output,
                        )
                        self.kernel.emit_hook("on_tool_error", err_ctx)
                        post_ctx.output = err_ctx.output
                        if err_ctx.should_abort:
                            abort_reason = err_ctx.abort_reason

                    store.append(
                        ToolResultEvent(
                            seq=store.next_seq,
                            turn=turn,
                            tool_call_id=tc.id,
                            tool_name=tc.name,
                            arguments_raw=tc.arguments_raw,
                            output=post_ctx.output,
                            is_error=post_ctx.is_error,
                            blocked_by_guardrail=pre_ctx.blocked,
                            duration_ms=post_ctx.duration_ms,
                        )
                    )

                if abort_reason is not None:
                    store.append(
                        SessionEndEvent(
                            seq=store.next_seq,
                            status="circuit_broken",
                            error_message=abort_reason,
                        )
                    )
                    return store

            store.append(
                SessionEndEvent(
                    seq=store.next_seq,
                    status="max_turns",
                    error_message=f"Reached max_turns={max_turns}",
                )
            )
            return store
        except Exception as e:
            store.append(
                SessionEndEvent(
                    seq=store.next_seq,
                    status="error",
                    error_message=f"{type(e).__name__}: {e}",
                )
            )
            raise
