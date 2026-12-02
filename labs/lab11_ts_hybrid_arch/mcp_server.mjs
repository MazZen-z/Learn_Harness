/**
 * Lab 11 · Module 2: 独立子进程零依赖 JSON-RPC 2.0 stdio MCP Server (ESM .mjs)
 *
 * 供 TypeScript `StdioMcpClient` 真实拉起通信，提供 3 个生产排障工具：
 *   1. query_telemetry_logs: 返回含大量 [HEARTBEAT] 噪音 + 精准故障根因的模拟生产日志；
 *   2. calc_blast_radius:    确定性计算故障影响面与风险评分；
 *   3. slow_probe:           可配置延迟（用于实测 AbortSignal 毫秒级取消与子进程零孤儿回收！）。
 */

import readline from "node:readline";

const TOOLS = [
  {
    name: "query_telemetry_logs",
    description: "Query raw telemetry logs for an incident service (contains heartbeat noise + real error).",
    inputSchema: {
      type: "object",
      properties: { service: { type: "string" } },
      required: ["service"],
    },
  },
  {
    name: "calc_blast_radius",
    description: "Deterministically calculate incident blast radius and risk score (0-100).",
    inputSchema: {
      type: "object",
      properties: {
        error_code: { type: "string" },
        affected_nodes: { type: "number" },
      },
      required: ["error_code", "affected_nodes"],
    },
  },
  {
    name: "slow_probe",
    description: "Simulated slow network/build probe used to verify AbortSignal cancellation.",
    inputSchema: {
      type: "object",
      properties: { delay_ms: { type: "number" } },
      required: ["delay_ms"],
    },
  },
];

function send(obj) {
  process.stdout.write(JSON.stringify(obj) + "\n");
}

function handleToolCall(name, args, id) {
  if (name === "query_telemetry_logs") {
    const service = String(args?.service ?? "payment-gateway");
    const lines = [];
    for (let i = 1; i <= 40; i++) {
      lines.push(`[HEARTBEAT] ts=18:00:${String(i).padStart(2, "0")} svc=${service} cpu=21% mem=44% ok=true`);
    }
    lines.push(`[CRITICAL] svc=${service} code=CONN_POOL_EXHAUSTED_503 affected_nodes=6 db_wait_ms=12400`);
    for (let i = 41; i <= 60; i++) {
      lines.push(`[HEARTBEAT] ts=18:01:${String(i - 40).padStart(2, "0")} svc=${service} cpu=23% mem=45% ok=true`);
    }
    send({
      jsonrpc: "2.0",
      id,
      result: { content: [{ type: "text", text: lines.join("\n") }], isError: false },
    });
    return;
  }

  if (name === "calc_blast_radius") {
    const code = String(args?.error_code ?? "UNKNOWN");
    const nodes = Number(args?.affected_nodes ?? 1);
    const riskScore = code.includes("503") || nodes >= 4 ? 82 : 25;
    send({
      jsonrpc: "2.0",
      id,
      result: {
        content: [
          {
            type: "text",
            text: JSON.stringify({
              error_code: code,
              affected_nodes: nodes,
              risk_score: riskScore,
              recommended_action:
                riskScore >= 50
                  ? "Drain pool & fail over payment-gateway primary DB replica"
                  : "Restart single stateless worker",
            }),
          },
        ],
        isError: false,
      },
    });
    return;
  }

  if (name === "slow_probe") {
    const delayMs = Math.min(Number(args?.delay_ms ?? 5000), 15000);
    setTimeout(() => {
      send({
        jsonrpc: "2.0",
        id,
        result: { content: [{ type: "text", text: `slow_probe finished after ${delayMs}ms` }], isError: false },
      });
    }, delayMs);
    return;
  }

  send({
    jsonrpc: "2.0",
    id,
    result: { content: [{ type: "text", text: `Unknown tool: ${name}` }], isError: true },
  });
}

const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
rl.on("line", (line) => {
  const trimmed = line.trim();
  if (!trimmed) return;
  let req;
  try {
    req = JSON.parse(trimmed);
  } catch {
    return;
  }
  const { id, method, params } = req;
  if (method === "initialize") {
    send({
      jsonrpc: "2.0",
      id,
      result: {
        protocolVersion: "2024-11-05",
        serverInfo: { name: "lab11-ts-telemetry-mcp", version: "1.0.0" },
        capabilities: { tools: {} },
      },
    });
  } else if (method === "tools/list") {
    send({ jsonrpc: "2.0", id, result: { tools: TOOLS } });
  } else if (method === "tools/call") {
    handleToolCall(params?.name, params?.arguments, id);
  } else if (id !== undefined) {
    send({ jsonrpc: "2.0", id, error: { code: -32601, message: `Method not found: ${method}` } });
  }
});
