"""
Lab 02 · Module 1: Append-Only Event Sourcing (单一事实源)

核心设计原则（对应 DeepSeek Harness 的 Model-Visible Means Logged）：
1. 永远不要直接原地修改 messages[] 数组。
2. 所有状态变化作为不可变（frozen=True）的强类型事件追加写入 events.jsonl。
3. 任意视图（发给模型的 Wire messages、给人看的 Markdown 轨迹、Token 统计）
   都必须是从这份事件流做确定性折叠（Projection）的派生结果。
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


# =============================================================================
# 强类型不可变事件定义（C++ 类比：std::variant + Tagged Union 序列化）
# =============================================================================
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

    seq: int = Field(ge=0, description="Strictly monotonic 0-based event sequence index.")
    ts_utc: str = Field(default_factory=utc_now_iso)


class SessionStartEvent(BaseSessionEvent):
    type: Literal["session_start"] = "session_start"
    session_id: str
    model: str
    system_prompt: str
    user_goal: str


class LlmResponseEvent(BaseSessionEvent):
    type: Literal["llm_response"] = "llm_response"
    turn: int = Field(ge=1)
    finish_reason: str
    content: str | None = None
    # 关键：无损保存 deepseek-reasoner 的思维链，确保 Replay / Resume 绝不触发 HTTP 400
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


class SessionEndEvent(BaseSessionEvent):
    type: Literal["session_end"] = "session_end"
    status: Literal["completed", "max_turns", "truncated", "error"]
    final_answer: str = ""
    error_message: str | None = None


SessionEvent = Annotated[
    Union[SessionStartEvent, LlmResponseEvent, ToolResultEvent, SessionEndEvent],
    Field(discriminator="type"),
]

EVENT_ADAPTER: TypeAdapter[SessionEvent] = TypeAdapter(SessionEvent)


# =============================================================================
# EventStore: 只增不减的持久化事件日志（Command / Replay Buffer）
# =============================================================================
class EventStore:
    """
    只允许 append() 的事件存储。
    每次 append 立即序列化一行 JSON 刷入磁盘，保证进程在任意时刻崩溃都不丢已提交状态。
    """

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
                    raise ValueError(
                        f"Non-monotonic event sequence at index {idx}: got seq={ev.seq}"
                    )
                self._events.append(ev)

    @property
    def events(self) -> tuple[SessionEvent, ...]:
        """返回不可变 tuple 视图，从类型层面禁止调用方绕过 append() 原地篡改历史。"""
        return tuple(self._events)

    @property
    def next_seq(self) -> int:
        return len(self._events)

    def append(self, event: SessionEvent) -> SessionEvent:
        expected = self.next_seq
        if event.seq != expected:
            raise ValueError(
                f"EventStore invariant violated: expected seq={expected}, got seq={event.seq}"
            )
        self._events.append(event)
        if self.path is not None:
            line = EVENT_ADAPTER.dump_json(event).decode("utf-8")
            with self.path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
                f.flush()
        return event

    @classmethod
    def load(cls, path: Path) -> EventStore:
        """从磁盘 events.jsonl 无损重建强类型事件流（用于 Replay 与 --resume）。"""
        if not path.is_file():
            raise FileNotFoundError(f"Event log not found: {path}")

        loaded: list[SessionEvent] = []
        for lineno, raw_line in enumerate(
            path.read_text(encoding="utf-8").splitlines(), start=1
        ):
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                ev = EVENT_ADAPTER.validate_json(stripped)
            except Exception as e:
                raise ValueError(f"Corrupted event at {path}:{lineno}: {e}") from e
            loaded.append(ev)

        return cls(path=path, initial_events=loaded, overwrite=False)
