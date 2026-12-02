/**
 * Lab 12 · 统一 TypeScript 演示 CLI (`demo_runner.ts`)
 *
 * 运行方式：
 *   npm run lab12:offline  (零 API 成本，现场运行 Claude SDK 拆解 + dsh/Cordis 拆解 + Phase 3 融合原型)
 */

import {
  DeferredToolSearchIndex,
  evaluateClaudePermissionPipeline,
  type CatalogToolSchema,
} from "./claude_sdk_patterns.js";
import {
  CordisContext,
  mergeFourLayerConfig,
  projectEventsForAnthropic,
  projectEventsForDeepSeek,
  type DshSessionEvent,
} from "./dsh_cordis_patterns.js";
import { DISSECTION_MATRIX } from "./dissection_matrix.js";
import {
  runFusedForgeQuery,
  type ForgeServiceMap,
  type ForgeToolRuntime,
  type IForgeModelAdapter,
} from "./phase3_contracts.js";

async function runOfflineDissectionDemo(): Promise<void> {
  console.log("=== Lab 12 Dissection Demo: Claude Agent SDK vs DeepSeek Harness (dsh/Cordis) -> Phase 3 RFC ===");

  // ---------------------------------------------------------------------------
  // 1. Claude Agent SDK 6 步权限管道与 Deferred Tool Search 实测
  // ---------------------------------------------------------------------------
  console.log("\n1) [Claude SDK Pattern] 6-Step Permission Pipeline & Crucial Footgun Proof:");
  const editAuto = await evaluateClaudePermissionPipeline({
    toolName: "EditFile",
    category: "edit",
    toolInput: { path: "src/app.ts" },
    config: {
      mode: "acceptEdits",
      canUseTool: async () => ({ behavior: "deny", message: "Should NOT be reached!" }),
    },
  });
  console.log(
    `   acceptEdits on EditFile -> allowed=${editAuto.allowed}, step=${editAuto.decidedAtStep}, reachedCanUseTool=${editAuto.reachedCanUseTool} (FOOTGUN PROVEN!)`,
  );

  const hookForcedAsk = await evaluateClaudePermissionPipeline({
    toolName: "EditFile",
    category: "edit",
    toolInput: { path: ".env.production" },
    config: {
      mode: "acceptEdits",
      preToolUseHooks: [
        {
          name: "protect-env-hook",
          matcher: /^EditFile$/,
          handler: async ({ toolInput }) => {
            if (String(toolInput.path).includes(".env")) {
              return { permissionDecision: "ask", reason: "Editing .env requires explicit host approval" };
            }
            return {};
          },
        },
      ],
      canUseTool: async (_name, _in, { reason }) => ({ behavior: "deny", message: `User rejected (${reason})` }),
    },
  });
  console.log(
    `   PreToolUse('ask') on .env -> allowed=${hookForcedAsk.allowed}, step=${hookForcedAsk.decidedAtStep}, reachedCanUseTool=${hookForcedAsk.reachedCanUseTool} ✓`,
  );

  // Deferred Tool Search 省 Token 测算
  const core: CatalogToolSchema[] = [
    { name: "read_file", description: "Read workspace file", keywords: ["read"], parameters: { type: "object" } },
    { name: "edit_file", description: "Edit workspace file", keywords: ["edit"], parameters: { type: "object" } },
  ];
  const deferred: CatalogToolSchema[] = Array.from({ length: 18 }, (_, i) => ({
    name: `mcp__ue5__tool_${i + 1}`,
    description: `Specialized Unreal Engine 5 automation tool #${i + 1} for assets, UBT, and DataTables`,
    keywords: i === 2 ? ["ubt", "compile", "cpp"] : ["asset", "ue5"],
    parameters: {
      type: "object",
      properties: { target: { type: "string" }, config: { type: "string" }, flags: { type: "array" } },
    },
  }));
  const idx = new DeferredToolSearchIndex(core, deferred);
  const savings = idx.measurePrefixTokenSavings();
  console.log(
    `   Deferred Tool Search: eager=${savings.eagerChars} chars -> frozen static=${savings.deferredStaticChars} chars (saved ${savings.savedPct}% prefix!)`,
  );

  // ---------------------------------------------------------------------------
  // 2. DeepSeek Harness (dsh/Cordis) 响应式空间依赖 + 单一事件流双模型投影
  // ---------------------------------------------------------------------------
  console.log("\n2) [dsh / Cordis Pattern] Reactive Spatial inject() Cascade + Dual-Provider Projection:");
  interface DemoServices extends Record<string, unknown> {
    sessionStore: { name: string };
    worktreeMgr: { root: string };
  }
  const cordis = new CordisContext<DemoServices>();
  let consumerDisposed = false;

  // 先注册消费者：此时上游尚未就绪，消费者处于待命状态
  await cordis.inject("ue_refactor_plugin", ["sessionStore", "worktreeMgr"], (scope) => {
    scope.effect("cleanup_ue_plugin", () => {
      consumerDisposed = true;
    });
  });
  console.log(`   Before providers mounted -> active consumers: ${JSON.stringify(cordis.activeConsumerNames)}`);

  const s1 = await cordis.plugin("core_session", (scope) => scope.provide("sessionStore", { name: "sqlite" }));
  await cordis.plugin("core_worktree", (scope) => scope.provide("worktreeMgr", { root: ".worktrees" }));
  console.log(`   After both providers up  -> active consumers: ${JSON.stringify(cordis.activeConsumerNames)} ✓`);

  await s1.dispose(); // 卸载上游 sessionStore -> 自动级联卸载 ue_refactor_plugin！
  console.log(
    `   After revoking sessionStore -> active consumers: ${JSON.stringify(cordis.activeConsumerNames)}, cascadeDisposed=${consumerDisposed} ✓`,
  );

  const cfg = mergeFourLayerConfig({
    layer1Profile: { profile: "headless", traceExporterLocked: false, maxTurns: 15, enabledPlugins: ["core"], model: "deepseek-chat" },
    layer2LockedBase: { traceExporterLocked: true, enabledPlugins: ["trace-exporter"] },
    layer3MutableGenome: { traceExporterLocked: false, enabledPlugins: ["ue-bridge"] }, // 企图关掉锁死审计被拦截！
    layer4RuntimeCli: { maxTurns: 25 },
  });
  console.log(`   4-Layer Config Lock: traceExporterLocked=${cfg.traceExporterLocked} (Layer 2 override blocked Genome tamper ✓)`);

  const sampleEvents: DshSessionEvent[] = [
    { seq: 1, kind: "session.init", systemPrompt: "You are Forge Harness." },
    { seq: 2, kind: "user.message", text: "Compile Gameplay module" },
    {
      seq: 3,
      kind: "assistant.turn",
      content: "",
      reasoningContent: "Need to discover UBT compile tool first.",
      toolCalls: [{ id: "tc_1", name: "ubt_build", argumentsJson: '{"target":"Editor"}' }],
    },
    { seq: 4, kind: "tool.result", toolCallId: "tc_1", toolName: "ubt_build", output: "UBT_OK", isError: false },
  ];
  const dsWire = projectEventsForDeepSeek(sampleEvents);
  const antWire = projectEventsForAnthropic(sampleEvents);
  console.log(
    `   Dual Projection from 1 EventLog -> DeepSeek preserved reasoning_content=${Boolean(dsWire.messages[2]?.reasoning_content)} | Anthropic cache_control=${antWire.system[0]?.cache_control?.type} ✓`,
  );

  // ---------------------------------------------------------------------------
  // 3. Phase 3 融合运行时原型（Cordis + EventLog + AsyncGenerator + 6-Step Perm + Deferred Search）
  // ---------------------------------------------------------------------------
  console.log("\n3) [Phase 3 Fused Prototype] Running ForgeHarness end-to-end AsyncGenerator query():");
  const forgeCtx = new CordisContext<ForgeServiceMap>();
  await forgeCtx.plugin("forge_core_services", (scope) => {
    const tools = new Map<string, ForgeToolRuntime>([
      [
        "read_file",
        {
          schema: core[0]!,
          category: "read",
          execute: async () => ({ output: "const version = '3.0.0';" }),
        },
      ],
      [
        "ubt_compile",
        {
          schema: {
            name: "ubt_compile",
            description: "Run UnrealBuildTool compilation",
            keywords: ["ubt", "compile", "cpp"],
            parameters: { type: "object" },
          },
          category: "shell",
          deferred: true,
          execute: async () => ({ output: "UBT_BUILD_SUCCEEDED (0 warnings)" }),
        },
      ],
    ]);
    scope.provide("eventLog", []);
    scope.provide("toolMap", tools);
  });

  let turnIdx = 0;
  const mockAdapter: IForgeModelAdapter = {
    providerName: "deepseek",
    async nextTurn() {
      turnIdx += 1;
      if (turnIdx === 1) {
        return {
          content: "",
          reasoningContent: "Search deferred UBT tool first without breaking tools[] prefix.",
          toolCalls: [{ id: "c1", name: "tool_search", args: { query: "ubt compile" } }],
        };
      }
      if (turnIdx === 2) {
        return {
          content: "",
          toolCalls: [{ id: "c2", name: "ubt_compile", args: { target: "MyUEGameEditor" } }],
        };
      }
      return { content: "Compiled MyUEGameEditor cleanly via fused Phase 3 runtime.", toolCalls: [] };
    },
  };

  for await (const ev of runFusedForgeQuery({
    sessionId: "forge_demo_01",
    systemPrompt: "You are Forge Harness v3.",
    userPrompt: "Compile MyUEGameEditor",
    ctx: forgeCtx,
    adapter: mockAdapter,
    permissions: {
      mode: "default",
      canUseTool: async () => ({ behavior: "allow" }),
    },
  })) {
    console.log("   [stream]", JSON.stringify(ev));
  }
  await forgeCtx.disposeAll();

  console.log(`\n4) 10-Dimension Dissection Scorecard: ${DISSECTION_MATRIX.length} architectural decisions finalized for Phase 3 RFC ✓`);
}

runOfflineDissectionDemo().catch((err) => {
  console.error(err);
  process.exit(1);
});
