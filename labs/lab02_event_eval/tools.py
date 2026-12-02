"""
Lab 02 · Module 3: Sandboxed Coding Tools & ToolRegistry

延续 Lab 01 的两个核心边界：
  1. Ordered Dict 注册表保证 tools[] 序列化顺序稳定（不击穿 Prefix KV Cache）
  2. Error-as-Observation：解析/权限/运行时错误全部转化为结构化文本返回，绝不崩溃主循环

新增面向代码修复评测任务的两个原子能力：
  - replace_in_file: 要求唯一精确文本块匹配（防行号错位）
  - run_pytest: 在当前沙箱内执行确定性单测，给 Agent 即时环境反馈
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[[dict[str, Any]], str]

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


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        self._tools[spec.name] = spec

    def wire_schemas(self) -> list[dict[str, Any]]:
        return [spec.to_wire_schema() for spec in self._tools.values()]

    def dispatch(self, name: str, raw_arguments: str) -> ToolExecResult:
        t0 = time.perf_counter()
        spec = self._tools.get(name)
        if spec is None:
            return ToolExecResult(
                output=(
                    f"ERROR: Unknown tool '{name}'. "
                    f"Available tools: {list(self._tools.keys())}"
                ),
                is_error=True,
                duration_ms=round((time.perf_counter() - t0) * 1000, 1),
            )

        try:
            args = json.loads(raw_arguments) if raw_arguments.strip() else {}
            if not isinstance(args, dict):
                return ToolExecResult(
                    output=f"ERROR: Tool arguments must be a JSON object, got {type(args).__name__}.",
                    is_error=True,
                    duration_ms=round((time.perf_counter() - t0) * 1000, 1),
                )
        except json.JSONDecodeError as e:
            return ToolExecResult(
                output=(
                    f"ERROR: Invalid JSON arguments for '{name}': {e}. "
                    f"Raw arguments: {raw_arguments!r}. Please fix the JSON and retry."
                ),
                is_error=True,
                duration_ms=round((time.perf_counter() - t0) * 1000, 1),
            )

        try:
            output = spec.handler(args)
            is_err = output.startswith("ERROR:")
            return ToolExecResult(
                output=output,
                is_error=is_err,
                duration_ms=round((time.perf_counter() - t0) * 1000, 1),
            )
        except Exception as e:
            return ToolExecResult(
                output=f"ERROR executing '{name}': {type(e).__name__}: {e}",
                is_error=True,
                duration_ms=round((time.perf_counter() - t0) * 1000, 1),
            )


def build_coding_sandbox_tools(workspace_root: Path) -> ToolRegistry:
    root = workspace_root.resolve()
    registry = ToolRegistry()

    def _safe_resolve(rel_path: str) -> Path:
        target = (root / rel_path).resolve()
        if not target.is_relative_to(root):
            raise PermissionError(f"Path escapes sandbox root: {rel_path}")
        return target

    def list_dir(args: dict[str, Any]) -> str:
        rel_path = args.get("path", ".")
        target = _safe_resolve(rel_path)
        if not target.is_dir():
            return f"ERROR: '{rel_path}' is not a directory. Try list_dir('.')."
        entries = sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name))
        lines = [
            f"{'[DIR] ' if p.is_dir() else '[FILE]'} {p.name}"
            for p in entries[:100]
        ]
        return "\n".join(lines) if lines else "(empty directory)"

    def read_file(args: dict[str, Any]) -> str:
        rel_path = args["path"]
        start_line = max(1, int(args.get("start_line", 1)))
        end_line = max(start_line, int(args.get("end_line", start_line + 149)))
        target = _safe_resolve(rel_path)
        if not target.is_file():
            return f"ERROR: File not found: '{rel_path}'. Use list_dir to inspect files."

        all_lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        total = len(all_lines)
        sliced = all_lines[start_line - 1 : end_line]
        numbered = [f"{i:4d} | {line}" for i, line in enumerate(sliced, start=start_line)]
        header = f"# {rel_path} (lines {start_line}-{min(end_line, total)} of {total})\n"
        return header + "\n".join(numbered)

    def replace_in_file(args: dict[str, Any]) -> str:
        rel_path = args["path"]
        old_text = args["old_text"]
        new_text = args["new_text"]
        target = _safe_resolve(rel_path)
        if not target.is_file():
            return f"ERROR: File not found: '{rel_path}'."
        if not old_text:
            return "ERROR: 'old_text' must be a non-empty exact snippet."

        content = target.read_text(encoding="utf-8")
        count = content.count(old_text)
        if count == 0:
            return (
                f"ERROR: 'old_text' not found in '{rel_path}'. "
                "Re-read the file with read_file to match exact whitespace and indentation."
            )
        if count > 1:
            return (
                f"ERROR: 'old_text' matched {count} locations in '{rel_path}'. "
                "Provide more surrounding lines so the match is unique."
            )

        updated = content.replace(old_text, new_text, 1)
        target.write_text(updated, encoding="utf-8")
        return f"OK: Successfully updated '{rel_path}' (1 replacement applied)."

    def run_pytest(args: dict[str, Any]) -> str:
        target_expr = str(args.get("target", "")).strip()
        cmd = [sys.executable, "-m", "pytest", "-q", "--tb=short"]
        if target_expr:
            cmd.append(target_expr)

        try:
            proc = subprocess.run(
                cmd,
                cwd=root,
                capture_output=True,
                text=True,
                timeout=30,
            )
        except subprocess.TimeoutExpired:
            return "ERROR: pytest timed out after 30s."

        combined = (proc.stdout + "\n" + proc.stderr).strip()
        if len(combined) > 3000:
            combined = combined[:3000] + "\n... [output truncated]"
        status = "PASSED" if proc.returncode == 0 else f"FAILED (exit={proc.returncode})"
        return f"pytest {status}\n{combined}"

    registry.register(
        ToolSpec(
            name="list_dir",
            description="List files and subdirectories under a relative sandbox path.",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative directory path, e.g. '.'."}
                },
                "required": ["path"],
            },
            handler=list_dir,
        )
    )
    registry.register(
        ToolSpec(
            name="read_file",
            description="Read a 1-based line range from a UTF-8 text file in the sandbox.",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative file path."},
                    "start_line": {"type": "integer", "description": "1-based start line (default 1)."},
                    "end_line": {"type": "integer", "description": "1-based inclusive end line."},
                },
                "required": ["path"],
            },
            handler=read_file,
        )
    )
    registry.register(
        ToolSpec(
            name="replace_in_file",
            description="Replace one unique exact text snippet in a sandbox file.",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative file path."},
                    "old_text": {"type": "string", "description": "Exact existing text to replace (must match once)."},
                    "new_text": {"type": "string", "description": "Replacement text."},
                },
                "required": ["path", "old_text", "new_text"],
            },
            handler=replace_in_file,
        )
    )
    registry.register(
        ToolSpec(
            name="run_pytest",
            description="Run pytest inside the sandbox to verify code behavior.",
            parameters={
                "type": "object",
                "properties": {
                    "target": {
                        "type": "string",
                        "description": "Optional pytest file or nodeid, e.g. 'test_bugs_suite.py::test_tiered_discount'.",
                    }
                },
                "required": [],
            },
            handler=run_pytest,
        )
    )
    return registry
