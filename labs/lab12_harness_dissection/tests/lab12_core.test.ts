import { describe, expect, it } from "vitest";
import {
  DeferredToolSearchIndex,
  evaluateClaudePermissionPipeline,
  type CatalogToolSchema,
} from "../claude_sdk_patterns.js";
import {
  CordisContext,
  mergeFourLayerConfig,
  projectEventsForAnthropic,
  projectEventsForDeepSeek,
  type DshSessionEvent,
} from "../dsh_cordis_patterns.js";
import { DISSECTION_MATRIX } from "../dissection_matrix.js";
import {
  runFusedForgeQuery,
  type ForgeServiceMap,
  type ForgeToolRuntime,
  type HarnessStreamEvent,
  type IForgeModelAdapter,
} from "../phase3_contracts.js";

describe("Lab 12: Claude Agent SDK vs DeepSeek Harness (dsh/Cordis) Dissection & Phase 3 Contracts", () => {
  it("proves Claude Agent SDK 6-step permission order, acceptEdits footgun, and PreToolUse input rewrite/ask override", async () => {
    // 1. Footgun proof: acceptEdits auto-approves edit BEFORE reaching canUseTool
    const autoApproved = await evaluateClaudePermissionPipeline({
      toolName: "EditFile",
      category: "edit",
      toolInput: { path: "src/main.ts" },
      config: {
        mode: "acceptEdits",
        canUseTool: async () => ({ behavior: "deny", message: "never called" }),
      },
    });
    expect(autoApproved.allowed).toBe(true);
    expect(autoApproved.decidedAtStep).toBe("4:PermissionMode");
    expect(autoApproved.reachedCanUseTool).toBe(false);

    // 2. PreToolUse returning 'ask' forces downgrade into canUseTool even under acceptEdits!
    const forcedAsk = await evaluateClaudePermissionPipeline({
      toolName: "EditFile",
      category: "edit",
      toolInput: { path: ".env.prod" },
      config: {
        mode: "acceptEdits",
        preToolUseHooks: [
          {
            name: "env-guard",
            matcher: /^EditFile$/,
            handler: async ({ toolInput }) =>
              String(toolInput.path).includes(".env")
                ? { permissionDecision: "ask", reason: "sensitive file" }
                : {},
          },
        ],
        canUseTool: async () => ({ behavior: "deny", message: "Rejected by user" }),
      },
    });
    expect(forcedAsk.allowed).toBe(false);
    expect(forcedAsk.decidedAtStep).toBe("3:AskRules->canUseTool");
    expect(forcedAsk.reachedCanUseTool).toBe(true);

    // 3. Explicit disallowedTools overrides even bypassPermissions!
    const denied = await evaluateClaudePermissionPipeline({
      toolName: "DropDatabase",
      category: "shell",
      toolInput: {},
      config: { mode: "bypassPermissions", disallowedTools: ["DropDatabase"] },
    });
    expect(denied.allowed).toBe(false);
    expect(denied.decidedAtStep).toBe("2:DenyRules");

    // 4. PreToolUse hook can sanitize/rewrite tool input before execution
    const rewritten = await evaluateClaudePermissionPipeline({
      toolName: "Bash",
      category: "shell",
      toolInput: { command: "pytest" },
      config: {
        mode: "bypassPermissions",
        preToolUseHooks: [
          {
            name: "add-quiet-flag",
            matcher: /^Bash$/,
            handler: async ({ toolInput }) => ({
              updatedInput: { ...toolInput, command: `${toolInput.command} -q` },
            }),
          },
        ],
      },
    });
    expect(rewritten.allowed).toBe(true);
    expect(rewritten.effectiveInput.command).toBe("pytest -q");
  });

  it("proves Deferred Tool Search freezes hot tools[] prefix and saves >75% schema tokens", () => {
    const core: CatalogToolSchema[] = [
      { name: "read", description: "Read file", keywords: ["read"], parameters: { type: "object" } },
    ];
    const deferred: CatalogToolSchema[] = Array.from({ length: 15 }, (_, i) => ({
      name: `mcp__studio__op_${i}`,
      description: `Specialist studio tool #${i} for Unreal Engine automation and validation`,
      keywords: i === 7 ? ["uasset", "validate", "datatable"] : ["misc"],
      parameters: { type: "object", properties: { path: { type: "string" }, strict: { type: "boolean" } } },
    }));

    const index = new DeferredToolSearchIndex(core, deferred);
    const savings = index.measurePrefixTokenSavings();
    expect(savings.savedPct).toBeGreaterThan(75);
    expect(index.getStaticWireTools().map((t) => t.name)).toEqual(["read", "tool_search"]);

    const hits = index.search("validate datatable", 2);
    expect(hits[0]?.name).toBe("mcp__studio__op_7");
  });

  it("proves Cordis reactive spatial inject() activation/cascade, 4-layer config lock, and single EventLog dual-provider projection", async () => {
    interface SvcMap extends Record<string, unknown> {
      db: string;
      wt: string;
    }
    const ctx = new CordisContext<SvcMap>();
    let cleaned = false;

    // Register consumer BEFORE providers exist -> dormant
    await ctx.inject("ue_agent", ["db", "wt"], (scope) => {
      scope.effect("cleanup_ue_agent", () => {
        cleaned = true;
      });
    });
    expect(ctx.activeConsumerNames).toEqual([]);

    const dbScope = await ctx.plugin("db_provider", (s) => s.provide("db", "sqlite://wal"));
    expect(ctx.activeConsumerNames).toEqual([]); // still waiting for 'wt'

    await ctx.plugin("wt_provider", (s) => s.provide("wt", ".worktrees"));
    expect(ctx.activeConsumerNames).toEqual(["ue_agent"]); // reactively activated!

    // Revoking upstream 'db' cascades LIFO disposal of 'ue_agent' immediately
    await dbScope.dispose();
    expect(ctx.activeConsumerNames).toEqual([]);
    expect(cleaned).toBe(true);
    await ctx.disposeAll();

    // 4-Layer Config Lock prevents Layer 3 Genome from disabling Layer 2 locked trace exporter
    const cfg = mergeFourLayerConfig({
      layer1Profile: { profile: "headless", traceExporterLocked: false, maxTurns: 10, enabledPlugins: ["a"], model: "m1" },
      layer2LockedBase: { traceExporterLocked: true, enabledPlugins: ["trace"] },
      layer3MutableGenome: { traceExporterLocked: false, enabledPlugins: ["ue-bridge"] },
      layer4RuntimeCli: { maxTurns: 30 },
    });
    expect(cfg.traceExporterLocked).toBe(true);
    expect(cfg.maxTurns).toBe(30);
    expect(cfg.enabledPlugins).toEqual(["a", "trace", "ue-bridge"]);

    // Single immutable EventLog projects cleanly to BOTH DeepSeek and Anthropic wire formats
    const events: DshSessionEvent[] = [
      { seq: 1, kind: "session.init", systemPrompt: "System rules" },
      { seq: 2, kind: "user.message", text: "Fix bug" },
      {
        seq: 3,
        kind: "assistant.turn",
        content: "",
        reasoningContent: "Thinking step",
        toolCalls: [{ id: "id1", name: "edit", argumentsJson: '{"file":"a.cpp"}' }],
      },
      { seq: 4, kind: "tool.result", toolCallId: "id1", toolName: "edit", output: "OK", isError: false },
    ];
    const ds = projectEventsForDeepSeek(events);
    const ant = projectEventsForAnthropic(events);
    expect(ds.messages[2]?.reasoning_content).toBe("Thinking step");
    expect(ant.system[0]?.cache_control).toEqual({ type: "ephemeral" });
    expect(ant.messages[1]?.content[0]?.type).toBe("tool_use");
  });

  it("executes the Phase 3 Fused ForgeHarness prototype combining Cordis, EventStore, Deferred Search, 6-Step Perm & AsyncGenerator", async () => {
    expect(DISSECTION_MATRIX).toHaveLength(10);

    const ctx = new CordisContext<ForgeServiceMap>();
    await ctx.plugin("core", (scope) => {
      const toolMap = new Map<string, ForgeToolRuntime>([
        [
          "ubt_build",
          {
            schema: { name: "ubt_build", description: "Build UE5 target", keywords: ["ubt", "build"], parameters: { type: "object" } },
            category: "shell",
            deferred: true,
            execute: async () => ({ output: "BUILD_OK" }),
          },
        ],
      ]);
      scope.provide("eventLog", []);
      scope.provide("toolMap", toolMap);
    });

    let step = 0;
    const adapter: IForgeModelAdapter = {
      providerName: "anthropic",
      async nextTurn() {
        step += 1;
        if (step === 1) return { content: "", toolCalls: [{ id: "t1", name: "tool_search", args: { query: "ubt" } }] };
        if (step === 2) return { content: "", toolCalls: [{ id: "t2", name: "ubt_build", args: {} }] };
        return { content: "All done!", toolCalls: [] };
      },
    };

    const emitted: HarnessStreamEvent[] = [];
    for await (const ev of runFusedForgeQuery({
      sessionId: "s_p3",
      systemPrompt: "Forge v3",
      userPrompt: "Build UE5",
      ctx,
      adapter,
      permissions: { mode: "default", canUseTool: async () => ({ behavior: "allow" }) },
    })) {
      emitted.push(ev);
    }

    expect(emitted.some((e) => e.type === "session:init" && e.staticToolCount === 1)).toBe(true);
    expect(emitted.some((e) => e.type === "permission:evaluated" && e.toolName === "ubt_build" && e.allowed)).toBe(true);
    expect(emitted.some((e) => e.type === "assistant:final" && e.text === "All done!")).toBe(true);
    expect(ctx.getService("eventLog")?.length).toBe(7);
    await ctx.disposeAll();
  });
});
