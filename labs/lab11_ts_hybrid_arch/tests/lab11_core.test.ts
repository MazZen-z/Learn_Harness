import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { Command, isInterrupted } from "@langchain/langgraph";
import { describe, expect, it } from "vitest";
import { NodeSqliteSaver } from "../../lab10_ts_langgraph/sqlite_checkpointer.js";
import { FRAMEWORK_MATRIX_2026, recommendArchitecture } from "../framework_matrix.js";
import { buildHybridIncidentGraph } from "../hybrid_workflow.js";
import { mountMcpBridgePlugin, type StdioMcpClient } from "../ts_mcp_bridge.js";
import { AbortError, TsMiniKernel } from "../ts_mini_kernel.js";

describe("Lab 11: TypeScript Hybrid Commercial Architecture (LangGraph.js + White-Box TS Harness & MCP)", () => {
  it("runs real stdio MCP inside an outer LangGraph node, kills child before HITL pause, and resumes cross-process", async () => {
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "lab11_hybrid_"));
    const dbPath = path.join(tmpDir, "hybrid.sqlite");
    const cfg = { configurable: { thread_id: "hybrid-inc-503" } };
    const capturedRef: { client: StdioMcpClient | null } = { client: null };

    try {
      // Process A: outer LangGraph runs inner TS Harness + real MCP -> distills -> kills MCP -> pauses at HITL
      const saverA = new NodeSqliteSaver(dbPath);
      try {
        const graphA = buildHybridIncidentGraph({
          checkpointer: saverA,
          onMcpClientCreated: (c) => {
            capturedRef.client = c;
          },
        });
        const paused = await graphA.invoke(
          { incidentId: "INC-503", serviceName: "payment-gateway" },
          cfg,
        );
        expect(isInterrupted(paused)).toBe(true);

        const snap = await graphA.getState(cfg);
        const vals = snap.values as {
          finding: { rootCause: string; riskScore: number };
          rawNoiseChars: number;
          distilledChars: number;
          mcpToolsInvoked: string[];
          mcpChildAliveAfterNode: boolean;
        };

        expect(vals.finding.rootCause).toBe("CONN_POOL_EXHAUSTED_503");
        expect(vals.finding.riskScore).toBe(82);
        expect(vals.mcpToolsInvoked).toEqual([
          "mcp__telemetry__query_telemetry_logs",
          "mcp__telemetry__calc_blast_radius",
        ]);
        // Proof 1: Raw noisy logs shielded from outer SQLite state (>90% reduction!)
        expect(vals.rawNoiseChars).toBeGreaterThan(3000);
        expect(vals.distilledChars).toBeLessThan(260);
        // Proof 2: Real MCP subprocess already terminated BEFORE HITL suspension!
        expect(vals.mcpChildAliveAfterNode).toBe(false);
        expect(capturedRef.client?.alive).toBe(false);
      } finally {
        saverA.close();
      }

      // Process B: reopens SQLite & approves remediation
      const saverB = new NodeSqliteSaver(dbPath);
      try {
        const graphB = buildHybridIncidentGraph({ checkpointer: saverB });
        const finished = await graphB.invoke(
          new Command({ resume: { approved: true, approver: "sre-lead" } }),
          cfg,
        );
        expect(finished.outcome).toContain("REMEDIATED (approved:sre-lead)");
        expect(finished.outcome).toContain("payment-gateway");
      } finally {
        saverB.close();
      }
    } finally {
      fs.rmSync(tmpDir, { recursive: true, force: true });
    }
  });

  it("propagates AbortSignal to cancel an in-flight MCP call immediately and reaps child via async RAII", async () => {
    const serverPath = path.resolve(import.meta.dirname, "..", "mcp_server.mjs");
    const kernel = new TsMiniKernel();
    const ac = new AbortController();
    const clientRef: { client: StdioMcpClient | null } = { client: null };

    try {
      await kernel.mount("probe_mcp", async (scope) => {
        clientRef.client = await mountMcpBridgePlugin({
          scope,
          alias: "probe",
          serverScriptPath: serverPath,
        });
      });
      expect(clientRef.client?.alive).toBe(true);
      expect(kernel.toolNames).toContain("mcp__probe__slow_probe");

      const t0 = performance.now();
      setTimeout(() => ac.abort("cancelled_by_user"), 80);

      await expect(
        kernel.dispatchTool("mcp__probe__slow_probe", JSON.stringify({ delay_ms: 8000 }), ac.signal),
      ).rejects.toThrow(AbortError);

      // Must abort rapidly, NOT wait 8 seconds!
      expect(performance.now() - t0).toBeLessThan(1500);
    } finally {
      await kernel.disposeAll();
    }

    expect(clientRef.client?.alive).toBe(false);
    expect(kernel.toolNames).toEqual([]);
    expect(kernel.activePlugins).toEqual([]);
  });

  it("provides deterministic 2026 architecture recommendations across production profiles", () => {
    expect(FRAMEWORK_MATRIX_2026.length).toBeGreaterThanOrEqual(6);

    const hybrid = recommendArchitecture({
      needsCrossProcessHitl: true,
      needsFullControlOverKvCacheAndWorktrees: true,
      primarySurface: "enterprise_workflow",
    });
    expect(hybrid.recommendedId).toBe("hybrid_langgraph_custom");

    const codingCli = recommendArchitecture({
      needsCrossProcessHitl: false,
      needsFullControlOverKvCacheAndWorktrees: true,
      primarySurface: "coding_cli_or_ide",
    });
    expect(codingCli.recommendedId).toBe("custom_ts_cordis");

    const webSaas = recommendArchitecture({
      needsCrossProcessHitl: false,
      needsFullControlOverKvCacheAndWorktrees: false,
      primarySurface: "web_saas_ui",
    });
    expect(webSaas.recommendedId).toBe("vercel_ai_mastra");
  });
});
