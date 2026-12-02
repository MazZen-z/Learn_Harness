"""
Lab 04 · Module 1: Event Sourcing 升级（新增非破坏性 Compaction、Skill 加载与外部笔记事件）

核心不变量（为什么 Compaction 必须基于 Event Sourcing）：
  - 传统做法直接 messages = [summary] + messages[-4:]，一旦压缩就永久丢失原始现场；
  - 在事件溯源架构下，压缩只是往只增不减的 events.jsonl 尾部追加一条 CompactionEvent；
  - 原始历史 100% 保留供审计与时间旅行，而 project_to_messages() 从最新 CompactionEvent
    之后折叠，既实现工作集瘦身，又保证零数据丢失。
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
    system_prompt: str
    user_goal: str
    skills_index_count: int = 0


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
    duration_ms: float = 0.0


class CompactionEvent(BaseSessionEvent):
    """
    非破坏性上下文压缩锚点：
      - covers_through_seq: 严格对齐在安全 Turn 边界上，seq <= covers_through_seq 的旧历史
        在 Wire 投影中被替换为本条高密度 summary，但原始 events.jsonl 毫发无伤！
    """

    type: Literal["compaction"] = "compaction"
    covers_through_seq: int = Field(ge=0)
    compacted_events_count: int = Field(ge=0)
    before_est_tokens: int = Field(ge=0)
    after_est_tokens: int = Field(ge=0)
    summary: str
    strategy: Literal["llm_summary", "deterministic_digest"] = "deterministic_digest"


class SkillLoadedEvent(BaseSessionEvent):
    """记录 Level 2 (SKILL.md) 或 Level 3 (脚本卸载) 按需触发轨迹。"""

    type: Literal["skill_loaded"] = "skill_loaded"
    turn: int = Field(ge=1)
    skill_name: str
    tier: Literal["level2_instructions", "level3_script"]
    detail: str = ""


class NoteUpdatedEvent(BaseSessionEvent):
    """记录 Agent 主动持久化外部结构化笔记（work_notes.json / PLAN.md）。"""

    type: Literal["note_updated"] = "note_updated"
    turn: int = Field(ge=1)
    completed_count: int = 0
    next_step: str = ""


class SessionEndEvent(BaseSessionEvent):
    type: Literal["session_end"] = "session_end"
    status: Literal["completed", "max_turns", "truncated", "error"]
    final_answer: str = ""
    error_message: str | None = None


SessionEvent = Annotated[
    Union[
        SessionStartEvent,
        LlmResponseEvent,
        ToolResultEvent,
        CompactionEvent,
        SkillLoadedEvent,
        NoteUpdatedEvent,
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
