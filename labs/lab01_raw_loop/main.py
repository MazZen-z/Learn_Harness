"""
Lab 01: 裸 HTTP 协议最小 Agent Loop (DeepSeek API)

运行示例:
  uv run python labs/lab01_raw_loop/main.py
  uv run python labs/lab01_raw_loop/main.py --model deepseek-reasoner
  uv run python labs/lab01_raw_loop/main.py --demo-break-cache
"""

from __future__ import annotations

import argparse
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import httpx

try:
    from dotenv import load_dotenv
except ImportError:  # 允许仅安装 httpx 的极简环境运行
    load_dotenv = None


REPO_ROOT = Path(__file__).resolve().parents[2]


# =============================================================================
# 1. WireTracer: 协议层无损抓包（从第一天养成 Model-Visible Means Logged 习惯）
# =============================================================================
class WireTracer:
    def __init__(self, trace_path: Path) -> None:
        self.trace_path = trace_path
        self.trace_path.parent.mkdir(parents=True, exist_ok=True)
        self.trace_path.write_text("", encoding="utf-8")

    def log_turn(
        self,
        turn: int,
        request_payload: dict[str, Any],
        response_payload: dict[str, Any],
        latency_ms: float,
    ) -> None:
        record = {
            "turn": turn,
            "latency_ms": round(latency_ms, 1),
            "request": request_payload,
            "response": response_payload,
        }
        with self.trace_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

        usage = response_payload.get("usage", {})
        choice = response_payload["choices"][0]
        tool_calls = choice["message"].get("tool_calls") or []
        print(
            f"[Turn {turn:02d}] finish={choice['finish_reason']:<10} "
            f"tools={len(tool_calls)} | "
            f"prompt={usage.get('prompt_tokens', 0):<5} "
            f"(hit={usage.get('prompt_cache_hit_tokens', 0)}, "
            f"miss={usage.get('prompt_cache_miss_tokens', 0)}) | "
            f"out={usage.get('completion_tokens', 0):<4} | "
            f"{latency_ms:.0f}ms"
        )


# =============================================================================
# 2. ToolRegistry: Schema 声明、沙箱路径边界、统一异常兜底 (Error-as-Observation)
# =============================================================================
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


class ToolRegistry:
    def __init__(self) -> None:
        # Python 3.7+ dict 保持插入顺序，确保每轮 tools[] 序列化稳定，不破坏 KV Cache
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        self._tools[spec.name] = spec

    def wire_schemas(self) -> list[dict[str, Any]]:
        return [spec.to_wire_schema() for spec in self._tools.values()]

    def dispatch(self, name: str, raw_arguments: str) -> str:
        """核心异常边界：无论 JSON 解析失败、未知工具还是运行时异常，绝不崩溃主循环。"""
        spec = self._tools.get(name)
        if spec is None:
            return (
                f"ERROR: Unknown tool '{name}'. "
                f"Available tools: {list(self._tools.keys())}"
            )

        try:
            args = json.loads(raw_arguments) if raw_arguments.strip() else {}
            if not isinstance(args, dict):
                return f"ERROR: Tool arguments must be a JSON object, got {type(args).__name__}."
        except json.JSONDecodeError as e:
            return (
                f"ERROR: Invalid JSON arguments for '{name}': {e}. "
                f"Raw arguments were: {raw_arguments!r}. Please fix the JSON and retry."
            )

        try:
            return spec.handler(args)
        except Exception as e:
            return f"ERROR executing '{name}': {type(e).__name__}: {e}"


# =============================================================================
# 3. 最小只读文件系统工具（内置目录越界防护）
# =============================================================================
def build_readonly_fs_tools(workspace_root: Path) -> ToolRegistry:
    root = workspace_root.resolve()
    registry = ToolRegistry()

    def _safe_resolve(rel_path: str) -> Path:
        target = (root / rel_path).resolve()
        if not target.is_relative_to(root):
            raise PermissionError(f"Path escapes workspace root: {rel_path}")
        return target

    def list_dir(args: dict[str, Any]) -> str:
        rel_path = args.get("path", ".")
        target = _safe_resolve(rel_path)
        if not target.is_dir():
            return f"ERROR: '{rel_path}' is not a directory. Check path with list_dir('.')."
        entries = sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name))
        lines = [
            f"{'[DIR] ' if p.is_dir() else '[FILE]'} {p.name}"
            for p in entries[:100]
        ]
        suffix = f"\n... ({len(entries) - 100} more entries truncated)" if len(entries) > 100 else ""
        return "\n".join(lines) + suffix if lines else "(empty directory)"

    def read_file(args: dict[str, Any]) -> str:
        rel_path = args["path"]
        start_line = max(1, int(args.get("start_line", 1)))
        end_line = max(start_line, int(args.get("end_line", start_line + 119)))
        target = _safe_resolve(rel_path)
        if not target.is_file():
            return f"ERROR: File not found: '{rel_path}'. Use list_dir to verify exact filename."

        all_lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        total = len(all_lines)
        sliced = all_lines[start_line - 1 : end_line]
        numbered = [f"{i:4d} | {line}" for i, line in enumerate(sliced, start=start_line)]
        header = f"# {rel_path} (lines {start_line}-{min(end_line, total)} of {total})\n"
        return header + "\n".join(numbered)

    registry.register(
        ToolSpec(
            name="list_dir",
            description="List files and subdirectories under a relative workspace path.",
            parameters={
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Relative directory path, e.g. '.' or 'labs'.",
                    }
                },
                "required": ["path"],
            },
            handler=list_dir,
        )
    )
    registry.register(
        ToolSpec(
            name="read_file",
            description="Read a line range from a UTF-8 text file inside the workspace.",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative file path."},
                    "start_line": {"type": "integer", "description": "1-based start line (default 1)."},
                    "end_line": {"type": "integer", "description": "1-based inclusive end line (default start+119)."},
                },
                "required": ["path"],
            },
            handler=read_file,
        )
    )
    return registry


# =============================================================================
# 4. DeepSeekTransport + AgentLoop: 极薄传输层与确定性主循环
# =============================================================================
class DeepSeekTransport:
    def __init__(self, api_key: str, model: str, base_url: str = "https://api.deepseek.com") -> None:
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
    ) -> tuple[dict[str, Any], dict[str, Any], float]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "tools": tools,
        }
        if "reasoner" not in self.model:
            payload["temperature"] = temperature

        t0 = time.perf_counter()
        resp = self._client.post(self.url, json=payload)
        latency_ms = (time.perf_counter() - t0) * 1000
        if resp.status_code != 200:
            raise RuntimeError(f"DeepSeek API HTTP {resp.status_code}: {resp.text}")
        return payload, resp.json(), latency_ms


def run_agent_loop(
    user_goal: str,
    transport: DeepSeekTransport,
    registry: ToolRegistry,
    tracer: WireTracer,
    max_turns: int = 10,
    demo_break_cache: bool = False,
    demo_drop_reasoning: bool = False,
) -> str:
    # 关键：system prompt 保持绝对静态，最大化 DeepSeek 前缀 KV Cache 命中率
    base_system_prompt = (
        "You are a precise code inspection agent. "
        "Use the provided filesystem tools to gather factual evidence before answering. "
        "Never guess file contents you have not read."
    )
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": base_system_prompt},
        {"role": "user", "content": user_goal},
    ]
    tool_schemas = registry.wire_schemas()

    for turn in range(1, max_turns + 1):
        # 实验 A 对照开关：每轮篡改前缀，亲眼观察 KV Cache 击穿
        if demo_break_cache:
            messages[0]["content"] = f"{base_system_prompt} [nonce_turn={turn}_{time.time_ns()}]"

        req_payload, resp_payload, latency_ms = transport.complete(messages, tool_schemas)
        tracer.log_turn(turn, req_payload, resp_payload, latency_ms)

        choice = resp_payload["choices"][0]
        finish_reason = choice["finish_reason"]
        assistant_msg: dict[str, Any] = dict(choice["message"])

        # 实验 B 对照开关：丢弃 reasoning_content，复现 deepseek-reasoner HTTP 400
        if demo_drop_reasoning:
            assistant_msg.pop("reasoning_content", None)

        # 关键：原样保留服务端返回的 assistant_msg（包含 tool_calls 与 reasoning_content）
        messages.append(assistant_msg)

        tool_calls = assistant_msg.get("tool_calls") or []
        if not tool_calls:
            if finish_reason == "length":
                return f"[TRUNCATED due to max_tokens]\n{assistant_msg.get('content', '')}"
            return assistant_msg.get("content") or ""

        # 严格配对不变量：每个 tool_call_id 必须产出一条对应的 role="tool" 消息
        for tc in tool_calls:
            fn_name = tc["function"]["name"]
            fn_args = tc["function"]["arguments"]
            print(f"   -> call {fn_name}({fn_args})")
            observation = registry.dispatch(fn_name, fn_args)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc["id"],
                    "content": observation,
                }
            )

    return f"[STOPPED] Reached max_turns={max_turns} without final resolution."


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Lab 01: Raw Protocol Agent Loop (DeepSeek API)")
    parser.add_argument(
        "--workspace",
        type=Path,
        default=None,
        help="Workspace directory exposed to read-only tools (default: TARGET_WORKSPACE or repo root).",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=None,
        help="DeepSeek model name (default: DEEPSEEK_MODEL or deepseek-chat).",
    )
    parser.add_argument(
        "--goal",
        type=str,
        default=(
            "Inspect this workspace directory, read the key source/config files you find, "
            "and summarize the repository structure and entry points with exact file citations."
        ),
        help="User task prompt.",
    )
    parser.add_argument("--max-turns", type=int, default=8, help="Circuit breaker max turns.")
    parser.add_argument(
        "--trace",
        type=Path,
        default=REPO_ROOT / "traces" / "lab01_wire.jsonl",
        help="Path to write raw wire trace JSONL.",
    )
    parser.add_argument(
        "--demo-break-cache",
        action="store_true",
        help="[Experiment A] Mutate system prompt every turn to observe Prefix KV Cache invalidation.",
    )
    parser.add_argument(
        "--demo-drop-reasoning",
        action="store_true",
        help="[Experiment B] Strip reasoning_content to reproduce deepseek-reasoner HTTP 400 error.",
    )
    return parser.parse_args()


def main() -> None:
    if load_dotenv is not None:
        load_dotenv(REPO_ROOT / ".env")

    args = parse_args()
    api_key = os.getenv("DEEPSEEK_API_KEY")
    if not api_key or api_key.startswith("sk-your-"):
        raise SystemExit(
            "Missing valid DEEPSEEK_API_KEY. Copy .env.example to .env and fill in your key."
        )

    model = args.model or os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
    base_url = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    workspace = (args.workspace or Path(os.getenv("TARGET_WORKSPACE", str(REPO_ROOT)))).resolve()

    transport = DeepSeekTransport(api_key=api_key, model=model, base_url=base_url)
    registry = build_readonly_fs_tools(workspace)
    tracer = WireTracer(args.trace)

    print(f"=== Lab 01 | model={model} | workspace={workspace} ===")
    print(f"=== Trace output: {args.trace} ===\n")
    final_answer = run_agent_loop(
        user_goal=args.goal,
        transport=transport,
        registry=registry,
        tracer=tracer,
        max_turns=args.max_turns,
        demo_break_cache=args.demo_break_cache,
        demo_drop_reasoning=args.demo_drop_reasoning,
    )
    print("\n=== Final Answer ===\n")
    print(final_answer)


if __name__ == "__main__":
    main()
