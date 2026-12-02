"""
Lab 04 · Module 5: 结构化外部笔记引擎（Structured External Note-Taking）

核心工程目的（对抗长程失忆）：
  把“工作进度、已完成步骤、关键发现与下一步计划”持久化到上下文窗口之外
  （work_notes.json + 自动同步人类可读 PLAN.md）。
  即使因为 Compaction 或跨会话重启清空了短期对话历史，Agent 只需调用一次
  read_work_notes() 就能瞬间找回精确工作进度并继续推进，绝不重复返工。
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, Field


class WorkNotesState(BaseModel):
    goal_summary: str = ""
    completed_steps: list[str] = Field(default_factory=list)
    key_findings: list[str] = Field(default_factory=list)
    files_modified: list[str] = Field(default_factory=list)
    next_step: str = ""


class ExternalNotesStore:
    def __init__(self, workspace_root: Path) -> None:
        self.root = workspace_root.resolve()
        self.json_path = self.root / "work_notes.json"
        self.plan_md_path = self.root / "PLAN.md"

    def read(self) -> WorkNotesState:
        if not self.json_path.is_file():
            return WorkNotesState()
        return WorkNotesState.model_validate_json(self.json_path.read_text(encoding="utf-8"))

    def write(self, state: WorkNotesState) -> WorkNotesState:
        self.json_path.write_text(state.model_dump_json(indent=2), encoding="utf-8")
        self.plan_md_path.write_text(self._render_plan_md(state), encoding="utf-8")
        return state

    @staticmethod
    def _render_plan_md(state: WorkNotesState) -> str:
        lines = [
            "# External Work Plan (`PLAN.md`)",
            "",
            f"**Goal:** {state.goal_summary or '(not set)'}",
            "",
            "## Completed Steps",
        ]
        if state.completed_steps:
            lines.extend(f"- [x] {s}" for s in state.completed_steps)
        else:
            lines.append("- (none yet)")

        lines.extend(["", "## Key Findings"])
        if state.key_findings:
            lines.extend(f"- {f}" for f in state.key_findings)
        else:
            lines.append("- (none yet)")

        lines.extend(["", "## Files Modified"])
        if state.files_modified:
            lines.extend(f"- `{p}`" for p in state.files_modified)
        else:
            lines.append("- (none yet)")

        lines.extend(["", "## Next Step", f"- [ ] {state.next_step or '(done)'}", ""])
        return "\n".join(lines)
