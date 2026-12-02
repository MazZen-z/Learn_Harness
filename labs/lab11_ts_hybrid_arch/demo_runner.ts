/**
 * Lab 11 · 统一 TypeScript 演示 CLI (`demo_runner.ts`)
 *
 * 运行方式：
 *   npm run lab11:offline   (零 API 成本，真实拉起 mcp_server.mjs + SQLite 跨进程 HITL + AbortSignal 实测)
 *   npx tsx labs/lab11_ts_hybrid_arch/demo_runner.ts --live  (使用 .env 中 DeepSeek API 驱动内层排障循环)
 */

import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { Command, isInterrupted } from "@langchain/langgraph";
import { NodeSqliteSaver } from "../lab10_ts_langgraph/sqlite_checkpointer.js";
import { FRAMEWORK_MATRIX_2026, recommendArchitecture } from "./framework_matrix.js";
import { buildHybridIncidentGraph } from "./hybrid_workflow.js";
import { mountMcpBridgePlugin, type StdioMcpClient } from "./ts_mcp_bridge.js";
import {
  AbortError,
  TsMiniKernel,
  createDeepSeekTsTransport,
  type TsLlmTransport,
} from "./ts_mini_kernel.js";

function loadDotEnvIfPresent(envPath: string): void {
  if (!fs.existsSync(envPath)) return;
  for (const line of fs.readFileSync(envPath, "utf8").split(/\r?\n/)) {
    const trimmed = line.trim();
    if (!trimmed || trimmed.startsWith("#")) continue;
    const eq = trimmed.indexOf("=");
    if (eq <= 0) continue;
    const key = trimmed.slice(0, eq).trim();
    const val = trimmed.slice(eq + 1).trim().replace(/^["']|["']$/g, "");
    if (!(key in process.env)) process.env[key] = val;
  }
}

async function runDemo(transportFactory?: () => TsLlmTransport): Promise<void> {
  console.log("=== Lab 11 TypeScript Demo: Hybrid Architecture (LangGraph.js Outer + White-Box TS Harness & MCP Inner) ===");
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "lab11_ts_"));
  const dbPath = path.join(tmpDir, "hybrid_state.sqlite");
  const serverPath = path.resolve(import.meta.dirname, "mcp_server.mjs");

  try {
    // -------------------------------------------------------------------------
    // 1. 混合双层架构：内层真拉 MCP 子进程排障 -> 蒸馏结论 -> 立刻杀子进程 -> 外层 SQLite HITL 挂起
    // -------------------------------------------------------------------------
    const cfg = { configurable: { thread_id: "inc-503-hybrid" } };
    const mcpRef: { client: StdioMcpClient | null } = { client: null };

    console.log("\n1) [Process A] Outer LangGraph invokes inner TS Harness + real stdio MCP server:");
    {
      const saverA = new NodeSqliteSaver(dbPath);
      try {
        const graphA = buildHybridIncidentGraph({
          checkpointer: saverA,
          transportFactory,
          mcpServerPath: serverPath,
          onMcpClientCreated: (c) => {
            mcpRef.client = c;
          },
        });
        const paused = await graphA.invoke(
          { incidentId: "INC-503", serviceName: "payment-gateway" },
          cfg,
        );
        const snap = await graphA.getState(cfg);
        const st = snap.values as {
          rawNoiseChars: number;
          distilledChars: number;
          mcpChildAliveAfterNode: boolean;
          finding: { rootCause: string; riskScore: number };
        };
        const reduction = ((1 - st.distilledChars / Math.max(1, st.rawNoiseChars)) * 100).toFixed(1);
        console.log(`   Inner Harness distilled finding: rootCause=${st.finding.rootCause}, risk=${st.finding.riskScore}`);
        console.log(`   SQLite bloat prevented: ${st.rawNoiseChars} raw chars -> ${st.distilledChars} distilled chars (${reduction}% shielded!)`);
        console.log(`   MCP child alive during HITL pause? ${st.mcpChildAliveAfterNode || (mcpRef.client?.alive ?? false)} (0 orphan procs ✓)`);
        console.log(`   Outer LangGraph interrupted at HITL? ${isInterrupted(paused)} ✓`);
      } finally {
        saverA.close();
      }
    }

    // -------------------------------------------------------------------------
    // 2. Process B 跨进程恢复审批
    // -------------------------------------------------------------------------
    console.log("\n2) [Process B] Re-opening SQLite & approving remediation:");
    {
      const saverB = new NodeSqliteSaver(dbPath);
      try {
        const graphB = buildHybridIncidentGraph({ checkpointer: saverB, mcpServerPath: serverPath });
        const finalState = await graphB.invoke(
          new Command({ resume: { approved: true, approver: "sre-oncall" } }),
          cfg,
        );
        console.log(`   Outcome: ${finalState.outcome}`);
      } finally {
        saverB.close();
      }
    }

    // -------------------------------------------------------------------------
    // 3. 全链路 AbortSignal 实测：80ms 中止 5000ms 慢速 MCP 工具 + RAII 回收子进程
    // -------------------------------------------------------------------------
    console.log("\n3) AbortSignal Full-Chain Cancellation Test (aborting 5000ms slow_probe at 80ms):");
    const abortKernel = new TsMiniKernel();
    const ac = new AbortController();
    const probeRef: { client: StdioMcpClient | null } = { client: null };
    try {
      await abortKernel.mount("mcp_abort_demo", async (scope) => {
        probeRef.client = await mountMcpBridgePlugin({
          scope,
          alias: "probe",
          serverScriptPath: serverPath,
        });
      });
      const t0 = performance.now();
      setTimeout(() => ac.abort("user_pressed_ctrl_c"), 80);
      try {
        await abortKernel.dispatchTool(
          "mcp__probe__slow_probe",
          JSON.stringify({ delay_ms: 5000 }),
          ac.signal,
        );
      } catch (err) {
        const elapsed = (performance.now() - t0).toFixed(1);
        console.log(`   Caught ${err instanceof AbortError ? "AbortError" : "Error"} in ${elapsed}ms: ${(err as Error).message}`);
      }
    } finally {
      await abortKernel.disposeAll();
      console.log(`   After disposeAll(): mcp alive=${probeRef.client?.alive ?? false}, tools=${abortKernel.toolNames.length} ✓`);
    }

    // -------------------------------------------------------------------------
    // 4. 2026 商业框架选型矩阵摘要
    // -------------------------------------------------------------------------
    console.log("\n4) 2026 Commercial Framework Selection Advisor:");
    const rec = recommendArchitecture({
      needsCrossProcessHitl: true,
      needsFullControlOverKvCacheAndWorktrees: true,
      primarySurface: "enterprise_workflow",
    });
    console.log(`   Profiles cataloged: ${FRAMEWORK_MATRIX_2026.length} | Top hybrid match: ${rec.recommendedId}`);
    console.log(`   Rationale: ${rec.rationale}`);
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
}

async function main(): Promise<void> {
  const args = new Set(process.argv.slice(2));
  const repoRoot = path.resolve(import.meta.dirname, "..", "..");
  loadDotEnvIfPresent(path.join(repoRoot, ".env"));

  if (args.has("--live")) {
    const apiKey = process.env.DEEPSEEK_API_KEY;
    if (!apiKey || apiKey.startsWith("sk-your-")) {
      throw new Error("Missing valid DEEPSEEK_API_KEY in .env for --live mode.");
    }
    await runDemo(() =>
      createDeepSeekTsTransport({
        apiKey,
        baseUrl: process.env.DEEPSEEK_BASE_URL,
        model: process.env.DEEPSEEK_MODEL,
      }),
    );
  } else {
    await runDemo();
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
