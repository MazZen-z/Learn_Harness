"""
Lab 04 · Module 7: Context-Engineered AgentRunner（Compaction + 3-Tier Skills + External Notes）

演示三大上下文工程支柱如何无缝咬合：
  1. 启动时仅向静态 system_prompt 注入 Skills Level-1 极简索引（省 ~85% 前缀 Token）；
  2. 每轮推理前检查活跃上下文预算，超过阈值自动在安全 Turn 边界追加 CompactionEvent；
  3. 任务命中领域技能时按需触发 load_skill (L2) 与 run_skill_script (L3)，并借助
     update_work_notes / read_work_notes 把进度持久化到上下文之外。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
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

from labs.lab04_context_skills.compactor import ContextCompactor
from labs.lab04_context_skills.events import (
    EventStore,
    LlmResponseEvent,
    NoteUpdatedEvent,
    SessionEndEvent,
    SessionStartEvent,
    SkillLoadedEvent,
    TokenUsage,
    ToolCallRecord,
    ToolResultEvent,
)
from labs.lab04_context_skills.memory_notes import ExternalNotesStore
from labs.lab04_context_skills.projections import (
    project_metrics,
    project_to_messages,
    render_trace_md,
)
from labs.lab04_context_skills.skills import SkillRegistry
from labs.lab04_context_skills.tools import ToolRegistry, build_context_engineered_tools


LAB_DIR = Path(__file__).resolve().parent
DEFAULT_SKILLS_DIR = LAB_DIR / "skills"
DEFAULT_FIXTURE_WORKSPACE = LAB_DIR / "fixtures" / "audit_workspace"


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


def build_system_prompt_with_skills(skill_registry: SkillRegistry) -> str:
    return (
        "You are a disciplined engineering agent with progressive Skills and external work notes.\n"
        "Operating rules:\n"
        "1. When a task matches a skill in the Level-1 index below, call load_skill(name) first "
        "to follow its SOP, and offload deterministic calculations/validations via run_skill_script.\n"
        "2. For multi-step tasks, persist milestones with update_work_notes so progress survives compaction.\n"
        "3. Never fabricate numbers or schema checks—rely on tool/script output.\n\n"
        + skill_registry.render_level1_index()
    )


class ContextEngineeredRunner:
    def __init__(
        self,
        transport: LLMTransport,
        registry: ToolRegistry,
        skill_registry: SkillRegistry,
        compactor: ContextCompactor,
        verbose: bool = True,
    ) -> None:
        self.transport = transport
        self.registry = registry
        self.skill_registry = skill_registry
        self.compactor = compactor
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
        demo_force_compact_before_turn: int | None = None,
    ) -> EventStore:
        sid = session_id or f"lab04_{uuid.uuid4().hex[:6]}"
        system_prompt = build_system_prompt_with_skills(self.skill_registry)

        store = EventStore(path=events_path, overwrite=True)
        store.append(
            SessionStartEvent(
                seq=store.next_seq,
                session_id=sid,
                model=self.transport.model,
                system_prompt=system_prompt,
                user_goal=user_goal,
                skills_index_count=len(self.skill_registry.skill_names),
            )
        )
        tool_schemas = self.registry.wire_schemas()

        try:
            for turn in range(1, max_turns + 1):
                # 1. 上下文工程：在调用模型前检查预算压力，必要时在安全 Turn 边界执行非破坏性压缩
                force_now = demo_force_compact_before_turn == turn
                comp_ev = self.compactor.maybe_compact(store, force=force_now)
                if comp_ev is not None:
                    self._log(
                        f"[COMPACTION] seq={comp_ev.seq} covers seq 1..{comp_ev.covers_through_seq} | "
                        f"est_tokens: {comp_ev.before_est_tokens} -> {comp_ev.after_est_tokens} "
                        f"(strategy={comp_ev.strategy})"
                    )

                # 2. 从事件流投影活跃上下文（若已压缩则自动从最新 CompactionEvent 往后折叠）
                messages = project_to_messages(store.events)
                est_tok, ratio = self.compactor.usage_ratio(store.events)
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
                    f"[Turn {turn:02d}] est_ctx={est_tok} ({ratio*100:4.0f}% budget) | "
                    f"prompt={usage.prompt_tokens} (hit={usage.prompt_cache_hit_tokens}) | "
                    f"tools={len(parsed_calls)}"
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

                for tc in parsed_calls:
                    self._log(f"   -> {tc.name}({tc.arguments_raw[:100]})")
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
                    if res.meta:
                        kind = res.meta.get("event_kind")
                        if kind == "skill_loaded":
                            store.append(
                                SkillLoadedEvent(
                                    seq=store.next_seq,
                                    turn=turn,
                                    skill_name=res.meta["skill_name"],
                                    tier=res.meta["tier"],
                                    detail=res.meta.get("detail", ""),
                                )
                            )
                        elif kind == "note_updated":
                            store.append(
                                NoteUpdatedEvent(
                                    seq=store.next_seq,
                                    turn=turn,
                                    completed_count=res.meta["completed_count"],
                                    next_step=res.meta["next_step"],
                                )
                            )

            store.append(
                SessionEndEvent(
                    seq=store.next_seq,
                    status="max_turns",
                    error_message=f"Reached max_turns={max_turns}",
                )
            )
            return store
        finally:
            if trace_md_path is not None:
                trace_md_path.parent.mkdir(parents=True, exist_ok=True)
                trace_md_path.write_text(render_trace_md(store.events), encoding="utf-8")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Lab 04: Context Engineering & 3-Tier Skills Harness")
    parser.add_argument(
        "--benchmark-skills-prefix",
        action="store_true",
        help="[Experiment A · Zero API Cost] Compare Level-1 metadata index vs dumping all SKILL.md into System Prompt.",
    )
    parser.add_argument("--model", type=str, default=None)
    parser.add_argument(
        "--context-budget",
        type=int,
        default=2200,
        help="Context token budget triggering automatic non-destructive compaction at 75%%.",
    )
    parser.add_argument(
        "--demo-force-compact-turn",
        type=int,
        default=None,
        help="[Experiment B] Force a non-destructive CompactionEvent right before the specified turn (e.g. 4).",
    )
    parser.add_argument("--max-turns", type=int, default=12)
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=REPO_ROOT / "traces" / "lab04_context",
    )
    return parser.parse_args()


def main() -> None:
    if load_dotenv is not None:
        load_dotenv(REPO_ROOT / ".env")
    args = parse_args()
    skill_registry = SkillRegistry(DEFAULT_SKILLS_DIR)

    # 实验 A：零成本量化 Level 1 渐进加载 vs 全量塞 System Prompt 的前缀省流比
    if args.benchmark_skills_prefix:
        stats = skill_registry.measure_level1_savings()
        print("=== Experiment A: Skills Level-1 Progressive Disclosure vs Full Prompt Bloat ===")
        print(json.dumps(stats, indent=2, ensure_ascii=False))
        print("\n--- Level-1 Index Injected into Static System Prompt ---")
        print(skill_registry.render_level1_index())
        return

    api_key = os.getenv("DEEPSEEK_API_KEY")
    if not api_key or api_key.startswith("sk-your-"):
        raise SystemExit("Missing valid DEEPSEEK_API_KEY in .env.")
    model = args.model or os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
    base_url = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")

    # 拷贝多步审计沙箱到独立临时目录（运行结束保留到 out_dir/workspace_snapshot 供查验）
    sandbox = Path(tempfile.mkdtemp(prefix="lab04_audit_"))
    try:
        shutil.copytree(DEFAULT_FIXTURE_WORKSPACE, sandbox, dirs_exist_ok=True)
        notes_store = ExternalNotesStore(sandbox)
        tools = build_context_engineered_tools(sandbox, skill_registry, notes_store)
        compactor = ContextCompactor(
            budget_tokens=args.context_budget,
            trigger_ratio=0.75,
            preserve_recent_turns=1,
        )
        transport = DeepSeekTransport(api_key=api_key, model=model, base_url=base_url)
        runner = ContextEngineeredRunner(
            transport=transport,
            registry=tools,
            skill_registry=skill_registry,
            compactor=compactor,
        )

        goal = (
            "Complete two engineering tasks in this workspace:\n"
            "1. Audit `ledger.csv` using the appropriate skill & script: find exact net balance, "
            "total credits, total debits, and all anomalous rows, then save findings via update_work_notes.\n"
            "2. Migrate `legacy_config.json` into a valid v2 file `config_v2.json` following the appropriate "
            "migration skill SOP and verify it passes the skill's validator script.\n"
            "3. Update work notes and summarize verified numbers and validation status."
        )
        args.out_dir.mkdir(parents=True, exist_ok=True)
        store = runner.run(
            user_goal=goal,
            events_path=args.out_dir / "events.jsonl",
            trace_md_path=args.out_dir / "trace_readable.md",
            max_turns=args.max_turns,
            demo_force_compact_before_turn=args.demo_force_compact_turn,
        )
        # 归档产物 PLAN.md 与 config_v2.json
        for fname in ("PLAN.md", "work_notes.json", "config_v2.json"):
            src = sandbox / fname
            if src.is_file():
                shutil.copy2(src, args.out_dir / fname)

        metrics = project_metrics(store.events)
        print("\n=== Lab 04 Context Metrics ===")
        print(metrics.model_dump_json(indent=2))
        print(f"\nArtifacts saved under: {args.out_dir}")
    finally:
        shutil.rmtree(sandbox, ignore_errors=True)


if __name__ == "__main__":
    main()
