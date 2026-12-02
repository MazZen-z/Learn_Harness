"""
Lab 05 · Kernel Module 1: Immutable Event Sourcing + Wire Projection

内核只负责：
  1. 追加不可变事件到 EventStore（JSONL）；
  2. 通知 on_event_committed 接缝（让 Telemetry / UI 插件自由订阅派生视图，内核本身不写 Markdown 也不做监控！）；
  3. 提供标准 project_to_messages() 供主循环使用。
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Callable, Literal, Sequence, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class ToolCallRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    name: str
    arguments_raw: str


class TokenUsage(BaseModel):
    model_config = ConfigDict(frozen=True)

    prompt_tokens: int = 0
    prompt_cache_hit_tokens: int = 0
    prompt_cache_miss_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0

    @classmethod
    def from_api_dict(cls, raw: dict | None) -> TokenUsage:
        if not raw:
            return cls()
        prompt = int(raw.get("prompt_tokens", 0))
        hit = int(raw.get("prompt_cache_hit_tokens", 0))
        miss = int(raw.get("prompt_cache_miss_tokens", max(0, prompt - hit)))
        completion = int(raw.get("completion_tokens", 0))
        total = int(raw.get("total_tokens", prompt + completion))
        return cls(
            prompt_tokens=prompt,
            prompt_cache_hit_tokens=hit,
            prompt_cache_miss_tokens=miss,
            completion_tokens=completion,
            total_tokens=total,
        )


class BaseSessionEvent(BaseModel):
    model_config = ConfigDict(frozen=True)

    seq: int = Field(ge=0)
    ts_utc: str = Field(default_factory=utc_now_iso)


class SessionStartEvent(BaseSessionEvent):
    type: Literal["session_start"] = "session_start"
    session_id: str
    model: str
    system_prompt: str
    user_goal: str
    active_plugins: tuple[str, ...] = ()


class LlmResponseEvent(BaseSessionEvent):
    type: Literal["llm_response"] = "llm_response"
    turn: int = Field(ge=1)
    finish_reason: str
    content: str | None = None
    reasoning_content: str | None = None
    tool_calls: tuple[ToolCallRecord, ...] = ()
    usage: TokenUsage = Field(default_factory=TokenUsage)
    latency_ms: float = 0.0


class ToolResultEvent(BaseSessionEvent):
    type: Literal["tool_result"] = "tool_result"
    turn: int = Field(ge=1)
    tool_call_id: str
    tool_name: str
    arguments_raw: str
    output: str
    is_error: bool = False
    blocked_by_guardrail: bool = False
    duration_ms: float = 0.0


class SessionEndEvent(BaseSessionEvent):
    type: Literal["session_end"] = "session_end"
    status: Literal["completed", "max_turns", "circuit_broken", "truncated", "error"]
    final_answer: str = ""
    error_message: str | None = None


SessionEvent = Annotated[
    Union[SessionStartEvent, LlmResponseEvent, ToolResultEvent, SessionEndEvent],
    Field(discriminator="type"),
]
EVENT_ADAPTER: TypeAdapter[SessionEvent] = TypeAdapter(SessionEvent)


class EventStore:
    def __init__(
        self,
        path: Path | None = None,
        on_commit: Callable[[SessionEvent], None] | None = None,
        overwrite: bool = False,
    ) -> None:
        self.path = path
        self._on_commit = on_commit
        self._events: list[SessionEvent] = []
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if overwrite:
                self.path.write_text("", encoding="utf-8")

    @property
    def events(self) -> tuple[SessionEvent, ...]:
        return tuple(self._events)

    @property
    def next_seq(self) -> int:
        return len(self._events)

    def append(self, event: SessionEvent) -> SessionEvent:
        if event.seq != self.next_seq:
            raise ValueError(f"Expected seq={self.next_seq}, got seq={event.seq}")
        self._events.append(event)
        if self.path is not None:
            line = EVENT_ADAPTER.dump_json(event).decode("utf-8")
            with self.path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
                f.flush()
        if self._on_commit is not None:
            self._on_commit(event)
        return event


def project_to_messages(events: Sequence[SessionEvent]) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    for ev in events:
        if isinstance(ev, SessionStartEvent):
            messages.append({"role": "system", "content": ev.system_prompt})
            messages.append({"role": "user", "content": ev.user_goal})
        elif isinstance(ev, LlmResponseEvent):
            msg: dict[str, Any] = {"role": "assistant", "content": ev.content}
            if ev.reasoning_content is not None:
                msg["reasoning_content"] = ev.reasoning_content
            if ev.tool_calls:
                msg["tool_calls"] = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {"name": tc.name, "arguments": tc.arguments_raw},
                    }
                    for tc in ev.tool_calls
                ]
            messages.append(msg)
        elif isinstance(ev, ToolResultEvent):
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": ev.tool_call_id,
                    "content": ev.output,
                }
            )
    return messages
