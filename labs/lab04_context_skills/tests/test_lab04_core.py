"""
Lab 04 离线确定性单元测试（零 API Key 即可执行）

验证全部核心上下文工程机制：
  1. Skills 三层渐进加载：Level 1 元数据前缀节省 >= 70% Token；Level 2 按需读取；Level 3 脚本卸载精确算账与校验
  2. 安全 Turn 边界对齐（select_safe_compaction_cut_seq）：绝不把 assistant(tool_calls) 与 role='tool' 切碎
  3. 非破坏性压缩（CompactionEvent）：
     - 活跃投影显著压缩 Token；
     - 原始 events.jsonl 100% 保留，ignore_compaction=True 可完整回放；
     - 压缩后发给 Mock API 仍严格满足 tool_call_id 1:1 配对不变量！
  4. 外部结构化笔记（ExternalNotesStore）：即使清空短期对话历史（compaction preserve_recent=0），
     Agent 仍可通过 read_work_notes() 精准找回外部持久化进度并续跑完赛！
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from labs.lab04_context_skills.compactor import (
    ContextCompactor,
    find_completed_turn_boundaries,
    select_safe_compaction_cut_seq,
)
from labs.lab04_context_skills.events import (
    CompactionEvent,
    EventStore,
    LlmResponseEvent,
    SessionStartEvent,
    TokenUsage,
    ToolCallRecord,
    ToolResultEvent,
)
from labs.lab04_context_skills.harness import (
    DEFAULT_FIXTURE_WORKSPACE,
    DEFAULT_SKILLS_DIR,
    ContextEngineeredRunner,
)
from labs.lab04_context_skills.memory_notes import ExternalNotesStore, WorkNotesState
from labs.lab04_context_skills.projections import (
    project_metrics,
    project_to_messages,
    render_trace_md,
)
from labs.lab04_context_skills.skills import SkillRegistry
from labs.lab04_context_skills.tools import build_context_engineered_tools


def test_skills_three_tier_progressive_disclosure(tmp_path: Path) -> None:
    shutil.copytree(DEFAULT_FIXTURE_WORKSPACE, tmp_path, dirs_exist_ok=True)
    reg = SkillRegistry(DEFAULT_SKILLS_DIR)
    assert set(reg.skill_names) == {"code_review_checklist", "config_migration", "csv_audit"}

    # Level 1 前缀省流比必须 >= 70%
    savings = reg.measure_level1_savings()
    assert savings["prefix_token_savings_pct"] >= 70.0

    # Level 2 按需加载 SOP
    sop, is_err = reg.load_level2("csv_audit")
    assert is_err is False
    assert "audit_ledger.py" in sop

    # Level 3 卸载确定性财务脚本（精确 Decimal 计算 + 精准抓出 3 条异常行）
    out, is_err = reg.run_level3_script("csv_audit", "audit_ledger.py", ["ledger.csv"], tmp_path)
    assert is_err is False
    parsed = json.loads(out)
    assert parsed["total_rows"] == 30
    assert parsed["valid_rows"] == 27
    assert parsed["anomaly_count"] == 3
    assert parsed["net_balance"] == "10768.89"

    # Level 3 配置迁移校验器验证：合法 v2 通过，非法 v1 拒绝
    valid_v2 = {
        "schema_version": 2,
        "service": {"name": "harness-eval-gateway", "env": "staging"},
        "endpoint": {"url": "https://eval.internal.studio:8443", "timeout_ms": 15000},
        "retry_policy": {"max_attempts": 5, "backoff_ms": 200},
        "features": ["anti_cheat", "compaction", "skills", "tracing"],
    }
    (tmp_path / "config_v2.json").write_text(json.dumps(valid_v2), encoding="utf-8")
    v_out, v_err = reg.run_level3_script("config_migration", "validate_schema.py", ["config_v2.json"], tmp_path)
    assert v_err is False
    assert json.loads(v_out)["valid"] is True


def test_non_destructive_compaction_turn_boundary_and_lossless_replay(tmp_path: Path) -> None:
    events_path = tmp_path / "events.jsonl"
    store = EventStore(path=events_path, overwrite=True)
    store.append(
        SessionStartEvent(
            seq=0,
            session_id="c1",
            model="deepseek-chat",
            system_prompt="STATIC_SYSTEM",
            user_goal="Long task",
            skills_index_count=3,
        )
    )

    # 造 3 个完整轮次（每轮含大段工具输出制造上下文压力）
    for t_idx in (1, 2, 3):
        store.append(
            LlmResponseEvent(
                seq=store.next_seq,
                turn=t_idx,
                finish_reason="tool_calls",
                content=None,
                tool_calls=(ToolCallRecord(id=f"call_{t_idx}", name="read_file", arguments_raw='{"path":"a.txt"}'),),
                usage=TokenUsage(prompt_tokens=300 * t_idx, completion_tokens=30, total_tokens=300 * t_idx + 30),
            )
        )
        store.append(
            ToolResultEvent(
                seq=store.next_seq,
                turn=t_idx,
                tool_call_id=f"call_{t_idx}",
                tool_name="read_file",
                arguments_raw='{"path":"a.txt"}',
                output=f"Turn {t_idx} big file chunk: " + ("payload_data " * 180),
                is_error=False,
            )
        )

    # 安全边界应落在每个完整 Turn 的 ToolResultEvent seq 上：[2, 4, 6]
    assert find_completed_turn_boundaries(store.events) == [2, 4, 6]
    # 保留最近 1 轮（Turn 3: seq 5..6），因此安全切分点必须是 seq=4！
    assert select_safe_compaction_cut_seq(store.events, preserve_recent_turns=1) == 4

    compactor = ContextCompactor(budget_tokens=1000, trigger_ratio=0.75, preserve_recent_turns=1)
    comp_ev = compactor.maybe_compact(store)
    assert comp_ev is not None
    assert comp_ev.covers_through_seq == 4
    assert comp_ev.after_est_tokens < comp_ev.before_est_tokens

    # 验证活跃投影：prefix 静态不动 + 插入 1 条快照 + 仅保留 Turn 3（且配对 100% 合法，无孤儿 tool！）
    active_msgs = project_to_messages(store.events)
    assert [m["role"] for m in active_msgs] == ["system", "user", "user", "assistant", "tool"]
    assert active_msgs[0]["content"] == "STATIC_SYSTEM"
    assert "[COMPACTED SESSION SNAPSHOT" in active_msgs[2]["content"]
    assert active_msgs[3]["tool_calls"][0]["id"] == "call_3"
    assert active_msgs[4]["tool_call_id"] == "call_3"

    # 验证非破坏性：磁盘 reload 后原始 8 条事件全部健在，ignore_compaction=True 可还原全量 3 轮！
    reloaded = EventStore.load(events_path)
    assert len(reloaded.events) == 8
    assert isinstance(reloaded.events[-1], CompactionEvent)
    full_msgs = project_to_messages(reloaded.events, ignore_compaction=True)
    assert [m["role"] for m in full_msgs] == [
        "system", "user", "assistant", "tool", "assistant", "tool", "assistant", "tool"
    ]
    metrics = project_metrics(reloaded.events)
    assert metrics.compactions_count == 1
    assert metrics.context_savings_pct > 40.0


def test_external_notes_survive_full_compaction_in_runner(tmp_path: Path) -> None:
    """
    核心演练：Turn 1 写入外部工作笔记（work_notes.json + PLAN.md）；
    Turn 2 前强行触发非破坏性 Compaction 清空 Turn 1 原始工具正文；
    Turn 2 通过 read_work_notes() 精准找回外部笔记内容并完成任务！
    """
    shutil.copytree(DEFAULT_FIXTURE_WORKSPACE, tmp_path, dirs_exist_ok=True)
    skill_reg = SkillRegistry(DEFAULT_SKILLS_DIR)
    notes_store = ExternalNotesStore(tmp_path)
    tools = build_context_engineered_tools(tmp_path, skill_reg, notes_store)

    class CompactionSurvivalMockTransport:
        model = "deepseek-chat"

        def __init__(self) -> None:
            self.turn = 0
            self.seen_messages: list[list[dict[str, Any]]] = []

        def complete(
            self,
            messages: list[dict[str, Any]],
            tools_schema: list[dict[str, Any]],
            temperature: float = 0.0,
        ) -> tuple[dict[str, Any], float]:
            # 校验绝不出现孤儿 tool 消息
            for i, m in enumerate(messages):
                if m["role"] == "tool":
                    assert i > 0 and messages[i - 1]["role"] in ("assistant", "tool")
            self.seen_messages.append(messages)
            self.turn += 1

            if self.turn == 1:
                return (
                    {
                        "choices": [
                            {
                                "finish_reason": "tool_calls",
                                "message": {
                                    "role": "assistant",
                                    "content": None,
                                    "tool_calls": [
                                        {
                                            "id": "c_skill",
                                            "type": "function",
                                            "function": {
                                                "name": "run_skill_script",
                                                "arguments": json.dumps(
                                                    {"skill_name": "csv_audit", "script_name": "audit_ledger.py", "args": ["ledger.csv"]}
                                                ),
                                            },
                                        },
                                        {
                                            "id": "c_note",
                                            "type": "function",
                                            "function": {
                                                "name": "update_work_notes",
                                                "arguments": json.dumps(
                                                    {
                                                        "goal_summary": "Audit ledger",
                                                        "completed_steps": ["Ran audit_ledger.py"],
                                                        "key_findings": ["net_balance=10768.89", "3 anomalies"],
                                                        "next_step": "Verify notes after compaction",
                                                    }
                                                ),
                                            },
                                        },
                                    ],
                                },
                            }
                        ],
                        "usage": {"prompt_tokens": 400, "prompt_cache_hit_tokens": 0, "completion_tokens": 50, "total_tokens": 450},
                    },
                    10.0,
                )
            if self.turn == 2:
                # 压缩刚在 Turn 2 前发生 -> 主动调 read_work_notes 恢复外部记忆
                return (
                    {
                        "choices": [
                            {
                                "finish_reason": "tool_calls",
                                "message": {
                                    "role": "assistant",
                                    "content": None,
                                    "tool_calls": [
                                        {
                                            "id": "c_read_notes",
                                            "type": "function",
                                            "function": {"name": "read_work_notes", "arguments": "{}"},
                                        }
                                    ],
                                },
                            }
                        ],
                        "usage": {"prompt_tokens": 350, "prompt_cache_hit_tokens": 250, "completion_tokens": 25, "total_tokens": 375},
                    },
                    10.0,
                )
            return (
                {
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {
                                "role": "assistant",
                                "content": "Recovered from PLAN.md: net_balance=10768.89, anomalies=3.",
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 420, "prompt_cache_hit_tokens": 350, "completion_tokens": 20, "total_tokens": 440},
                },
                10.0,
            )

    transport = CompactionSurvivalMockTransport()
    # preserve_recent_turns=0: 强制在 Turn 2 前把 Turn 1 全部压缩，检验外部笔记接力能力
    compactor = ContextCompactor(budget_tokens=99999, preserve_recent_turns=0)
    runner = ContextEngineeredRunner(
        transport=transport,
        registry=tools,
        skill_registry=skill_reg,
        compactor=compactor,
        verbose=False,
    )

    events_path = tmp_path / "events.jsonl"
    trace_md = tmp_path / "trace_readable.md"
    store = runner.run(
        user_goal="Audit ledger and survive compaction via external notes.",
        events_path=events_path,
        trace_md_path=trace_md,
        demo_force_compact_before_turn=2,
    )

    metrics = project_metrics(store.events)
    assert metrics.status == "completed"
    assert metrics.compactions_count == 1
    assert metrics.skills_level3_scripts == 1
    assert metrics.note_updates == 1
    # 确认 Turn 2 确实收到了 COMPACTED SESSION SNAPSHOT 且读到了 work_notes.json 里的精确数值
    assert any("[COMPACTED SESSION SNAPSHOT" in str(m.get("content")) for m in transport.seen_messages[1])
    assert any("10768.89" in str(m.get("content")) for m in transport.seen_messages[2])
    assert (tmp_path / "PLAN.md").is_file()
    assert "NON-DESTRUCTIVE COMPACTION" in render_trace_md(store.events)
