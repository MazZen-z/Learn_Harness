/**
 * Lab 10 · 统一 TypeScript 演示 CLI (`demo_runner.ts`)
 *
 * 运行方式：
 *   1. 零成本离线演示（默认 / --demo-offline）：
 *      npx tsx labs/lab10_ts_langgraph/demo_runner.ts --demo-offline
 *      完整演示：跨进程 SQLite HITL 挂起与续跑（证明前置节点 0 重复计算）、
 *      低风险自动 Fast-Track、以及 Time-Travel 历史分叉回放！
 *   2. 真实 DeepSeek API 分析模式（--live）：
 *      npx tsx labs/lab10_ts_langgraph/demo_runner.ts --live
 */

import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { Command, isInterrupted } from "@langchain/langgraph";
import {
  buildReleaseApprovalGraph,
  type ApprovalDecision,
  type PatchAnalyzerFn,
} from "./release_graph.js";
import { NodeSqliteSaver } from "./sqlite_checkpointer.js";

function loadDotEnvIfPresent(envPath: string): void {
  if (!fs.existsSync(envPath)) return;
  for (const line of fs.readFileSync(envPath, "utf8").split(/\r?\n/)) {
    const trimmed = line.trim();
    if (!trimmed || trimmed.startsWith("#")) continue;
    const eq = trimmed.indexOf("=");
    if (eq <= 0) continue;
    const key = trimmed.slice(0, eq).trim();
    const val = trimmed.slice(eq + 1).trim().replace(/^["']|["']$/g, "");
    if (!(key in process.env)) {
      process.env[key] = val;
    }
  }
}

function createDeepSeekAnalyzer(apiKey: string, baseUrl: string, model: string): PatchAnalyzerFn {
  return async ({ ticketId, targetFile, proposedPatch }) => {
    const res = await fetch(`${baseUrl.replace(/\/$/, "")}/chat/completions`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${apiKey}`,
      },
      body: JSON.stringify({
        model,
        temperature: 0,
        messages: [
          {
            role: "system",
            content:
              "You are a senior release engineer. Summarize the risk of this code patch in one concise sentence (<= 25 words).",
          },
          {
            role: "user",
            content: `Ticket: ${ticketId}\nFile: ${targetFile}\nPatch:\n${proposedPatch}`,
          },
        ],
      }),
    });
    if (!res.ok) {
      throw new Error(`DeepSeek API failed: HTTP ${res.status} ${await res.text()}`);
    }
    const json = (await res.json()) as {
      choices?: Array<{ message?: { content?: string } }>;
    };
    const content = json.choices?.[0]?.message?.content?.trim() || "No summary returned";
    return { summary: `[DeepSeek:${model}] ${content}` };
  };
}

async function runOfflineDemo(analyzer?: PatchAnalyzerFn): Promise<void> {
  console.log("=== Lab 10 TypeScript Demo: Durable LangGraph.js + node:sqlite + Cross-Process HITL ===");
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "lab10_ts_"));
  const dbPath = path.join(tmpDir, "langgraph_state.sqlite");

  try {
    // -------------------------------------------------------------------------
    // Demo 1: 跨进程 HITL 挂起 -> 关闭数据库(模拟进程退出) -> 新进程精准续跑
    // -------------------------------------------------------------------------
    console.log("\n1) [Process A] Running high-risk auth patch on thread='ticket-409'...");
    const threadConfig = { configurable: { thread_id: "ticket-409" } };
    {
      const saverA = new NodeSqliteSaver(dbPath);
      const graphA = buildReleaseApprovalGraph({ checkpointer: saverA, analyzer });
      const paused = await graphA.invoke(
        {
          ticketId: "TICKET-409",
          targetFile: "src/auth/token_validator.ts",
          proposedPatch: "+ export const ALLOW_LEGACY_TOKEN = false;\n+ // rotated production auth key",
        },
        threadConfig,
      );
      console.log(`   Interrupted? ${isInterrupted(paused)}`);
      if (isInterrupted(paused)) {
        console.log(`   Interrupt payload:`, JSON.stringify(paused.__interrupt__[0]?.value));
      }
      console.log(`   SQLite checkpoints persisted: ${saverA.countCheckpoints("ticket-409")}`);
      saverA.close(); // 模拟 Process A 彻底退出！
      console.log("   [Process A exited cleanly; SQLite handle closed]");
    }

    console.log("\n2) [Process B] Re-opening SQLite from disk & resuming with tech-lead approval...");
    {
      const saverB = new NodeSqliteSaver(dbPath);
      const graphB = buildReleaseApprovalGraph({ checkpointer: saverB, analyzer });
      const snapshotBefore = await graphB.getState(threadConfig);
      console.log(`   Reloaded next node(s): ${JSON.stringify(snapshotBefore.next)}`);

      const decision: ApprovalDecision = {
        approved: true,
        reviewer: "tech-lead",
        comment: "Canary verified; proceed to production",
      };
      const finalState = await graphB.invoke(new Command({ resume: decision }), threadConfig);
      console.log(`   Final status: ${finalState.status} | ${finalState.deployResult}`);
      console.log(`   Node execution counts (PROOF of 0 recompute):`, JSON.stringify(finalState.nodeExecutions));
      console.log("   Persisted Audit Trail:");
      for (const line of finalState.auditTrail) {
        console.log("    ", line);
      }

      // -----------------------------------------------------------------------
      // Demo 2: 低风险补丁自动 Fast-Track 跳过人工门禁
      // -----------------------------------------------------------------------
      console.log("\n3) Low-Risk Fast-Track Demo (thread='ticket-410'):");
      const fastState = await graphB.invoke(
        {
          ticketId: "TICKET-410",
          targetFile: "docs/changelog.md",
          proposedPatch: "+ Documented Lab 10 TypeScript LangGraph workflow",
        },
        { configurable: { thread_id: "ticket-410" } },
      );
      console.log(`   Status: ${fastState.status} | riskScore=${fastState.riskScore} | nodes=${JSON.stringify(fastState.nodeExecutions)}`);

      // -----------------------------------------------------------------------
      // Demo 3: 审批驳回 + SQLite Time-Travel 历史分叉回放
      // -----------------------------------------------------------------------
      console.log("\n4) Rejection + SQLite Time-Travel Fork Demo (thread='ticket-512'):");
      const t512Config = { configurable: { thread_id: "ticket-512" } };
      await graphB.invoke(
        {
          ticketId: "TICKET-512",
          targetFile: "src/billing/invoice_sql.ts",
          proposedPatch: "+ // cleanup\n+ const sql = 'DELETE FROM stale_invoices';",
        },
        t512Config,
      );
      const rejectedState = await graphB.invoke(
        new Command({
          resume: { approved: false, reviewer: "sec-reviewer", reason: "Missing WHERE clause guard" },
        }),
        t512Config,
      );
      console.log(`   First path outcome: ${rejectedState.status} | ${rejectedState.deployResult}`);

      // 从 SQLite 历史中回溯到等待审批前的 checkpoint，用 updateState 创建干净分叉再续跑！
      const history: Array<{ checkpointId: string; next: readonly string[] }> = [];
      for await (const snap of graphB.getStateHistory(t512Config)) {
        const cpId = snap.config.configurable?.checkpoint_id as string;
        history.push({ checkpointId: cpId, next: snap.next });
      }
      const preGateSnap = history.find((h) => h.next.includes("human_approval_gate"));
      if (preGateSnap) {
        const forkedConfig = await graphB.updateState(
          {
            configurable: {
              thread_id: "ticket-512",
              checkpoint_id: preGateSnap.checkpointId,
            },
          },
          { auditTrail: ["[time_travel_fork] Re-opened gate after fixing WHERE clause"] },
        );
        // 分叉后的新分支重新进入 human_approval_gate 并挂起，再以批准决议恢复发布
        await graphB.invoke(null, forkedConfig);
        const forkedState = await graphB.invoke(
          new Command({
            resume: { approved: true, reviewer: "sec-lead", comment: "Verified safe on staging table" },
          }),
          { configurable: { thread_id: "ticket-512" } },
        );
        console.log(
          `   Time-travel forked from checkpoint=${preGateSnap.checkpointId.slice(0, 12)}... -> ${forkedState.status} (${forkedState.deployResult}) ✓`,
        );
      }
      saverB.close();
    }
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
    const baseUrl = process.env.DEEPSEEK_BASE_URL ?? "https://api.deepseek.com";
    const model = process.env.DEEPSEEK_MODEL ?? "deepseek-chat";
    await runOfflineDemo(createDeepSeekAnalyzer(apiKey, baseUrl, model));
  } else {
    await runOfflineDemo();
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
