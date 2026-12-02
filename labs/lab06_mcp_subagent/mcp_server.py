"""
Lab 06 · Module 1: 零第三方依赖的原生 JSON-RPC 2.0 stdio MCP Server

彻底看穿 MCP (Model Context Protocol) 的协议本质：
  没有黑魔法——在 stdio 传输层上，它就是逐行 JSON-RPC 2.0 请求/响应帧，
  通过统一协议暴露三类标准原语：
    1. Tools     (`tools/list`, `tools/call`)         -> 模型可主动触发的动作
    2. Resources (`resources/list`, `resources/read`) -> 按 URI 读取的只读数据源
    3. Prompts   (`prompts/list`, `prompts/get`)      -> 服务端预置的标准交互模板

启动方式（通常由 StdioMcpClient 以子进程拉起）：
  python labs/lab06_mcp_subagent/mcp_server.py --kb-dir <dir>
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "learn-harness-demo-mcp", "version": "0.1.0"}


class DemoMcpServer:
    def __init__(self, kb_dir: Path) -> None:
        self.kb_dir = kb_dir.resolve()

    def _list_kb_files(self) -> list[Path]:
        if not self.kb_dir.is_dir():
            return []
        return sorted(p for p in self.kb_dir.iterdir() if p.is_file())

    def handle_request(self, req: dict[str, Any]) -> dict[str, Any] | None:
        req_id = req.get("id")
        method = req.get("method", "")
        params = req.get("params") or {}

        # JSON-RPC Notification（无 id）无需回复
        if method.startswith("notifications/"):
            return None

        try:
            if method == "initialize":
                result = {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {
                        "tools": {},
                        "resources": {},
                        "prompts": {},
                    },
                    "serverInfo": SERVER_INFO,
                }
            elif method == "tools/list":
                result = {
                    "tools": [
                        {
                            "name": "search_docs",
                            "description": "Search knowledge-base documents by keyword and return matching lines.",
                            "inputSchema": {
                                "type": "object",
                                "properties": {
                                    "query": {"type": "string", "description": "Case-insensitive search keyword."}
                                },
                                "required": ["query"],
                            },
                        },
                        {
                            "name": "read_doc",
                            "description": "Read a specific knowledge-base file by filename.",
                            "inputSchema": {
                                "type": "object",
                                "properties": {
                                    "filename": {"type": "string", "description": "Filename inside knowledge_base."}
                                },
                                "required": ["filename"],
                            },
                        },
                        {
                            "name": "calc_sla",
                            "description": "Deterministically calculate availability SLA percentage from error_count and total_requests.",
                            "inputSchema": {
                                "type": "object",
                                "properties": {
                                    "error_count": {"type": "integer"},
                                    "total_requests": {"type": "integer"},
                                },
                                "required": ["error_count", "total_requests"],
                            },
                        },
                    ]
                }
            elif method == "tools/call":
                result = self._call_tool(params.get("name", ""), params.get("arguments") or {})
            elif method == "resources/list":
                result = {
                    "resources": [
                        {
                            "uri": f"memo://kb/{p.name}",
                            "name": p.name,
                            "mimeType": "text/plain",
                            "description": f"Read-only knowledge base document '{p.name}'",
                        }
                        for p in self._list_kb_files()
                    ]
                }
            elif method == "resources/read":
                uri = str(params.get("uri", ""))
                result = self._read_resource(uri)
            elif method == "prompts/list":
                result = {
                    "prompts": [
                        {
                            "name": "incident_triage",
                            "description": "Standard incident triage prompt template.",
                            "arguments": [{"name": "service", "required": True}],
                        }
                    ]
                }
            elif method == "prompts/get":
                pname = str(params.get("name", ""))
                pargs = params.get("arguments") or {}
                if pname != "incident_triage":
                    raise ValueError(f"Unknown prompt: {pname}")
                svc = pargs.get("service", "unknown")
                result = {
                    "description": "Incident triage template",
                    "messages": [
                        {
                            "role": "user",
                            "content": {
                                "type": "text",
                                "text": (
                                    f"Triage service '{svc}': search incident logs, isolate ROOT_CAUSE_CODE, "
                                    "and compute exact SLA using calc_sla."
                                ),
                            },
                        }
                    ],
                }
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                }

            return {"jsonrpc": "2.0", "id": req_id, "result": result}
        except Exception as e:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32000, "message": f"{type(e).__name__}: {e}"},
            }

    def _call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "search_docs":
            q = str(args.get("query", "")).lower()
            hits: list[str] = []
            for p in self._list_kb_files():
                for lineno, line in enumerate(p.read_text(encoding="utf-8").splitlines(), start=1):
                    if q in line.lower():
                        hits.append(f"{p.name}:{lineno}: {line}")
            text = "\n".join(hits[:40]) if hits else f"No matches for '{q}'."
            return {"content": [{"type": "text", "text": text}], "isError": False}

        if name == "read_doc":
            fname = Path(str(args.get("filename", ""))).name
            target = (self.kb_dir / fname).resolve()
            if not target.is_relative_to(self.kb_dir) or not target.is_file():
                return {
                    "content": [{"type": "text", "text": f"ERROR: Document not found: '{fname}'. Available: {[p.name for p in self._list_kb_files()]}"}],
                    "isError": True,
                }
            return {"content": [{"type": "text", "text": target.read_text(encoding="utf-8")}], "isError": False}

        if name == "calc_sla":
            err = int(args["error_count"])
            tot = int(args["total_requests"])
            if tot <= 0 or err < 0 or err > tot:
                return {"content": [{"type": "text", "text": "ERROR: Invalid counts for SLA"}], "isError": True}
            avail = round((1.0 - err / tot) * 100.0, 4)
            payload = {
                "error_count": err,
                "total_requests": tot,
                "availability_pct": avail,
                "breached_99_9_sla": avail < 99.9,
            }
            return {"content": [{"type": "text", "text": json.dumps(payload, indent=2)}], "isError": False}

        return {
            "content": [{"type": "text", "text": f"ERROR: Unknown MCP tool '{name}'"}],
            "isError": True,
        }

    def _read_resource(self, uri: str) -> dict[str, Any]:
        prefix = "memo://kb/"
        if not uri.startswith(prefix):
            raise ValueError(f"Unsupported resource URI: {uri}")
        fname = Path(uri[len(prefix) :]).name
        target = (self.kb_dir / fname).resolve()
        if not target.is_relative_to(self.kb_dir) or not target.is_file():
            raise FileNotFoundError(f"Resource not found: {uri}")
        return {
            "contents": [
                {
                    "uri": uri,
                    "mimeType": "text/plain",
                    "text": target.read_text(encoding="utf-8"),
                }
            ]
        }


def serve_stdio(kb_dir: Path) -> None:
    server = DemoMcpServer(kb_dir)
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError as e:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(e)}}
        else:
            resp = server.handle_request(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


def main() -> None:
    parser = argparse.ArgumentParser(description="Lab 06 Minimal JSON-RPC 2.0 stdio MCP Server")
    parser.add_argument(
        "--kb-dir",
        type=Path,
        default=Path(__file__).resolve().parent / "fixtures" / "knowledge_base",
    )
    args = parser.parse_args()
    serve_stdio(args.kb_dir)


if __name__ == "__main__":
    main()
