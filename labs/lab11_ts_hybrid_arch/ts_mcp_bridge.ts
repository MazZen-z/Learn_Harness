/**
 * Lab 11 · Module 3: TypeScript 原生 JSON-RPC 2.0 stdio MCP 客户端与可逆 Cordis 插件
 *
 * 商业级 TypeScript 关键工程特性：
 *   - 支持按次调用绑定 `AbortSignal`：一旦上层中止或超时，立刻 reject 当前挂起的 Promise；
 *   - 通过 `mountMcpBridgePlugin(scope, ...)` 动态发现并注册 `mcp__<alias>__*` 工具；
 *   - 通过 `scope.effect("close_mcp_child", async () => client.close())` 保证内层内核卸载时
 *     100% 终止子进程（绝不在外层 LangGraph HITL 等待期间留下任何僵尸 MCP 进程！）。
 */

import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import readline from "node:readline";
import { AbortError, throwIfAborted, type TsPluginScope } from "./ts_mini_kernel.js";

export interface McpToolDef {
  name: string;
  description: string;
  inputSchema: Record<string, unknown>;
}

interface PendingRpc {
  resolve: (value: unknown) => void;
  reject: (err: Error) => void;
}

export class StdioMcpClient {
  private proc: ChildProcessWithoutNullStreams | null = null;
  private nextId = 1;
  private readonly pending = new Map<number, PendingRpc>();
  private closed = false;

  constructor(
    private readonly command: string,
    private readonly args: string[],
  ) {}

  get alive(): boolean {
    return this.proc !== null && this.proc.exitCode === null && !this.proc.killed;
  }

  get pid(): number | undefined {
    return this.proc?.pid;
  }

  async connect(signal?: AbortSignal): Promise<{ serverName: string }> {
    if (signal) throwIfAborted(signal);
    const child = spawn(this.command, this.args, {
      stdio: ["pipe", "pipe", "pipe"],
    });
    this.proc = child;

    const rl = readline.createInterface({ input: child.stdout, crlfDelay: Infinity });
    rl.on("line", (line) => {
      const trimmed = line.trim();
      if (!trimmed) return;
      try {
        const msg = JSON.parse(trimmed) as {
          id?: number;
          result?: unknown;
          error?: { message?: string };
        };
        if (typeof msg.id === "number" && this.pending.has(msg.id)) {
          const entry = this.pending.get(msg.id)!;
          this.pending.delete(msg.id);
          if (msg.error) {
            entry.reject(new Error(`MCP RPC error: ${msg.error.message ?? "unknown"}`));
          } else {
            entry.resolve(msg.result);
          }
        }
      } catch {
        // ignore non-JSON diagnostic lines
      }
    });

    child.on("exit", () => {
      for (const [id, entry] of this.pending.entries()) {
        this.pending.delete(id);
        entry.reject(new Error("MCP server process exited unexpectedly"));
      }
    });

    const initResult = (await this.request(
      "initialize",
      { protocolVersion: "2024-11-05", clientInfo: { name: "lab11-ts-client", version: "1.0.0" } },
      signal,
    )) as { serverInfo?: { name?: string } };

    return { serverName: initResult.serverInfo?.name ?? "unknown-mcp" };
  }

  private request(method: string, params: unknown, signal?: AbortSignal): Promise<unknown> {
    if (signal) throwIfAborted(signal);
    if (!this.proc || !this.alive) {
      return Promise.reject(new Error("MCP client is not connected"));
    }

    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      const onAbort = () => {
        if (this.pending.has(id)) {
          this.pending.delete(id);
          const reason = typeof signal?.reason === "string" ? signal.reason : "aborted";
          reject(new AbortError(`MCP request '${method}' aborted: ${reason}`));
        }
      };

      if (signal) {
        signal.addEventListener("abort", onAbort, { once: true });
      }

      this.pending.set(id, {
        resolve: (val) => {
          signal?.removeEventListener("abort", onAbort);
          resolve(val);
        },
        reject: (err) => {
          signal?.removeEventListener("abort", onAbort);
          reject(err);
        },
      });

      this.proc!.stdin.write(JSON.stringify({ jsonrpc: "2.0", id, method, params }) + "\n");
    });
  }

  async listTools(signal?: AbortSignal): Promise<McpToolDef[]> {
    const res = (await this.request("tools/list", {}, signal)) as { tools?: McpToolDef[] };
    return res.tools ?? [];
  }

  async callTool(
    name: string,
    args: Record<string, unknown>,
    signal?: AbortSignal,
  ): Promise<{ output: string; isError: boolean }> {
    const res = (await this.request("tools/call", { name, arguments: args }, signal)) as {
      content?: Array<{ type: string; text?: string }>;
      isError?: boolean;
    };
    const text = (res.content ?? [])
      .map((c) => c.text ?? "")
      .join("\n")
      .trim();
    return { output: text || "(empty)", isError: Boolean(res.isError) };
  }

  async close(): Promise<void> {
    if (this.closed) return;
    this.closed = true;
    const child = this.proc;
    if (!child) return;

    for (const [id, entry] of this.pending.entries()) {
      this.pending.delete(id);
      entry.reject(new AbortError("MCP client closed"));
    }

    if (child.exitCode === null) {
      await new Promise<void>((resolve) => {
        const timer = setTimeout(() => {
          try {
            child.kill("SIGKILL");
          } catch {
            // already exited
          }
          resolve();
        }, 1200);
        child.once("exit", () => {
          clearTimeout(timer);
          resolve();
        });
        try {
          child.stdin.end();
          child.kill("SIGTERM");
        } catch {
          clearTimeout(timer);
          resolve();
        }
      });
    }
    this.proc = null;
  }
}

export async function mountMcpBridgePlugin(params: {
  scope: TsPluginScope;
  alias: string;
  serverScriptPath: string;
  signal?: AbortSignal;
}): Promise<StdioMcpClient> {
  const client = new StdioMcpClient(process.execPath, [params.serverScriptPath]);
  await client.connect(params.signal);
  // RAII 异步析构：无论正常结束、异常抛错还是 AbortSignal 取消，卸载必杀子进程！
  params.scope.effect(`kill_mcp_${params.alias}`, () => client.close());

  const tools = await client.listTools(params.signal);
  for (const t of tools) {
    params.scope.registerTool({
      name: `mcp__${params.alias}__${t.name}`,
      description: `[MCP:${params.alias}] ${t.description}`,
      parametersJsonSchema: t.inputSchema,
      handler: async (args, callSignal) => client.callTool(t.name, args, callSignal),
    });
  }
  return client;
}
