"""
Lab 04 · Module 6: 集成文件系统 + 3-Tier Skills + 外部笔记的工具注册表

工具清单（保持有序注册，稳定 Prefix KV Cache）：
  - list_files / read_file / write_file (沙箱文件操作)
  - load_skill(name)                    (Skills Level 2: 按需载入 SKILL.md)
  - run_skill_script(skill, script, args) (Skills Level 3: 卸载确定性脚本)
  - read_work_notes / update_work_notes (结构化外部笔记 PLAN.md / work_notes.json)
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from labs.lab04_context_skills.memory_notes import ExternalNotesStore, WorkNotesState
from labs.lab04_context_skills.skills import SkillRegistry


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[[dict[str, Any]], tuple[str, bool, dict[str, Any] | None]]

    def to_wire_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


@dataclass(frozen=True)
class ToolExecResult:
    output: str
    is_error: bool
    duration_ms: float
    meta: dict[str, Any] | None = None


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        self._tools[spec.name] = spec

    def wire_schemas(self) -> list[dict[str, Any]]:
        return [s.to_wire_schema() for s in self._tools.values()]

    def dispatch(self, name: str, raw_arguments: str) -> ToolExecResult:
        t0 = time.perf_counter()
        spec = self._tools.get(name)
        if spec is None:
            return ToolExecResult(
                f"ERROR: Unknown tool '{name}'. Available: {list(self._tools.keys())}",
                True,
                round((time.perf_counter() - t0) * 1000, 1),
            )
        try:
            args = json.loads(raw_arguments) if raw_arguments.strip() else {}
            if not isinstance(args, dict):
                return ToolExecResult(
                    f"ERROR: Tool arguments must be a JSON object, got {type(args).__name__}.",
                    True,
                    round((time.perf_counter() - t0) * 1000, 1),
                )
        except json.JSONDecodeError as e:
            return ToolExecResult(
                f"ERROR: Invalid JSON arguments for '{name}': {e}",
                True,
                round((time.perf_counter() - t0) * 1000, 1),
            )

        try:
            out, is_err, meta = spec.handler(args)
            return ToolExecResult(
                output=out,
                is_error=is_err,
                duration_ms=round((time.perf_counter() - t0) * 1000, 1),
                meta=meta,
            )
        except Exception as e:
            return ToolExecResult(
                f"ERROR executing '{name}': {type(e).__name__}: {e}",
                True,
                round((time.perf_counter() - t0) * 1000, 1),
            )


def build_context_engineered_tools(
    workspace_root: Path,
    skill_registry: SkillRegistry,
    notes_store: ExternalNotesStore,
) -> ToolRegistry:
    root = workspace_root.resolve()
    reg = ToolRegistry()

    def _safe_path(rel_path: str) -> Path:
        target = (root / rel_path.replace("\\", "/").lstrip("./")).resolve()
        if not target.is_relative_to(root):
            raise PermissionError(f"Path escapes sandbox root: {rel_path}")
        return target

    def list_files(args: dict[str, Any]) -> tuple[str, bool, dict[str, Any] | None]:
        files = [
            p.relative_to(root).as_posix()
            for p in sorted(root.rglob("*"))
            if p.is_file() and "__pycache__" not in p.parts
        ]
        return ("\n".join(files) if files else "(empty workspace)"), False, None

    def read_file(args: dict[str, Any]) -> tuple[str, bool, dict[str, Any] | None]:
        target = _safe_path(args["path"])
        if not target.is_file():
            return f"ERROR: File not found: '{args['path']}'. Call list_files to check paths.", True, None
        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        start = max(1, int(args.get("start_line", 1)))
        end = max(start, min(len(lines), int(args.get("end_line", start + 99))))
        numbered = [f"{i:4d} | {ln}" for i, ln in enumerate(lines[start - 1 : end], start=start)]
        header = f"# {target.relative_to(root).as_posix()} (lines {start}-{end} of {len(lines)})\n"
        return header + "\n".join(numbered), False, None

    def write_file(args: dict[str, Any]) -> tuple[str, bool, dict[str, Any] | None]:
        target = _safe_path(args["path"])
        target.parent.mkdir(parents=True, exist_ok=True)
        content = str(args["content"])
        target.write_text(content, encoding="utf-8")
        return f"OK: Wrote {len(content)} chars to '{target.relative_to(root).as_posix()}'.", False, None

    def load_skill(args: dict[str, Any]) -> tuple[str, bool, dict[str, Any] | None]:
        name = str(args["name"]).strip()
        out, is_err = skill_registry.load_level2(name)
        meta = (
            {"event_kind": "skill_loaded", "skill_name": name, "tier": "level2_instructions", "detail": "SKILL.md"}
            if not is_err
            else None
        )
        return out, is_err, meta

    def run_skill_script(args: dict[str, Any]) -> tuple[str, bool, dict[str, Any] | None]:
        skill_name = str(args["skill_name"]).strip()
        script_name = str(args["script_name"]).strip()
        script_args = [str(a) for a in (args.get("args") or [])]
        out, is_err = skill_registry.run_level3_script(skill_name, script_name, script_args, root)
        meta = (
            {
                "event_kind": "skill_loaded",
                "skill_name": skill_name,
                "tier": "level3_script",
                "detail": f"{script_name} {' '.join(script_args)}".strip(),
            }
            if not is_err
            else None
        )
        return out, is_err, meta

    def read_work_notes(args: dict[str, Any]) -> tuple[str, bool, dict[str, Any] | None]:
        state = notes_store.read()
        return state.model_dump_json(indent=2), False, None

    def update_work_notes(args: dict[str, Any]) -> tuple[str, bool, dict[str, Any] | None]:
        current = notes_store.read()
        new_state = WorkNotesState(
            goal_summary=str(args.get("goal_summary", current.goal_summary)),
            completed_steps=list(args.get("completed_steps", current.completed_steps)),
            key_findings=list(args.get("key_findings", current.key_findings)),
            files_modified=list(args.get("files_modified", current.files_modified)),
            next_step=str(args.get("next_step", current.next_step)),
        )
        notes_store.write(new_state)
        meta = {
            "event_kind": "note_updated",
            "completed_count": len(new_state.completed_steps),
            "next_step": new_state.next_step,
        }
        return "OK: Persisted work_notes.json and PLAN.md outside the context window.", False, meta

    reg.register(
        ToolSpec(
            name="list_files",
            description="List all files inside the sandbox workspace.",
            parameters={"type": "object", "properties": {}, "required": []},
            handler=list_files,
        )
    )
    reg.register(
        ToolSpec(
            name="read_file",
            description="Read a line range from a UTF-8 file in the workspace.",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "start_line": {"type": "integer"},
                    "end_line": {"type": "integer"},
                },
                "required": ["path"],
            },
            handler=read_file,
        )
    )
    reg.register(
        ToolSpec(
            name="write_file",
            description="Write UTF-8 text content to a workspace-relative file path.",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["path", "content"],
            },
            handler=write_file,
        )
    )
    reg.register(
        ToolSpec(
            name="load_skill",
            description="Level-2 Progressive Disclosure: load full SKILL.md SOP instructions for a matching skill.",
            parameters={
                "type": "object",
                "properties": {"name": {"type": "string", "description": "Skill name from the Level-1 index."}},
                "required": ["name"],
            },
            handler=load_skill,
        )
    )
    reg.register(
        ToolSpec(
            name="run_skill_script",
            description="Level-3 Script Offloading: execute a deterministic Python script bundled inside a skill.",
            parameters={
                "type": "object",
                "properties": {
                    "skill_name": {"type": "string"},
                    "script_name": {"type": "string"},
                    "args": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["skill_name", "script_name"],
            },
            handler=run_skill_script,
        )
    )
    reg.register(
        ToolSpec(
            name="read_work_notes",
            description="Read persisted external work notes (work_notes.json / PLAN.md) to recover progress after compaction.",
            parameters={"type": "object", "properties": {}, "required": []},
            handler=read_work_notes,
        )
    )
    reg.register(
        ToolSpec(
            name="update_work_notes",
            description="Persist structured progress (completed steps, key findings, next step) outside the context window.",
            parameters={
                "type": "object",
                "properties": {
                    "goal_summary": {"type": "string"},
                    "completed_steps": {"type": "array", "items": {"type": "string"}},
                    "key_findings": {"type": "array", "items": {"type": "string"}},
                    "files_modified": {"type": "array", "items": {"type": "string"}},
                    "next_step": {"type": "string"},
                },
                "required": ["completed_steps", "next_step"],
            },
            handler=update_work_notes,
        )
    )
    return reg
