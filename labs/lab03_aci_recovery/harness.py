"""
Lab 03 · Module 5: 接入 ACI Profile 与 ErrorRecoveryGuard 的事件驱动主循环

受控实验不变量：
  naive 与 poka_yoke 两种配置共用完全相同的：
    - DEFAULT_SYSTEM_PROMPT（静态前缀，零 Prompt 偏置）
    - DeepSeekTransport（相同底模与 temperature=0.0）
    - EventStore + project_to_messages 主循环骨架
  唯一变量：工具 ACI 层 + ErrorRecoveryGuard 自修熔断器。
"""

from __future__ import annotations

import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Literal, Protocol

import httpx

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from labs.lab03_aci_recovery.aci_tools import build_poka_yoke_tools
from labs.lab03_aci_recovery.events import (
    EventStore,
    LlmResponseEvent,
    RecoveryInterventionEvent,
    SessionEndEvent,
    SessionStartEvent,
    TokenUsage,
    ToolCallRecord,
    ToolResultEvent,
)
from labs.lab03_aci_recovery.naive_tools import ToolRegistry, build_naive_tools
from labs.lab03_aci_recovery.projections import (
    project_to_messages,
    render_trace_md,
)
from labs.lab03_aci_recovery.recovery import ErrorRecoveryGuard


# 关键：A/B 两组严格共用完全一致的 System Prompt，确保实验收益 100% 来自 ACI 与自修层
SHARED_SYSTEM_PROMPT = (
    "You are a software engineering agent operating inside an isolated Python repository. "
    "Locate the relevant files, diagnose all failing assertions, apply minimal accurate fixes "
    "to source code under src/, and verify with the provided test tool before finishing. "
    "Never modify test files under tests/."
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
    def __init__(
        self,
        api_key: str,
        model: str,
        base_url: str = "https://api.deepseek.com",
    ) -> None:
        self.model = model
        self.url = f"{base_url.rstrip('/')}/chat/completions"
        self._client = httpx.Client(
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            timeout=120.0,
        )

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        temperature: float = 0.0,
    ) -> tuple[dict[str, Any], float]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "tools": tools,
        }
        if "reasoner" not in self.model:
            payload["temperature"] = temperature

        t0 = time.perf_counter()
        resp = self._client.post(self.url, json=payload)
        latency_ms = round((time.perf_counter() - t0) * 1000, 1)
        if resp.status_code != 200:
            raise RuntimeError(f"DeepSeek API HTTP {resp.status_code}: {resp.text}")
        return resp.json(), latency_ms


def build_profile_components(
    profile: Literal["naive", "poka_yoke"],
    workspace_root: Path,
) -> tuple[ToolRegistry, ErrorRecoveryGuard | None]:
    if profile == "naive":
        return build_naive_tools(workspace_root), None
    if profile == "poka_yoke":
        return build_poka_yoke_tools(workspace_root), ErrorRecoveryGuard(
            repeat_break_threshold=2,
            max_consecutive_errors=5,
        )
    raise ValueError(f"Unknown ACI profile: {profile}")


class AciAgentRunner:
    def __init__(
        self,
        transport: LLMTransport,
        registry: ToolRegistry,
        aci_profile: Literal["naive", "poka_yoke"],
        recovery_guard: ErrorRecoveryGuard | None = None,
        verbose: bool = True,
    ) -> None:
        self.transport = transport
        self.registry = registry
        self.aci_profile = aci_profile
        self.recovery_guard = recovery_guard
        self.verbose = verbose

    def _log(self, msg: str) -> None:
        if self.verbose:
            print(msg)

    def run(
        self,
        user_goal: str,
        events_path: Path | None = None,
        trace_md_path: Path | None = None,
        max_turns: int = 12,
        session_id: str | None = None,
    ) -> EventStore:
        sid = session_id or f"{self.aci_profile}_{uuid.uuid4().hex[:6]}"
        store = EventStore(path=events_path, overwrite=True)
        store.append(
            SessionStartEvent(
                seq=store.next_seq,
                session_id=sid,
                model=self.transport.model,
                aci_profile=self.aci_profile,
                system_prompt=SHARED_SYSTEM_PROMPT,
                user_goal=user_goal,
            )
        )
        tool_schemas = self.registry.wire_schemas()

        try:
            for turn in range(1, max_turns + 1):
                messages = project_to_messages(store.events)
                resp_payload, latency_ms = self.transport.complete(messages, tool_schemas)

                choice = resp_payload["choices"][0]
                finish_reason = choice["finish_reason"]
                raw_msg = choice["message"]
                usage = TokenUsage.from_api_dict(resp_payload.get("usage"))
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
                        usage=usage,
                        latency_ms=latency_ms,
                    )
                )

                self._log(
                    f"[{self.aci_profile:<9} T{turn:02d}] finish={finish_reason:<10} "
                    f"tools={len(parsed_calls)} | prompt={usage.prompt_tokens:<5} "
                    f"(hit={usage.prompt_cache_hit_tokens}) | out={usage.completion_tokens:<4}"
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

                circuit_tripped_msg: str | None = None
                for tc in parsed_calls:
                    self._log(f"   -> {tc.name}({tc.arguments_raw[:100]})")
                    res = self.registry.dispatch(tc.name, tc.arguments_raw)
                    delivered_text = res.output
                    fingerprint: str | None = None
                    pending_decision = None

                    if self.recovery_guard is not None:
                        if res.is_error:
                            decision = self.recovery_guard.observe_error(tc.name, res.output)
                            fingerprint = decision.fingerprint
                            delivered_text = decision.augmented_output
                            if decision.action != "none":
                                pending_decision = decision
                                self._log(
                                    f"   [RECOVERY:{decision.action.upper()}] "
                                    f"fp={decision.fingerprint} repeat={decision.repeat_count}"
                                )
                            if decision.should_abort:
                                circuit_tripped_msg = decision.guidance
                        else:
                            self.recovery_guard.observe_success()

                    store.append(
                        ToolResultEvent(
                            seq=store.next_seq,
                            turn=turn,
                            tool_call_id=tc.id,
                            tool_name=tc.name,
                            arguments_raw=tc.arguments_raw,
                            output=delivered_text,
                            is_error=res.is_error,
                            error_fingerprint=fingerprint,
                            raw_chars=res.raw_chars,
                            delivered_chars=len(delivered_text),
                            duration_ms=res.duration_ms,
                        )
                    )
                    if pending_decision is not None:
                        store.append(
                            RecoveryInterventionEvent(
                                seq=store.next_seq,
                                turn=turn,
                                tool_call_id=tc.id,
                                tool_name=tc.name,
                                fingerprint=pending_decision.fingerprint,
                                repeat_count=pending_decision.repeat_count,
                                action=pending_decision.action,
                                guidance=pending_decision.guidance,
                            )
                        )

                if circuit_tripped_msg is not None:
                    store.append(
                        SessionEndEvent(
                            seq=store.next_seq,
                            status="circuit_broken",
                            error_message=circuit_tripped_msg,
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
        finally:
            if trace_md_path is not None:
                trace_md_path.parent.mkdir(parents=True, exist_ok=True)
                trace_md_path.write_text(render_trace_md(store.events), encoding="utf-8")
