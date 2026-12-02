"""
Lab 02 · Module 4: Event-Driven AgentRunner（支持无损落盘、崩溃续跑与时间旅行）

对比 Lab 01 的关键架构升级：
  - 主循环内部彻底消灭可变 messages[] 状态变量；
  - 每轮发往模型前，调用纯函数 project_to_messages(store.events) 实时投影；
  - 支持 --resume 从磁盘 events.jsonl 恢复，并自动补齐崩溃前未完成的 tool_calls；
  - 支持 --replay-seq K 时间旅行，检查历史任意事件点的精确模型上下文与指标。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Protocol

import httpx

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

try:
    from dotenv import load_dotenv
except ImportError:
    load_dotenv = None

from labs.lab02_event_eval.events import (
    EventStore,
    LlmResponseEvent,
    SessionEndEvent,
    SessionStartEvent,
    TokenUsage,
    ToolCallRecord,
    ToolResultEvent,
)
from labs.lab02_event_eval.projections import (
    find_pending_tool_calls,
    is_session_ended,
    next_turn_number,
    project_metrics,
    project_to_messages,
    render_trace_md,
)
from labs.lab02_event_eval.tools import ToolRegistry, build_coding_sandbox_tools


DEFAULT_SYSTEM_PROMPT = (
    "You are a precise software engineering agent operating inside an isolated sandbox. "
    "Always inspect relevant code and tests before editing, make minimal targeted fixes, "
    "and verify with run_pytest before concluding. Never modify test files unless explicitly asked."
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


class SimulatedCrashError(RuntimeError):
    """实验 A 专用：用于人为模拟进程在已提交事件后中途崩溃。"""


class AgentRunner:
    def __init__(
        self,
        transport: LLMTransport,
        registry: ToolRegistry,
        verbose: bool = True,
    ) -> None:
        self.transport = transport
        self.registry = registry
        self.verbose = verbose

    def _log(self, msg: str) -> None:
        if self.verbose:
            print(msg)

    def _flush_markdown(self, store: EventStore, trace_md_path: Path | None) -> None:
        if trace_md_path is not None:
            trace_md_path.parent.mkdir(parents=True, exist_ok=True)
            trace_md_path.write_text(render_trace_md(store.events), encoding="utf-8")

    def _execute_tool_batch(
        self,
        store: EventStore,
        turn: int,
        tool_calls: list[ToolCallRecord],
        demo_crash_before_tool: bool = False,
    ) -> None:
        for idx, tc in enumerate(tool_calls):
            if demo_crash_before_tool and idx == 0:
                raise SimulatedCrashError(
                    f"[DEMO CRASH] Process terminated after committing LlmResponseEvent(turn={turn}) "
                    f"and BEFORE executing tool '{tc.name}' ({tc.id}). "
                    "Re-run with --resume to recover cleanly!"
                )
            self._log(f"   -> call {tc.name}({tc.arguments_raw})")
            res = self.registry.dispatch(tc.name, tc.arguments_raw)
            store.append(
                ToolResultEvent(
                    seq=store.next_seq,
                    turn=turn,
                    tool_call_id=tc.id,
                    tool_name=tc.name,
                    arguments_raw=tc.arguments_raw,
                    output=res.output,
                    is_error=res.is_error,
                    duration_ms=res.duration_ms,
                )
            )

    def _drive_loop(
        self,
        store: EventStore,
        max_turns: int,
        trace_md_path: Path | None = None,
        demo_crash_after_turn: int | None = None,
        demo_crash_before_tool: bool = False,
    ) -> EventStore:
        tool_schemas = self.registry.wire_schemas()

        try:
            # Crash Recovery: 若上次在收到 tool_calls 后、执行工具前崩溃，先补齐缺失 ToolResultEvent
            pending_turn, pending_calls = find_pending_tool_calls(store.events)
            if pending_calls:
                self._log(
                    f"[RESUME] Found {len(pending_calls)} pending tool call(s) from Turn {pending_turn:02d}; "
                    "completing them before next LLM request..."
                )
                self._execute_tool_batch(store, pending_turn, pending_calls)

            start_turn = next_turn_number(store.events)
            for turn in range(start_turn, max_turns + 1):
                # 核心变化：每轮通过纯函数从事件流派生 messages[]，而非维护易变内存列表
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
                    f"[Turn {turn:02d}] finish={finish_reason:<10} tools={len(parsed_calls)} | "
                    f"prompt={usage.prompt_tokens:<5} "
                    f"(hit={usage.prompt_cache_hit_tokens}, miss={usage.prompt_cache_miss_tokens}) | "
                    f"out={usage.completion_tokens:<4} | {latency_ms:.0f}ms"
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

                self._execute_tool_batch(
                    store,
                    turn,
                    list(parsed_calls),
                    demo_crash_before_tool=(
                        demo_crash_before_tool and demo_crash_after_turn == turn
                    ),
                )

                if demo_crash_after_turn == turn and not demo_crash_before_tool:
                    raise SimulatedCrashError(
                        f"[DEMO CRASH] Process terminated cleanly right after Turn {turn:02d} tool results. "
                        "Re-run with --resume to continue from Turn "
                        f"{turn + 1:02d} without repeating Turn {turn:02d}!"
                    )

            store.append(
                SessionEndEvent(
                    seq=store.next_seq,
                    status="max_turns",
                    final_answer="",
                    error_message=f"Reached max_turns={max_turns} without final resolution.",
                )
            )
            return store

        except SimulatedCrashError:
            raise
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
            self._flush_markdown(store, trace_md_path)

    def run_new(
        self,
        user_goal: str,
        events_path: Path | None = None,
        trace_md_path: Path | None = None,
        system_prompt: str = DEFAULT_SYSTEM_PROMPT,
        max_turns: int = 10,
        session_id: str | None = None,
        demo_crash_after_turn: int | None = None,
        demo_crash_before_tool: bool = False,
    ) -> EventStore:
        sid = session_id or f"sess_{uuid.uuid4().hex[:8]}"
        store = EventStore(path=events_path, overwrite=True)
        store.append(
            SessionStartEvent(
                seq=store.next_seq,
                session_id=sid,
                model=self.transport.model,
                system_prompt=system_prompt,
                user_goal=user_goal,
            )
        )
        return self._drive_loop(
            store=store,
            max_turns=max_turns,
            trace_md_path=trace_md_path,
            demo_crash_after_turn=demo_crash_after_turn,
            demo_crash_before_tool=demo_crash_before_tool,
        )

    def resume(
        self,
        events_path: Path,
        trace_md_path: Path | None = None,
        max_turns: int = 10,
    ) -> EventStore:
        store = EventStore.load(events_path)
        if is_session_ended(store.events):
            self._log(f"[RESUME] Session already ended ({len(store.events)} events). Nothing to do.")
            self._flush_markdown(store, trace_md_path)
            return store
        self._log(
            f"[RESUME] Loaded {len(store.events)} committed events from {events_path}. "
            f"Continuing up to max_turns={max_turns}..."
        )
        return self._drive_loop(
            store=store,
            max_turns=max_turns,
            trace_md_path=trace_md_path,
        )


def _inspect_replay_slice(events_path: Path, replay_seq: int) -> None:
    store = EventStore.load(events_path)
    sliced = store.events[: replay_seq + 1]
    projected_msgs = project_to_messages(sliced)
    metrics = project_metrics(sliced)
    print(f"=== Time-Travel Replay: events[0..{replay_seq}] (total stored={len(store.events)}) ===")
    print("Metrics Snapshot:", metrics.model_dump_json(indent=2))
    print(f"\nProjected Wire messages[] ({len(projected_msgs)} items):")
    print(json.dumps(projected_msgs, ensure_ascii=False, indent=2))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Lab 02: Event-Sourced Agent Harness")
    parser.add_argument("--workspace", type=Path, default=REPO_ROOT, help="Sandbox root directory.")
    parser.add_argument("--model", type=str, default=None, help="DeepSeek model name.")
    parser.add_argument(
        "--goal",
        type=str,
        default="Inspect this directory with list_dir and summarize key files in labs/lab02_event_eval.",
    )
    parser.add_argument("--max-turns", type=int, default=8)
    parser.add_argument(
        "--events",
        type=Path,
        default=REPO_ROOT / "traces" / "lab02_session" / "events.jsonl",
        help="Path to append-only events.jsonl.",
    )
    parser.add_argument(
        "--trace-md",
        type=Path,
        default=None,
        help="Path to write projected trace_readable.md (default: sibling of --events).",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="[Experiment A] Resume an interrupted session from --events.",
    )
    parser.add_argument(
        "--demo-crash-after-turn",
        type=int,
        default=None,
        help="[Experiment A] Simulate process crash at the given turn (e.g. 1).",
    )
    parser.add_argument(
        "--demo-crash-before-tool",
        action="store_true",
        help="[Experiment A] Crash AFTER committing LlmResponseEvent but BEFORE executing tools.",
    )
    parser.add_argument(
        "--replay-seq",
        type=int,
        default=None,
        help="[Experiment B] Offline time-travel: inspect exact projected messages[] at events[0..K].",
    )
    return parser.parse_args()


def main() -> None:
    if load_dotenv is not None:
        load_dotenv(REPO_ROOT / ".env")
    args = parse_args()

    # 实验 B：纯离线时间旅行回放，无需 API Key
    if args.replay_seq is not None:
        _inspect_replay_slice(args.events, args.replay_seq)
        return

    api_key = os.getenv("DEEPSEEK_API_KEY")
    if not api_key or api_key.startswith("sk-your-"):
        raise SystemExit(
            "Missing valid DEEPSEEK_API_KEY. Copy .env.example to .env and fill in your key."
        )

    model = args.model or os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
    base_url = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    trace_md = args.trace_md or args.events.with_name("trace_readable.md")

    transport = DeepSeekTransport(api_key=api_key, model=model, base_url=base_url)
    registry = build_coding_sandbox_tools(args.workspace.resolve())
    runner = AgentRunner(transport=transport, registry=registry)

    if args.resume:
        store = runner.resume(events_path=args.events, trace_md_path=trace_md, max_turns=args.max_turns)
    else:
        store = runner.run_new(
            user_goal=args.goal,
            events_path=args.events,
            trace_md_path=trace_md,
            max_turns=args.max_turns,
            demo_crash_after_turn=args.demo_crash_after_turn,
            demo_crash_before_tool=args.demo_crash_before_tool,
        )

    metrics = project_metrics(store.events)
    print("\n=== Session Metrics (Projected from events.jsonl) ===")
    print(metrics.model_dump_json(indent=2))
    print(f"\nArtifacts:\n  events.jsonl     -> {args.events}\n  trace_readable.md -> {trace_md}")


if __name__ == "__main__":
    main()
