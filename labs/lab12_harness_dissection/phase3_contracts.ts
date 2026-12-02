/**
 * Lab 12 · Module 3: Phase 3 商业级 TypeScript Harness 核心接口契约与融合原型（ForgeHarness）
 *
 * 博采众长，将两大前沿架构的精华融为一炉，并在进入 Phase 3 独立仓库前跑通可编译、可测试的契约原型：
 *   - 源自 DeepSeek Harness (`dsh` / Cordis)：
 *       1. 时空可组合插件微内核（`CordisContext` + 异步 LIFO 析构 + 服务级联）；
 *       2. 单一事实源 `EventLog` + 多模型纯函数投影（DeepSeek / Anthropic / OpenAI-compatible 无锁死！）。
 *   - 源自 Claude Code / Agent SDK：
 *       3. `for await (const ev of forge.query(...))` AsyncGenerator 流式消费体验；
 *       4. 6 步显式权限评估管道（`PreToolUse` Hook → Deny → Ask → PermissionMode → Allow → `canUseTool`）；
 *       5. Deferred Tool Search 冻结 `tools[]` 前缀保 KV Cache + 全链路 `AbortSignal`。
 */

import {
  DeferredToolSearchIndex,
  evaluateClaudePermissionPipeline,
  type CatalogToolSchema,
  type PermissionPipelineConfig,
  type ToolCategory,
} from "./claude_sdk_patterns.js";
import {
  CordisContext,
  projectEventsForAnthropic,
  projectEventsForDeepSeek,
  type DshSessionEvent,
} from "./dsh_cordis_patterns.js";

// =============================================================================
// Phase 3 冻结版核心接口契约（供 Phase 3 独立仓库 @forge/core 直接沿用）
// =============================================================================
export type HarnessStreamEvent =
  | { type: "session:init"; sessionId: string; provider: "deepseek" | "anthropic"; staticToolCount: number }
  | { type: "permission:evaluated"; toolName: string; allowed: boolean; step: string; reason: string }
  | { type: "tool:executed"; toolName: string; isError: boolean; outputPreview: string }
  | { type: "assistant:final"; text: string; totalEventsLogged: number };

export interface ForgeToolRuntime {
  schema: CatalogToolSchema;
  category: ToolCategory;
  deferred?: boolean;
  execute: (args: Record<string, unknown>, signal: AbortSignal) => Promise<{ output: string; isError?: boolean }>;
}

export interface ForgeServiceMap extends Record<string, unknown> {
  eventLog: DshSessionEvent[];
  toolMap: Map<string, ForgeToolRuntime>;
}

export interface ForgeQueryTurn {
  content: string;
  reasoningContent?: string;
  toolCalls?: Array<{ id: string; name: string; args: Record<string, unknown> }>;
}

export interface IForgeModelAdapter {
  readonly providerName: "deepseek" | "anthropic";
  nextTurn(params: {
    projectedPayload: ReturnType<typeof projectEventsForDeepSeek> | ReturnType<typeof projectEventsForAnthropic>;
    staticTools: CatalogToolSchema[];
    signal: AbortSignal;
  }): Promise<ForgeQueryTurn>;
}

type DistributiveOmit<T, K extends PropertyKey> = T extends unknown ? Omit<T, K> : never;

/**
 * Phase 3 融合运行时验证原型：
 *   用 AsyncGenerator 流式驱动 Cordis 服务 + EventStore 多模型投影 + Claude 6 步权限管道！
 */
export async function* runFusedForgeQuery(params: {
  sessionId: string;
  systemPrompt: string;
  userPrompt: string;
  ctx: CordisContext<ForgeServiceMap>;
  adapter: IForgeModelAdapter;
  permissions: PermissionPipelineConfig;
  maxTurns?: number;
  signal?: AbortSignal;
}): AsyncGenerator<HarnessStreamEvent> {
  const signal = params.signal ?? new AbortController().signal;
  const maxTurns = params.maxTurns ?? 6;
  const eventLog = params.ctx.getService("eventLog");
  const toolMap = params.ctx.getService("toolMap");
  if (!eventLog || !toolMap) {
    throw new Error("ForgeHarness requires 'eventLog' and 'toolMap' Cordis services mounted");
  }

  const coreSchemas: CatalogToolSchema[] = [];
  const deferredSchemas: CatalogToolSchema[] = [];
  for (const t of toolMap.values()) {
    if (t.deferred) deferredSchemas.push(t.schema);
    else coreSchemas.push(t.schema);
  }
  const searchIndex = new DeferredToolSearchIndex(coreSchemas, deferredSchemas);
  const staticTools = searchIndex.getStaticWireTools();

  const append = (ev: DistributiveOmit<DshSessionEvent, "seq">) => {
    eventLog.push({ ...ev, seq: eventLog.length + 1 } as DshSessionEvent);
  };

  if (eventLog.length === 0) {
    append({ kind: "session.init", systemPrompt: params.systemPrompt });
  }
  append({ kind: "user.message", text: params.userPrompt });

  yield {
    type: "session:init",
    sessionId: params.sessionId,
    provider: params.adapter.providerName,
    staticToolCount: staticTools.length,
  };

  for (let turn = 1; turn <= maxTurns; turn++) {
    if (signal.aborted) throw new Error("Forge query aborted");

    // 关键融合点：单一 EventLog 按当前 Adapter 实时纯函数投影！
    const projected =
      params.adapter.providerName === "deepseek"
        ? projectEventsForDeepSeek(eventLog)
        : projectEventsForAnthropic(eventLog);

    const modelTurn = await params.adapter.nextTurn({
      projectedPayload: projected,
      staticTools,
      signal,
    });

    const calls = modelTurn.toolCalls ?? [];
    append({
      kind: "assistant.turn",
      content: modelTurn.content,
      reasoningContent: modelTurn.reasoningContent,
      toolCalls: calls.map((c) => ({
        id: c.id,
        name: c.name,
        argumentsJson: JSON.stringify(c.args),
      })),
    });

    if (calls.length === 0) {
      yield {
        type: "assistant:final",
        text: modelTurn.content,
        totalEventsLogged: eventLog.length,
      };
      return;
    }

    for (const tc of calls) {
      if (tc.name === "tool_search") {
        const hits = searchIndex.search(String(tc.args.query ?? ""), Number(tc.args.limit ?? 3));
        const output = JSON.stringify({ tool_references: hits });
        append({
          kind: "tool.result",
          toolCallId: tc.id,
          toolName: tc.name,
          output,
          isError: false,
        });
        yield {
          type: "tool:executed",
          toolName: tc.name,
          isError: false,
          outputPreview: `Discovered ${hits.length} deferred tool(s): [${hits.map((h) => h.name).join(", ")}]`,
        };
        continue;
      }

      const runtimeTool = toolMap.get(tc.name);
      if (!runtimeTool) {
        const errText = `ERROR: Unknown tool '${tc.name}'`;
        append({ kind: "tool.result", toolCallId: tc.id, toolName: tc.name, output: errText, isError: true });
        yield { type: "tool:executed", toolName: tc.name, isError: true, outputPreview: errText };
        continue;
      }

      // 关键融合点：所有工具调用先过 Claude 风格 6 步权限评估管道！
      const perm = await evaluateClaudePermissionPipeline({
        toolName: tc.name,
        category: runtimeTool.category,
        toolInput: tc.args,
        config: params.permissions,
        signal,
      });
      yield {
        type: "permission:evaluated",
        toolName: tc.name,
        allowed: perm.allowed,
        step: perm.decidedAtStep,
        reason: perm.reason,
      };

      if (!perm.allowed) {
        const deniedMsg = `PERMISSION_DENIED (${perm.decidedAtStep}): ${perm.reason}`;
        append({ kind: "tool.result", toolCallId: tc.id, toolName: tc.name, output: deniedMsg, isError: true });
        yield { type: "tool:executed", toolName: tc.name, isError: true, outputPreview: deniedMsg };
        continue;
      }

      const execRes = await runtimeTool.execute(perm.effectiveInput, signal);
      append({
        kind: "tool.result",
        toolCallId: tc.id,
        toolName: tc.name,
        output: execRes.output,
        isError: Boolean(execRes.isError),
      });
      yield {
        type: "tool:executed",
        toolName: tc.name,
        isError: Boolean(execRes.isError),
        outputPreview: execRes.output.slice(0, 120),
      };
    }
  }
}
