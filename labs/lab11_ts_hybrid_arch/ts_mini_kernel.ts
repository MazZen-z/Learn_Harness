/**
 * Lab 11 · Module 1: 内层白盒 TypeScript Cordis 风格 RAII 微内核（TsMiniKernel）
 *
 * 将 Lab 05 的 Cordis RAII 思想用 TypeScript 生产级原语重写：
 *   1. Async LIFO Disposers：卸载时 `await scope.dispose()` 异步逆序回收外部资源（子进程/套接字）；
 *   2. Zod 运行时工具参数校验：杜绝模型传脏 JSON 导致运行时 undefined 崩溃；
 *   3. 全链路 `AbortSignal` 传播：一次 `controller.abort()` 瞬间中断 LLM 请求、运行中工具与 MCP 子进程！
 */

import type { ZodType } from "zod";

export interface TsToolSpec<TArgs = Record<string, unknown>> {
  name: string;
  description: string;
  parametersJsonSchema: Record<string, unknown>;
  argsSchema?: ZodType<TArgs>;
  handler: (args: TArgs, signal: AbortSignal) => Promise<{ output: string; isError?: boolean }>;
}

export interface TsLlmToolCall {
  id: string;
  name: string;
  argumentsRaw: string;
}

export interface TsLlmMessage {
  role: "system" | "user" | "assistant" | "tool";
  content: string;
  reasoning_content?: string;
  tool_calls?: Array<{
    id: string;
    type: "function";
    function: { name: string; arguments: string };
  }>;
  tool_call_id?: string;
}

export interface TsLlmTurnResponse {
  content: string;
  reasoningContent?: string;
  toolCalls: TsLlmToolCall[];
}

export interface TsLlmTransport {
  complete(params: {
    messages: TsLlmMessage[];
    tools: Array<{
      type: "function";
      function: { name: string; description: string; parameters: Record<string, unknown> };
    }>;
    signal: AbortSignal;
  }): Promise<TsLlmTurnResponse>;
}

export class AbortError extends Error {
  constructor(message = "Operation aborted") {
    super(message);
    this.name = "AbortError";
  }
}

export function throwIfAborted(signal: AbortSignal): void {
  if (signal.aborted) {
    const reason = typeof signal.reason === "string" ? signal.reason : "aborted";
    throw new AbortError(`Aborted: ${reason}`);
  }
}

export class TsPluginScope {
  private readonly disposers: Array<{ label: string; cleanup: () => void | Promise<void> }> = [];
  private disposed = false;

  constructor(
    public readonly kernel: TsMiniKernel,
    public readonly name: string,
  ) {}

  get isDisposed(): boolean {
    return this.disposed;
  }

  effect(label: string, cleanup: () => void | Promise<void>): void {
    if (this.disposed) {
      throw new Error(`Cannot register effect '${label}' on disposed scope '${this.name}'`);
    }
    this.disposers.push({ label, cleanup });
  }

  registerTool<TArgs = Record<string, unknown>>(spec: TsToolSpec<TArgs>): void {
    this.kernel._addTool(spec as TsToolSpec<unknown>, this.name);
    this.effect(`unregister_tool:${spec.name}`, () => {
      this.kernel._removeTool(spec.name, this.name);
    });
  }

  async dispose(): Promise<void> {
    if (this.disposed) return;
    this.disposed = true;
    this.kernel.lifecycleLog.push(`dispose:start:${this.name}`);
    // 严格 LIFO 逆序异步析构（C++ RAII + Node async resource cleanup）
    while (this.disposers.length > 0) {
      const entry = this.disposers.pop()!;
      try {
        await entry.cleanup();
        this.kernel.lifecycleLog.push(`teardown:${this.name}:${entry.label}`);
      } catch (err) {
        const msg = err instanceof Error ? err.message : String(err);
        this.kernel.lifecycleLog.push(`teardown_error:${this.name}:${entry.label}:${msg}`);
      }
    }
    this.kernel._removeScope(this.name);
    this.kernel.lifecycleLog.push(`dispose:end:${this.name}`);
  }
}

export class TsMiniKernel {
  private readonly tools = new Map<string, { owner: string; spec: TsToolSpec<unknown> }>();
  private readonly scopes = new Map<string, TsPluginScope>();
  public readonly lifecycleLog: string[] = [];

  async mount(
    name: string,
    setup: (scope: TsPluginScope) => void | Promise<void>,
  ): Promise<TsPluginScope> {
    if (this.scopes.has(name)) {
      throw new Error(`Plugin '${name}' is already mounted`);
    }
    const scope = new TsPluginScope(this, name);
    this.scopes.set(name, scope);
    this.lifecycleLog.push(`mount:start:${name}`);
    try {
      await setup(scope);
    } catch (err) {
      // Strong Exception Guarantee: 挂载失败自动逆序回滚！
      await scope.dispose();
      throw err;
    }
    this.lifecycleLog.push(`mount:end:${name}`);
    return scope;
  }

  async disposeAll(): Promise<void> {
    const active = Array.from(this.scopes.values()).reverse();
    for (const scope of active) {
      await scope.dispose();
    }
  }

  get toolNames(): string[] {
    return Array.from(this.tools.keys());
  }

  get activePlugins(): string[] {
    return Array.from(this.scopes.keys());
  }

  wireTools() {
    return Array.from(this.tools.values()).map(({ spec }) => ({
      type: "function" as const,
      function: {
        name: spec.name,
        description: spec.description,
        parameters: spec.parametersJsonSchema,
      },
    }));
  }

  async dispatchTool(
    name: string,
    rawArguments: string,
    signal: AbortSignal,
  ): Promise<{ output: string; isError: boolean }> {
    throwIfAborted(signal);
    const entry = this.tools.get(name);
    if (!entry) {
      return { output: `ERROR: Unknown tool '${name}'`, isError: true };
    }
    let parsed: unknown;
    try {
      parsed = rawArguments.trim() ? JSON.parse(rawArguments) : {};
    } catch (err) {
      return {
        output: `ERROR: Invalid JSON arguments for '${name}': ${err instanceof Error ? err.message : String(err)}`,
        isError: true,
      };
    }

    if (entry.spec.argsSchema) {
      const checked = entry.spec.argsSchema.safeParse(parsed);
      if (!checked.success) {
        return {
          output: `ERROR: Argument validation failed for '${name}': ${checked.error.message}`,
          isError: true,
        };
      }
      parsed = checked.data;
    }

    const res = await entry.spec.handler(parsed, signal);
    return { output: res.output, isError: Boolean(res.isError) };
  }

  _addTool(spec: TsToolSpec<unknown>, owner: string): void {
    if (this.tools.has(spec.name)) {
      throw new Error(`Tool '${spec.name}' already registered`);
    }
    this.tools.set(spec.name, { owner, spec });
  }

  _removeTool(name: string, owner: string): void {
    const existing = this.tools.get(name);
    if (existing && existing.owner === owner) {
      this.tools.delete(name);
    }
  }

  _removeScope(name: string): void {
    this.scopes.delete(name);
  }
}

export interface InnerHarnessRunResult {
  finalAnswer: string;
  turns: number;
  toolCallsExecuted: string[];
  rawToolOutputChars: number;
}

/**
 * 极薄内层自由工具循环（运行在 LangGraph 外层节点内部）。
 * 保持 messages[0] (system) 与 tools[] 全程不可变，天然保 DeepSeek Prefix KV Cache！
 */
export async function runInnerHarnessLoop(params: {
  kernel: TsMiniKernel;
  transport: TsLlmTransport;
  systemPrompt: string;
  userPrompt: string;
  maxTurns?: number;
  signal?: AbortSignal;
}): Promise<InnerHarnessRunResult> {
  const signal = params.signal ?? new AbortController().signal;
  const maxTurns = params.maxTurns ?? 6;
  const messages: TsLlmMessage[] = [
    { role: "system", content: params.systemPrompt },
    { role: "user", content: params.userPrompt },
  ];
  const toolCallsExecuted: string[] = [];
  let rawToolOutputChars = 0;

  for (let turn = 1; turn <= maxTurns; turn++) {
    throwIfAborted(signal);
    const resp = await params.transport.complete({
      messages,
      tools: params.kernel.wireTools(),
      signal,
    });
    throwIfAborted(signal);

    if (resp.toolCalls.length === 0) {
      return {
        finalAnswer: resp.content,
        turns: turn,
        toolCallsExecuted,
        rawToolOutputChars,
      };
    }

    messages.push({
      role: "assistant",
      content: resp.content,
      ...(resp.reasoningContent !== undefined ? { reasoning_content: resp.reasoningContent } : {}),
      tool_calls: resp.toolCalls.map((tc) => ({
        id: tc.id,
        type: "function",
        function: { name: tc.name, arguments: tc.argumentsRaw },
      })),
    });

    for (const tc of resp.toolCalls) {
      throwIfAborted(signal);
      toolCallsExecuted.push(tc.name);
      const { output } = await params.kernel.dispatchTool(tc.name, tc.argumentsRaw, signal);
      rawToolOutputChars += output.length;
      messages.push({
        role: "tool",
        tool_call_id: tc.id,
        content: output,
      });
    }
  }

  return {
    finalAnswer: "MAX_TURNS_REACHED",
    turns: maxTurns,
    toolCallsExecuted,
    rawToolOutputChars,
  };
}

/**
 * 原生 Node 22 `fetch` DeepSeek 传输适配器（完整支持 AbortSignal 与 reasoning_content 回传）。
 */
export function createDeepSeekTsTransport(config: {
  apiKey: string;
  baseUrl?: string;
  model?: string;
}): TsLlmTransport {
  const baseUrl = (config.baseUrl ?? "https://api.deepseek.com").replace(/\/$/, "");
  const model = config.model ?? "deepseek-chat";

  return {
    async complete({ messages, tools, signal }) {
      const res = await fetch(`${baseUrl}/chat/completions`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${config.apiKey}`,
        },
        body: JSON.stringify({
          model,
          temperature: 0,
          messages,
          tools: tools.length > 0 ? tools : undefined,
        }),
        signal,
      });
      if (!res.ok) {
        throw new Error(`DeepSeek HTTP ${res.status}: ${await res.text()}`);
      }
      const data = (await res.json()) as {
        choices: Array<{
          message: {
            content?: string | null;
            reasoning_content?: string;
            tool_calls?: Array<{
              id: string;
              function: { name: string; arguments: string };
            }>;
          };
        }>;
      };
      const msg = data.choices[0]?.message;
      return {
        content: msg?.content ?? "",
        reasoningContent: msg?.reasoning_content,
        toolCalls: (msg?.tool_calls ?? []).map((tc) => ({
          id: tc.id,
          name: tc.function.name,
          argumentsRaw: tc.function.arguments,
        })),
      };
    },
  };
}
