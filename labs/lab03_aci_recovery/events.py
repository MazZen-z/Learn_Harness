"""
Lab 03 · Module 1: Event Sourcing (延续 Lab 02，新增自修干预事件与工具噪声遥测)

升级点：
  1. ToolResultEvent 新增 raw_chars / delivered_chars / error_fingerprint，
     量化“原始日志噪声 vs 送入上下文的有效诊断”的压缩率。
  2. 新增不可变 RecoveryInterventionEvent，记录每一次死循环干预与熔断动作，
     使所有 Harness 级介入完全可审计、可回放。
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Literal, Union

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
    aci_profile: Literal["naive", "poka_yoke"]
    system_prompt: str
    user_goal: str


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
    error_fingerprint: str | None = None
    raw_chars: int = 0
    delivered_chars: int = 0
    duration_ms: float = 0.0


class RecoveryInterventionEvent(BaseSessionEvent):
    """记录 Harness 错误自修钩子触发的提示注入、死循环打断或熔断动作。"""

    type: Literal["recovery_intervention"] = "recovery_intervention"
    turn: int = Field(ge=1)
    tool_call_id: str
    tool_name: str
    fingerprint: str
    repeat_count: int = Field(ge=1)
    action: Literal["pattern_hint", "loop_break", "circuit_break"]
    guidance: str


class SessionEndEvent(BaseSessionEvent):
    type: Literal["session_end"] = "session_end"
    status: Literal["completed", "max_turns", "circuit_broken", "truncated", "error"]
    final_answer: str = ""
    error_message: str | None = None


SessionEvent = Annotated[
    Union[
        SessionStartEvent,
        LlmResponseEvent,
        ToolResultEvent,
        RecoveryInterventionEvent,
        SessionEndEvent,
    ],
    Field(discriminator="type"),
]

EVENT_ADAPTER: TypeAdapter[SessionEvent] = TypeAdapter(SessionEvent)


class EventStore:
    def __init__(
        self,
        path: Path | None = None,
        initial_events: list[SessionEvent] | None = None,
        overwrite: bool = False,
    ) -> None:
        self.path = path
        self._events: list[SessionEvent] = []
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if overwrite:
                self.path.write_text("", encoding="utf-8")
        if initial_events:
            for idx, ev in enumerate(initial_events):
                if ev.seq != idx:
                    raise ValueError(f"Non-monotonic seq at index {idx}: got {ev.seq}")
                self._events.append(ev)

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
        return event

    @classmethod
    def load(cls, path: Path) -> EventStore:
        if not path.is_file():
            raise FileNotFoundError(f"Event log not found: {path}")
        loaded = [
            EVENT_ADAPTER.validate_json(line.strip())
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        return cls(path=path, initial_events=loaded, overwrite=False)
