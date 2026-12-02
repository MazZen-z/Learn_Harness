"""
Lab 03 · Module 4B: Poka-Yoke ACI 工具集（实验组 B —— 生产级防呆与高信噪比诊断）

四大核心防呆（Poka-Yoke）机制：
  1. 无状态规范路径 + 模糊纠偏：彻底取消 cd；任何路径都以沙箱根为基准，
     拼错文件名时自动用 difflib 给出最接近的真实路径候选。
  2. 内容寻址 + 事务级语法门禁（patch_file）：
     按唯一 exact old_text 替换（彻底免疫多处修改导致的行号漂移）；
     写盘前对 .py 文件执行 ast.parse() 预检，语法有误立即自动回滚（SYNTAX_ROLLBACK）
     并精准指出报错行号，绝不把损坏文件留到磁盘。
  3. 结构化高信噪比诊断蒸馏（run_tests_structured）：
     剥离上百行无用 setup/INFO 日志与 ANSI 控制符，仅提炼失败测试名、断言行、
     关键错误摘要与定位提示，压缩 ~80%–95% 原始噪声。
  4. 带行号视图与单次文件树（list_files / read_file）：减少来回翻目录轮次。
"""

from __future__ import annotations

import ast
import difflib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from labs.lab03_aci_recovery.naive_tools import ToolRegistry, ToolSpec

ANSI_RE = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")
NOISE_LINE_RE = re.compile(r"^\[(?:DEBUG|INFO|TELEMETRY|SETUP|PERF)\b", re.IGNORECASE)


def distill_pytest_output(raw_output: str, returncode: int) -> str:
    """
    确定性诊断蒸馏器（对应 UE 规范里的 ubt_verifier 结构化报错提取）：
    把冗长的原始测试日志压缩成高信噪比结构化诊断 JSON/摘要。
    """
    cleaned = ANSI_RE.sub("", raw_output)
    lines = cleaned.splitlines()

    failed_tests: list[str] = []
    error_highlights: list[str] = []
    file_locations: list[str] = []
    summary_line = ""

    for line in lines:
        s = line.strip()
        if not s or NOISE_LINE_RE.match(s):
            continue
        if s.startswith("FAILED "):
            failed_tests.append(s)
        elif s.startswith("E   ") or "AssertionError" in s or "Error:" in s:
            if len(error_highlights) < 8:
                error_highlights.append(s)
        elif re.match(r"^[\w\\/\.-]+\.py:\d+:", s):
            if len(file_locations) < 6:
                file_locations.append(s)
        if re.search(r"\b(\d+ passed|\d+ failed|\d+ error)\b", s) and (" in " in s):
            summary_line = s.strip("= ")

    if returncode == 0:
        payload = {
            "status": "PASSED",
            "summary": summary_line or "All requested tests passed.",
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)

    payload = {
        "status": "FAILED",
        "exit_code": returncode,
        "summary": summary_line or "pytest failed",
        "failed_tests": failed_tests[:6],
        "locations": file_locations,
        "assertion_highlights": error_highlights,
        "next_action_hint": (
            "Read the referenced file/line in 'locations' with read_file, "
            "compare against 'assertion_highlights', and apply a targeted patch_file."
        ),
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def build_poka_yoke_tools(workspace_root: Path) -> ToolRegistry:
    """实验组 B：无状态规范路径 + 拼写提示 + AST 事务级 patch_file + 结构化蒸馏测试工具。"""
    root = workspace_root.resolve()
    registry = ToolRegistry()

    def _all_workspace_files() -> list[str]:
        files: list[str] = []
        for p in sorted(root.rglob("*")):
            if p.is_file() and "__pycache__" not in p.parts and ".pytest_cache" not in p.parts:
                files.append(p.relative_to(root).as_posix())
        return files

    def _safe_resolve(canonical_path: str) -> tuple[Path | None, str | None]:
        norm = canonical_path.replace("\\", "/").lstrip("./")
        target = (root / norm).resolve()
        if not target.is_relative_to(root):
            return None, (
                f"ERROR: Path '{canonical_path}' escapes sandbox root. "
                "Use workspace-relative paths returned by list_files."
            )
        if not target.exists():
            candidates = _all_workspace_files()
            close = difflib.get_close_matches(norm, candidates, n=3, cutoff=0.4)
            hint = f" Did you mean: {close}?" if close else f" Valid files: {candidates[:12]}"
            return None, f"ERROR: File not found: '{canonical_path}'.{hint}"
        return target, None

    def list_files(args: dict[str, Any]) -> tuple[str, int, bool]:
        prefix = str(args.get("subdir", ".")).replace("\\", "/").strip("./")
        all_files = _all_workspace_files()
        if prefix:
            filtered = [f for f in all_files if f.startswith(prefix + "/") or f == prefix]
        else:
            filtered = all_files
        out = "\n".join(filtered) if filtered else "(no matching files)"
        return out, len(out), False

    def read_file(args: dict[str, Any]) -> tuple[str, int, bool]:
        target, err = _safe_resolve(args["path"])
        if err or target is None:
            msg = err or "ERROR: invalid path"
            return msg, len(msg), True
        if not target.is_file():
            msg = f"ERROR: '{args['path']}' is a directory, not a file. Use list_files."
            return msg, len(msg), True

        all_lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        total = len(all_lines)
        start = max(1, int(args.get("start_line", 1)))
        end = max(start, min(total, int(args.get("end_line", start + 149))))
        sliced = all_lines[start - 1 : end]
        numbered = [f"{i:4d} | {line}" for i, line in enumerate(sliced, start=start)]
        out = f"# {target.relative_to(root).as_posix()} (lines {start}-{end} of {total})\n" + "\n".join(numbered)
        return out, len(out), False

    def patch_file(args: dict[str, Any]) -> tuple[str, int, bool]:
        """
        防呆编辑工具：
          1. 内容寻址（唯一 exact old_text），彻底免疫多处修改时的行号漂移；
          2. 事务级 AST 门禁：.py 文件在落盘前执行 ast.parse()，语法有误直接回滚。
        """
        target, err = _safe_resolve(args["path"])
        if err or target is None:
            msg = err or "ERROR: invalid path"
            return msg, len(msg), True
        if not target.is_file():
            msg = f"ERROR: '{args['path']}' is not a file."
            return msg, len(msg), True

        old_text = str(args["old_text"])
        new_text = str(args["new_text"])
        if not old_text:
            msg = "ERROR: 'old_text' must be non-empty."
            return msg, len(msg), True

        original = target.read_text(encoding="utf-8")
        count = original.count(old_text)
        if count == 0:
            msg = (
                f"ERROR: old_text not found in '{args['path']}'. "
                "Call read_file on the target region to copy exact text and indentation."
            )
            return msg, len(msg), True
        if count > 1:
            msg = (
                f"ERROR: AMBIGUOUS_MATCH — old_text matched {count} locations in '{args['path']}'. "
                "Include 2-3 surrounding lines so the match is unique."
            )
            return msg, len(msg), True

        candidate = original.replace(old_text, new_text, 1)

        # 事务级语法预检（C++ 类比：提交前自动跑编译器语法检查，失败回滚）
        if target.suffix == ".py":
            try:
                ast.parse(candidate, filename=target.name)
            except SyntaxError as e:
                msg = (
                    f"ERROR: SYNTAX_ROLLBACK in '{args['path']}' at line {e.lineno}: {e.msg}. "
                    "File was NOT modified (rolled back cleanly). Fix indentation/syntax and retry."
                )
                return msg, len(msg), True

        target.write_text(candidate, encoding="utf-8")
        out = f"OK: Atomically patched '{target.relative_to(root).as_posix()}' (syntax check passed)."
        return out, len(out), False

    def run_tests_structured(args: dict[str, Any]) -> tuple[str, int, bool]:
        """执行 pytest，并将原始高噪声日志蒸馏为高信噪比结构化诊断。"""
        target_expr = str(args.get("target", "")).strip()
        # 与 Naive 保持相同的被测日志输出（-vv -s 同样会产生噪声），但在 ACI 层完成蒸馏！
        cmd = [sys.executable, "-m", "pytest", "-vv", "-s", "--tb=short"]
        if target_expr:
            cmd.append(target_expr)
        proc = subprocess.run(cmd, cwd=root, capture_output=True, text=True, timeout=30)
        raw = (proc.stdout + "\n" + proc.stderr).strip()
        distilled = distill_pytest_output(raw, proc.returncode)
        return distilled, len(raw), (proc.returncode != 0)

    registry.register(
        ToolSpec(
            name="list_files",
            description="List all workspace-relative file paths (stateless; no cd needed).",
            parameters={
                "type": "object",
                "properties": {
                    "subdir": {
                        "type": "string",
                        "description": "Optional relative subdirectory filter, e.g. 'src' or 'tests'.",
                    }
                },
                "required": [],
            },
            handler=list_files,
        )
    )
    registry.register(
        ToolSpec(
            name="read_file",
            description="Read a numbered 1-based line range from a workspace-relative file.",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Workspace-relative path, e.g. 'src/pricing/engine.py'."},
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
            name="patch_file",
            description=(
                "Atomically replace one unique exact text block in a workspace-relative file. "
                "Automatically validates Python syntax and rolls back on SyntaxError."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Workspace-relative file path."},
                    "old_text": {"type": "string", "description": "Exact unique snippet to replace."},
                    "new_text": {"type": "string", "description": "Replacement code snippet."},
                },
                "required": ["path", "old_text", "new_text"],
            },
            handler=patch_file,
        )
    )
    registry.register(
        ToolSpec(
            name="run_tests_structured",
            description="Run pytest and return structured high-SNR failure diagnostics (noise filtered).",
            parameters={
                "type": "object",
                "properties": {
                    "target": {
                        "type": "string",
                        "description": "Optional pytest file or nodeid, e.g. 'tests/test_pricing.py'.",
                    }
                },
                "required": [],
            },
            handler=run_tests_structured,
        )
    )
    return registry
