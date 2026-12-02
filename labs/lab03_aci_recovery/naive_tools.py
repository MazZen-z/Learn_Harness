"""
Lab 03 · Module 4A: Naive / Bad ACI 工具集（对照组 A —— 刻意复现四大经典翻车设计）

为什么很多团队觉得“模型变笨了”，其实 80% 死在下面 4 个糟糕的工具接口设计上：
  1. 有状态 change_dir (cd)：多轮之后模型极易忘记当前工作目录，频繁触发路径幻觉。
  2. 按行号替换 edit_lines(start, end)：改完第一处 Bug 后行号整体偏移，改第二处必错位。
  3. 无语法保护直接覆写：一旦缩进或括号写错，坏文件直接落盘污染后续全部工具调用。
  4. 原始测试输出不裁剪：把上百行无用 setup/INFO 日志、ANSI 颜色码原样塞进上下文，
     稀释注意力并成倍浪费 Token。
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
    handler: Callable[[dict[str, Any]], tuple[str, int, bool]]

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
    raw_chars: int
    delivered_chars: int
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
            msg = f"ERROR: Unknown tool '{name}'. Available: {list(self._tools.keys())}"
            return ToolExecResult(msg, len(msg), len(msg), True, round((time.perf_counter() - t0) * 1000, 1))

        try:
            args = json.loads(raw_arguments) if raw_arguments.strip() else {}
            if not isinstance(args, dict):
                msg = f"ERROR: Tool arguments must be a JSON object, got {type(args).__name__}."
                return ToolExecResult(msg, len(msg), len(msg), True, round((time.perf_counter() - t0) * 1000, 1))
        except json.JSONDecodeError as e:
            msg = f"ERROR: Invalid JSON arguments for '{name}': {e}"
            return ToolExecResult(msg, len(msg), len(msg), True, round((time.perf_counter() - t0) * 1000, 1))

        try:
            delivered, raw_len, is_err = spec.handler(args)
            return ToolExecResult(
                output=delivered,
                raw_chars=raw_len,
                delivered_chars=len(delivered),
                is_error=is_err,
                duration_ms=round((time.perf_counter() - t0) * 1000, 1),
            )
        except Exception as e:
            msg = f"ERROR: {type(e).__name__}: {e}"
            return ToolExecResult(msg, len(msg), len(msg), True, round((time.perf_counter() - t0) * 1000, 1))


def build_naive_tools(workspace_root: Path) -> ToolRegistry:
    """对照组 A：有状态 cwd + 按行号编辑 + 无语法回滚 + 原始高噪声测试输出。"""
    root = workspace_root.resolve()
    state = {"cwd": root}  # 刻意设计：有状态目录切换，制造多轮上下文漂移风险
    registry = ToolRegistry()

    def _resolve_from_cwd(rel_path: str) -> Path:
        target = (state["cwd"] / rel_path).resolve()
        if not target.is_relative_to(root):
            raise PermissionError(f"Escapes sandbox: {rel_path}")
        return target

    def change_dir(args: dict[str, Any]) -> tuple[str, int, bool]:
        target = _resolve_from_cwd(args["path"])
        if not target.is_dir():
            msg = "Error: not a directory"  # 故意给低信噪比报错
            return msg, len(msg), True
        state["cwd"] = target
        msg = "ok"  # 故意不回显当前所在绝对/相对路径
        return msg, len(msg), False

    def list_dir(args: dict[str, Any]) -> tuple[str, int, bool]:
        rel = args.get("path", ".")
        target = _resolve_from_cwd(rel)
        if not target.is_dir():
            msg = "Error: cannot list"
            return msg, len(msg), True
        out = "\n".join(sorted(p.name for p in target.iterdir()))
        return out, len(out), False

    def read_file(args: dict[str, Any]) -> tuple[str, int, bool]:
        target = _resolve_from_cwd(args["path"])
        if not target.is_file():
            msg = f"FileNotFoundError: {args['path']}"
            return msg, len(msg), True
        # 故意不带行号、不分页直接吐全文
        text = target.read_text(encoding="utf-8", errors="replace")
        return text, len(text), False

    def edit_lines(args: dict[str, Any]) -> tuple[str, int, bool]:
        """反面教材：按 1-based 行号区间替换，无 AST 语法校验，无事务回滚。"""
        target = _resolve_from_cwd(args["path"])
        if not target.is_file():
            msg = f"FileNotFoundError: {args['path']}"
            return msg, len(msg), True
        start = int(args["start_line"])
        end = int(args["end_line"])
        replacement = str(args["new_content"])
        lines = target.read_text(encoding="utf-8").splitlines()
        if start < 1 or end < start or start > len(lines) + 1:
            msg = "Error: invalid line range"
            return msg, len(msg), True
        rep_lines = replacement.splitlines()
        new_lines = lines[: start - 1] + rep_lines + lines[end:]
        # 危险：即使破坏了缩进/语法也直接写盘，不校验不回滚
        target.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
        msg = "edited"
        return msg, len(msg), False

    def run_pytest_raw(args: dict[str, Any]) -> tuple[str, int, bool]:
        """反面教材：开启 -vv -s 把全部噪声日志与完整长堆栈原样塞回上下文。"""
        target_expr = str(args.get("target", "")).strip()
        cmd = [sys.executable, "-m", "pytest", "-vv", "-s", "--tb=long"]
        if target_expr:
            cmd.append(target_expr)
        proc = subprocess.run(cmd, cwd=root, capture_output=True, text=True, timeout=30)
        raw = (proc.stdout + "\n" + proc.stderr).strip()
        return raw, len(raw), (proc.returncode != 0)

    registry.register(
        ToolSpec(
            name="change_dir",
            description="Change current working directory.",
            parameters={
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
            handler=change_dir,
        )
    )
    registry.register(
        ToolSpec(
            name="list_dir",
            description="List entries in a directory relative to current working directory.",
            parameters={
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": [],
            },
            handler=list_dir,
        )
    )
    registry.register(
        ToolSpec(
            name="read_file",
            description="Read a file relative to current working directory.",
            parameters={
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
            handler=read_file,
        )
    )
    registry.register(
        ToolSpec(
            name="edit_lines",
            description="Replace 1-based line range [start_line, end_line] in a file.",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "start_line": {"type": "integer"},
                    "end_line": {"type": "integer"},
                    "new_content": {"type": "string"},
                },
                "required": ["path", "start_line", "end_line", "new_content"],
            },
            handler=edit_lines,
        )
    )
    registry.register(
        ToolSpec(
            name="run_pytest_raw",
            description="Run pytest and return raw stdout/stderr.",
            parameters={
                "type": "object",
                "properties": {"target": {"type": "string"}},
                "required": [],
            },
            handler=run_pytest_raw,
        )
    )
    return registry
