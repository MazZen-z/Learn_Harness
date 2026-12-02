/**
 * Lab 12 · Module 1: Claude Code / Claude Agent SDK 核心运行时白盒拆解原型
 *
 * 完整还原 `@anthropic-ai/claude-agent-sdk` 最具代表性的 3 大生产机制：
 *   1. 严格 6 步权限评估管道（Permission Evaluation Pipeline）：
 *      Step 1: PreToolUse Hooks（最先拦截，可 deny / rewrite input / 强制降级为 ask！）
 *      Step 2: Deny Rules (`disallowedTools`)
 *      Step 3: Ask Rules (`askTools`)
 *      Step 4: PermissionMode (`default` | `dontAsk` | `acceptEdits` | `plan` | `bypassPermissions`)
 *      Step 5: Allow Rules (`allowedTools`)
 *      Step 6: Host `canUseTool` Callback
 *      -> 实证关键坑点：`acceptEdits` / `allowedTools` 放行的调用绝不会走到 `canUseTool`，
 *         强制策略必须放在 Step 1 `PreToolUse` Hook！
 *   2. Deferred Tool Search（延迟工具加载）：
 *      冻结热前缀 `tools[]`（只放核心工具 + `tool_search`），海量 MCP 工具按需 inline 注入，
 *      同时大幅省 Token 且 100% 保护 Prefix KV Cache 不失效！
 *   3. `for await (const ev of query(...))` AsyncGenerator 流式协议 + `AbortSignal`。
 */

export type PermissionMode =
  | "default"
  | "dontAsk"
  | "acceptEdits"
  | "plan"
  | "bypassPermissions";

export type ToolCategory = "read" | "edit" | "shell" | "mcp";

export interface PreToolUseHookInput {
  toolName: string;
  toolInput: Record<string, unknown>;
  category: ToolCategory;
}

export interface PreToolUseHookResult {
  permissionDecision?: "allow" | "deny" | "ask";
  reason?: string;
  updatedInput?: Record<string, unknown>;
}

export interface ScopedPreToolHook {
  name: string;
  matcher?: RegExp;
  handler: (input: PreToolUseHookInput, signal: AbortSignal) => Promise<PreToolUseHookResult>;
}

export type CanUseToolCallback = (
  toolName: string,
  input: Record<string, unknown>,
  ctx: { signal: AbortSignal; reason: string },
) => Promise<{ behavior: "allow"; updatedInput?: Record<string, unknown> } | { behavior: "deny"; message: string }>;

export interface PermissionPipelineConfig {
  mode: PermissionMode;
  disallowedTools?: string[];
  askTools?: string[];
  allowedTools?: string[];
  preToolUseHooks?: ScopedPreToolHook[];
  canUseTool?: CanUseToolCallback;
}

export interface PermissionEvaluationTrace {
  allowed: boolean;
  decidedAtStep:
    | "1:PreToolUse"
    | "2:DenyRules"
    | "3:AskRules->canUseTool"
    | "4:PermissionMode"
    | "5:AllowRules"
    | "6:canUseTool";
  reason: string;
  effectiveInput: Record<string, unknown>;
  reachedCanUseTool: boolean;
}

/**
 * 精准复刻 Claude Agent SDK 6 步权限评估管道（带决策轨迹便于审计与单测断言）。
 */
export async function evaluateClaudePermissionPipeline(params: {
  toolName: string;
  category: ToolCategory;
  toolInput: Record<string, unknown>;
  config: PermissionPipelineConfig;
  signal?: AbortSignal;
}): Promise<PermissionEvaluationTrace> {
  const signal = params.signal ?? new AbortController().signal;
  const { toolName, category, config } = params;
  let effectiveInput = { ...params.toolInput };
  let forceAskReason: string | null = null;

  // Step 1: PreToolUse Hooks（最高优先级：可拒绝、可改写参数、可强制 'ask' 下推到 canUseTool！）
  for (const hook of config.preToolUseHooks ?? []) {
    if (hook.matcher && !hook.matcher.test(toolName)) continue;
    const res = await hook.handler({ toolName, toolInput: effectiveInput, category }, signal);
    if (res.updatedInput) {
      effectiveInput = { ...res.updatedInput };
    }
    if (res.permissionDecision === "deny") {
      return {
        allowed: false,
        decidedAtStep: "1:PreToolUse",
        reason: res.reason ?? `Blocked by PreToolUse hook '${hook.name}'`,
        effectiveInput,
        reachedCanUseTool: false,
      };
    }
    if (res.permissionDecision === "ask") {
      forceAskReason = res.reason ?? `Hook '${hook.name}' forced interactive confirmation`;
    }
  }

  // Step 2: Explicit Deny Rules（全局黑名单，甚至高于 bypassPermissions！）
  if ((config.disallowedTools ?? []).includes(toolName)) {
    return {
      allowed: false,
      decidedAtStep: "2:DenyRules",
      reason: `Tool '${toolName}' is listed in disallowedTools`,
      effectiveInput,
      reachedCanUseTool: false,
    };
  }

  // Step 3: Ask Rules 或 PreToolUse 强制 ask -> 绕过自动放行，直达 canUseTool！
  const inAskRules = (config.askTools ?? []).includes(toolName);
  if (forceAskReason || inAskRules) {
    if (config.mode === "dontAsk") {
      return {
        allowed: false,
        decidedAtStep: "4:PermissionMode",
        reason: `dontAsk mode auto-denied ask-required tool '${toolName}'`,
        effectiveInput,
        reachedCanUseTool: false,
      };
    }
    if (!config.canUseTool) {
      return {
        allowed: false,
        decidedAtStep: "3:AskRules->canUseTool",
        reason: `No canUseTool callback configured for '${toolName}'`,
        effectiveInput,
        reachedCanUseTool: false,
      };
    }
    const decision = await config.canUseTool(toolName, effectiveInput, {
      signal,
      reason: forceAskReason ?? `askTools rule matched '${toolName}'`,
    });
    return {
      allowed: decision.behavior === "allow",
      decidedAtStep: "3:AskRules->canUseTool",
      reason: decision.behavior === "allow" ? "Approved by canUseTool" : decision.message,
      effectiveInput: decision.behavior === "allow" && decision.updatedInput ? decision.updatedInput : effectiveInput,
      reachedCanUseTool: true,
    };
  }

  // Step 4: PermissionMode 评估
  if (config.mode === "bypassPermissions") {
    return {
      allowed: true,
      decidedAtStep: "4:PermissionMode",
      reason: "Auto-approved by bypassPermissions mode",
      effectiveInput,
      reachedCanUseTool: false,
    };
  }
  if (config.mode === "plan") {
    if (category === "read") {
      return {
        allowed: true,
        decidedAtStep: "4:PermissionMode",
        reason: "Read-only tool permitted in plan mode",
        effectiveInput,
        reachedCanUseTool: false,
      };
    }
    // plan 模式下禁止自动放行写操作与 Shell（即使在 allowedTools 中也不行！）
    if (!config.canUseTool) {
      return {
        allowed: false,
        decidedAtStep: "4:PermissionMode",
        reason: `plan mode blocks non-read tool '${toolName}' (category=${category})`,
        effectiveInput,
        reachedCanUseTool: false,
      };
    }
    const decision = await config.canUseTool(toolName, effectiveInput, {
      signal,
      reason: `plan mode requires explicit approval for '${toolName}'`,
    });
    return {
      allowed: decision.behavior === "allow",
      decidedAtStep: "6:canUseTool",
      reason: decision.behavior === "allow" ? "Approved override in plan mode" : decision.message,
      effectiveInput,
      reachedCanUseTool: true,
    };
  }
  if (config.mode === "acceptEdits" && (category === "read" || category === "edit")) {
    return {
      allowed: true,
      decidedAtStep: "4:PermissionMode",
      reason: `Auto-approved ${category} tool by acceptEdits (skips canUseTool!)`,
      effectiveInput,
      reachedCanUseTool: false,
    };
  }
  if (config.mode === "default" && category === "read") {
    return {
      allowed: true,
      decidedAtStep: "4:PermissionMode",
      reason: "Read-only tool auto-approved in default mode",
      effectiveInput,
      reachedCanUseTool: false,
    };
  }

  // Step 5: Allow Rules (`allowedTools`)
  if ((config.allowedTools ?? []).includes(toolName)) {
    return {
      allowed: true,
      decidedAtStep: "5:AllowRules",
      reason: `Auto-approved by allowedTools rule '${toolName}' (skips canUseTool!)`,
      effectiveInput,
      reachedCanUseTool: false,
    };
  }

  // dontAsk 模式：所有落到此处需要询问的调用一律拒绝，不触发 canUseTool
  if (config.mode === "dontAsk") {
    return {
      allowed: false,
      decidedAtStep: "4:PermissionMode",
      reason: `dontAsk mode denied unapproved tool '${toolName}'`,
      effectiveInput,
      reachedCanUseTool: false,
    };
  }

  // Step 6: 宿主 `canUseTool` 回调兜底
  if (!config.canUseTool) {
    return {
      allowed: false,
      decidedAtStep: "6:canUseTool",
      reason: `Tool '${toolName}' requires approval but no canUseTool callback was provided`,
      effectiveInput,
      reachedCanUseTool: false,
    };
  }
  const hostDecision = await config.canUseTool(toolName, effectiveInput, {
    signal,
    reason: `Default gate requires host approval for '${toolName}'`,
  });
  return {
    allowed: hostDecision.behavior === "allow",
    decidedAtStep: "6:canUseTool",
    reason: hostDecision.behavior === "allow" ? "Approved by canUseTool" : hostDecision.message,
    effectiveInput:
      hostDecision.behavior === "allow" && hostDecision.updatedInput
        ? hostDecision.updatedInput
        : effectiveInput,
    reachedCanUseTool: true,
  };
}

// =============================================================================
// Deferred Tool Search（延迟工具加载 -> 冻结 tools[] 保 Prefix KV Cache！）
// =============================================================================
export interface CatalogToolSchema {
  name: string;
  description: string;
  keywords: string[];
  parameters: Record<string, unknown>;
}

export class DeferredToolSearchIndex {
  private readonly coreTools: CatalogToolSchema[];
  private readonly deferredCatalog: CatalogToolSchema[];

  constructor(coreTools: CatalogToolSchema[], deferredCatalog: CatalogToolSchema[]) {
    this.coreTools = [...coreTools];
    this.deferredCatalog = [...deferredCatalog];
  }

  /** 热前缀永远只含 coreTools + tool_search（字节级冻结，增删 MCP 不击穿 KV Cache！） */
  getStaticWireTools(): CatalogToolSchema[] {
    return [
      ...this.coreTools,
      {
        name: "tool_search",
        description: `Search ${this.deferredCatalog.length} deferred specialist/MCP tools by keyword and load schemas inline.`,
        keywords: ["search", "discover", "mcp"],
        parameters: {
          type: "object",
          properties: { query: { type: "string" }, limit: { type: "number" } },
          required: ["query"],
        },
      },
    ];
  }

  /** 按关键词检索延迟工具，返回 inline tool_reference 载荷（追加到消息尾端，绝不改系统前缀！） */
  search(query: string, limit = 3): CatalogToolSchema[] {
    const terms = query
      .toLowerCase()
      .split(/\s+/)
      .filter(Boolean);
    const scored = this.deferredCatalog
      .map((tool) => {
        const hay = `${tool.name} ${tool.description} ${tool.keywords.join(" ")}`.toLowerCase();
        const hits = terms.reduce((acc, term) => acc + (hay.includes(term) ? 1 : 0), 0);
        return { tool, hits };
      })
      .filter((x) => x.hits > 0)
      .sort((a, b) => b.hits - a.hits);
    return scored.slice(0, limit).map((x) => x.tool);
  }

  measurePrefixTokenSavings(): {
    eagerChars: number;
    deferredStaticChars: number;
    savedPct: number;
  } {
    const eagerChars = JSON.stringify([...this.coreTools, ...this.deferredCatalog]).length;
    const deferredStaticChars = JSON.stringify(this.getStaticWireTools()).length;
    const savedPct = Number((((eagerChars - deferredStaticChars) / Math.max(1, eagerChars)) * 100).toFixed(1));
    return { eagerChars, deferredStaticChars, savedPct };
  }
}
