import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { Command, isInterrupted } from "@langchain/langgraph";
import { describe, expect, it } from "vitest";
import {
  buildReleaseApprovalGraph,
  type ApprovalDecision,
  type HitlInterruptPayload,
} from "../release_graph.js";
import { NodeSqliteSaver } from "../sqlite_checkpointer.js";

async function withTempDb(fn: (dbPath: string) => Promise<void>): Promise<void> {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "lab10_test_"));
  const dbPath = path.join(dir, "checkpoints.sqlite");
  try {
    await fn(dbPath);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}

describe("Lab 10: TypeScript LangGraph.js Durable StateGraph & SQLite HITL", () => {
  it("suspends at HITL interrupt, closes SQLite, and resumes in a fresh instance with zero recompute", async () => {
    await withTempDb(async (dbPath) => {
      const cfg = { configurable: { thread_id: "cross-proc-409" } };

      // Process 1: runs up to human_approval_gate and persists to SQLite
      const saver1 = new NodeSqliteSaver(dbPath);
      try {
        const graph1 = buildReleaseApprovalGraph({ checkpointer: saver1 });
        const paused = await graph1.invoke(
          {
            ticketId: "TICKET-409",
            targetFile: "src/auth/jwt_guard.ts",
            proposedPatch: "+ // rotate production auth secret",
          },
          cfg,
        );

        expect(isInterrupted(paused)).toBe(true);
        if (isInterrupted(paused)) {
          const payload = paused.__interrupt__[0]?.value as HitlInterruptPayload;
          expect(payload.kind).toBe("high_risk_approval");
          expect(payload.riskScore).toBeGreaterThanOrEqual(50);
        }
        expect(saver1.countCheckpoints("cross-proc-409")).toBeGreaterThanOrEqual(2);
      } finally {
        saver1.close();
      }

      // Process 2: brand new SQLite connection & freshly compiled graph resumes cleanly
      const saver2 = new NodeSqliteSaver(dbPath);
      try {
        const graph2 = buildReleaseApprovalGraph({ checkpointer: saver2 });
        const snap = await graph2.getState(cfg);
        expect(snap.next).toEqual(["human_approval_gate"]);

        const decision: ApprovalDecision = {
          approved: true,
          reviewer: "lead-eng",
          comment: "Approved after staging soak",
        };
        const finished = await graph2.invoke(new Command({ resume: decision }), cfg);

        expect(finished.status).toBe("deployed");
        expect(finished.deployResult).toContain("approved_by:lead-eng");
        // Crucial durability proof: earlier expensive nodes were NOT re-executed on resume!
        expect(finished.nodeExecutions.analyze_patch).toBe(1);
        expect(finished.nodeExecutions.run_static_checks).toBe(1);
        expect(finished.nodeExecutions.human_approval_gate).toBe(1);
        expect(finished.nodeExecutions.deploy_patch).toBe(1);
      } finally {
        saver2.close();
      }
    });
  });

  it("fast-tracks low-risk patches, handles HITL rejection, and enforces Zod schema on resume", async () => {
    await withTempDb(async (dbPath) => {
      const saver = new NodeSqliteSaver(dbPath);
      try {
        const graph = buildReleaseApprovalGraph({ checkpointer: saver });

        // 1. Low-risk patch skips HITL completely
        const lowRisk = await graph.invoke(
          {
            ticketId: "TICKET-LOW",
            targetFile: "README.md",
            proposedPatch: "+ minor typo fix",
          },
          { configurable: { thread_id: "low-risk-1" } },
        );
        expect(lowRisk.status).toBe("deployed");
        expect(lowRisk.riskScore).toBeLessThan(50);
        expect(lowRisk.nodeExecutions.human_approval_gate).toBeUndefined();

        // 2. High-risk patch with invalid resume payload rejected cleanly by Zod
        const badCfg = { configurable: { thread_id: "zod-check-1" } };
        await graph.invoke(
          {
            ticketId: "TICKET-BAD",
            targetFile: "src/billing/charge.ts",
            proposedPatch: "+ DELETE FROM invoices;",
          },
          badCfg,
        );
        await expect(
          graph.invoke(new Command({ resume: { approved: "yes_string" } }), badCfg),
        ).rejects.toThrow();

        // 3. Valid rejection on a suspended gate routes cleanly to rollback_rejected
        const rejCfg = { configurable: { thread_id: "reject-check-1" } };
        await graph.invoke(
          {
            ticketId: "TICKET-REJ",
            targetFile: "src/billing/charge.ts",
            proposedPatch: "+ DELETE FROM invoices;",
          },
          rejCfg,
        );
        const rejected = await graph.invoke(
          new Command({
            resume: { approved: false, reviewer: "security", reason: "Unscoped DELETE" },
          }),
          rejCfg,
        );
        expect(rejected.status).toBe("rejected");
        expect(rejected.deployResult).toContain("ABORTED TICKET-REJ");
        expect(rejected.nodeExecutions.rollback_rejected).toBe(1);
      } finally {
        saver.close();
      }
    });
  });

  it("supports SQLite checkpoint time-travel history and forking a rejected run into approval", async () => {
    await withTempDb(async (dbPath) => {
      const saver = new NodeSqliteSaver(dbPath);
      try {
        const graph = buildReleaseApprovalGraph({ checkpointer: saver });
        const cfg = { configurable: { thread_id: "fork-512" } };

        await graph.invoke(
          {
            ticketId: "TICKET-512",
            targetFile: "src/auth/session.ts",
            proposedPatch: "+ // update production session ttl",
          },
          cfg,
        );
        const firstOutcome = await graph.invoke(
          new Command({
            resume: { approved: false, reviewer: "alice", reason: "Need canary metrics first" },
          }),
          cfg,
        );
        expect(firstOutcome.status).toBe("rejected");

        // Walk SQLite checkpoint history and locate the pre-approval checkpoint
        let preGateCheckpointId: string | undefined;
        for await (const stateSnap of graph.getStateHistory(cfg)) {
          if (stateSnap.next.includes("human_approval_gate")) {
            preGateCheckpointId = stateSnap.config.configurable?.checkpoint_id as string;
            break;
          }
        }
        expect(preGateCheckpointId).toBeDefined();

        // Fork cleanly from that historical checkpoint via updateState() (immutable history!)
        const forkedConfig = await graph.updateState(
          { configurable: { thread_id: "fork-512", checkpoint_id: preGateCheckpointId } },
          { auditTrail: ["[time_travel_fork] Re-opening approval gate"] },
        );
        const forkedPaused = await graph.invoke(null, forkedConfig);
        expect(isInterrupted(forkedPaused)).toBe(true);

        const forkedOutcome = await graph.invoke(
          new Command({
            resume: { approved: true, reviewer: "bob", comment: "Canary green" },
          }),
          cfg,
        );
        expect(forkedOutcome.status).toBe("deployed");
        expect(forkedOutcome.deployResult).toContain("approved_by:bob");
        expect(forkedOutcome.auditTrail.some((l) => l.includes("time_travel_fork"))).toBe(true);
        expect(saver.listThreads()).toEqual(["fork-512"]);
      } finally {
        saver.close();
      }
    });
  });
});
