/**
 * Lab 10 · Module 2: 商业级持久化 LangGraph.js 状态机与跨进程 HITL 审批门禁
 *
 * TypeScript + Zod + LangGraph.js 工程威力展示：
 *   1. 编译期强类型状态通道（`Annotation.Root`）+ Append-Only `auditTrail` Reducer；
 *   2. 确定性风险路由：低风险变更（riskScore < 50）自动 Fast-Track 直通发布，
 *      高风险变更（riskScore >= 50）强制进入 `human_approval_gate`；
 *   3. 真正的跨进程 HITL：`interrupt(payload)` 冻结执行并将快照落盘 SQLite，
 *      进程可以彻底退出；数小时后新进程加载同一 SQLite 文件，通过
 *      `new Command({ resume: decision })` 精准从中断节点续跑，绝不重复执行前置节点！
 *   4. 严格 Zod 运行时契约：外部传入的审批恢复载荷先经 `ApprovalDecisionSchema.parse()` 校验，
 *      防止脏数据污染状态机！
 */

import {
  Annotation,
  Command,
  END,
  START,
  StateGraph,
  interrupt,
  type BaseCheckpointSaver,
} from "@langchain/langgraph";
import { z } from "zod";

export const ApprovalDecisionSchema = z.discriminatedUnion("approved", [
  z.object({
    approved: z.literal(true),
    reviewer: z.string().min(1),
    comment: z.string().optional(),
  }),
  z.object({
    approved: z.literal(false),
    reviewer: z.string().min(1),
    reason: z.string().min(1),
  }),
]);

export type ApprovalDecision = z.infer<typeof ApprovalDecisionSchema>;

export interface HitlInterruptPayload {
  kind: "high_risk_approval";
  ticketId: string;
  targetFile: string;
  riskScore: number;
  riskReasons: string[];
  analysisSummary: string;
  prompt: string;
}

export type PatchAnalyzerFn = (input: {
  ticketId: string;
  targetFile: string;
  proposedPatch: string;
}) => Promise<{ summary: string }>;

export const ReleaseStateAnnotation = Annotation.Root({
  ticketId: Annotation<string>(),
  targetFile: Annotation<string>(),
  proposedPatch: Annotation<string>(),
  riskScore: Annotation<number>({
    reducer: (_prev, next) => next,
    default: () => 0,
  }),
  riskReasons: Annotation<string[]>({
    reducer: (_prev, next) => next,
    default: () => [],
  }),
  analysisSummary: Annotation<string>({
    reducer: (_prev, next) => next,
    default: () => "",
  }),
  approvalDecision: Annotation<ApprovalDecision | null>({
    reducer: (_prev, next) => next,
    default: () => null,
  }),
  status: Annotation<"pending" | "analyzed" | "awaiting_approval" | "deployed" | "rejected">({
    reducer: (_prev, next) => next,
    default: () => "pending",
  }),
  deployResult: Annotation<string>({
    reducer: (_prev, next) => next,
    default: () => "",
  }),
  // Append-Only 审计轨迹（类似 Lab 02 EventStore 的状态机视图）
  auditTrail: Annotation<string[]>({
    reducer: (prev, next) => [...prev, ...next],
    default: () => [],
  }),
  // 精确记录每个节点被执行的次数，用于数学证明：interrupt/resume 绝不重跑前置昂贵节点！
  nodeExecutions: Annotation<Record<string, number>>({
    reducer: (prev, next) => {
      const merged: Record<string, number> = { ...prev };
      for (const [k, delta] of Object.entries(next)) {
        merged[k] = (merged[k] ?? 0) + delta;
      }
      return merged;
    },
    default: () => ({}),
  }),
});

export type ReleaseState = typeof ReleaseStateAnnotation.State;

const HIGH_RISK_RULES: ReadonlyArray<{ pattern: RegExp; weight: number; reason: string }> = [
  { pattern: /auth|token|jwt|secret/i, weight: 40, reason: "touches_auth_or_credentials" },
  { pattern: /drop\s+table|delete\s+from|truncate/i, weight: 55, reason: "destructive_sql_statement" },
  { pattern: /billing|payment|invoice|tax/i, weight: 35, reason: "touches_billing_logic" },
  { pattern: /rm\s+-rf|unlinkSync|rmdir/i, weight: 50, reason: "destructive_filesystem_op" },
  { pattern: /production|prod_config/i, weight: 30, reason: "production_config_change" },
];

export function scorePatchRisk(targetFile: string, patch: string): { score: number; reasons: string[] } {
  const haystack = `${targetFile}\n${patch}`;
  let score = 10;
  const reasons: string[] = [];
  for (const rule of HIGH_RISK_RULES) {
    if (rule.pattern.test(haystack)) {
      score += rule.weight;
      reasons.push(rule.reason);
    }
  }
  if (patch.length > 400) {
    score += 15;
    reasons.push("large_diff_footprint");
  }
  return { score: Math.min(100, score), reasons };
}

export async function defaultDeterministicAnalyzer(input: {
  ticketId: string;
  targetFile: string;
  proposedPatch: string;
}): Promise<{ summary: string }> {
  const lineCount = input.proposedPatch.split(/\r?\n/).length;
  return {
    summary: `Analyzed ${input.ticketId} (${input.targetFile}, ${lineCount} lines) deterministically.`,
  };
}

export function buildReleaseApprovalGraph(options: {
  checkpointer: BaseCheckpointSaver;
  analyzer?: PatchAnalyzerFn;
}) {
  const analyzer = options.analyzer ?? defaultDeterministicAnalyzer;

  const analyzePatchNode = async (state: ReleaseState) => {
    const { summary } = await analyzer({
      ticketId: state.ticketId,
      targetFile: state.targetFile,
      proposedPatch: state.proposedPatch,
    });
    return {
      analysisSummary: summary,
      status: "analyzed" as const,
      auditTrail: [`[analyze_patch] ${summary}`],
      nodeExecutions: { analyze_patch: 1 },
    };
  };

  const runStaticChecksNode = async (state: ReleaseState) => {
    const { score, reasons } = scorePatchRisk(state.targetFile, state.proposedPatch);
    const label = score >= 50 ? "HIGH_RISK -> HITL_REQUIRED" : "LOW_RISK -> FAST_TRACK";
    return {
      riskScore: score,
      riskReasons: reasons,
      status: score >= 50 ? ("awaiting_approval" as const) : ("analyzed" as const),
      auditTrail: [`[run_static_checks] score=${score} (${label}) reasons=[${reasons.join(", ")}]`],
      nodeExecutions: { run_static_checks: 1 },
    };
  };

  const routeAfterChecks = (state: ReleaseState): "human_approval_gate" | "deploy_patch" => {
    return state.riskScore >= 50 ? "human_approval_gate" : "deploy_patch";
  };

  const humanApprovalGateNode = async (state: ReleaseState) => {
    const payload: HitlInterruptPayload = {
      kind: "high_risk_approval",
      ticketId: state.ticketId,
      targetFile: state.targetFile,
      riskScore: state.riskScore,
      riskReasons: state.riskReasons,
      analysisSummary: state.analysisSummary,
      prompt: `Approve deployment of ${state.ticketId} (${state.targetFile}, risk=${state.riskScore})?`,
    };

    // 关键原语：此处立刻冻结状态机并持久化到 SQLite！进程可以彻底退出。
    // 当后续进程调用 Command({ resume: decision }) 时，此处返回 decision。
    const rawDecision = interrupt<HitlInterruptPayload, unknown>(payload);
    const decision = ApprovalDecisionSchema.parse(rawDecision);

    if (decision.approved) {
      return new Command({
        goto: "deploy_patch",
        update: {
          approvalDecision: decision,
          auditTrail: [
            `[human_approval_gate] APPROVED by ${decision.reviewer}${decision.comment ? ` (${decision.comment})` : ""}`,
          ],
          nodeExecutions: { human_approval_gate: 1 },
        },
      });
    }

    return new Command({
      goto: "rollback_rejected",
      update: {
        approvalDecision: decision,
        auditTrail: [`[human_approval_gate] REJECTED by ${decision.reviewer}: ${decision.reason}`],
        nodeExecutions: { human_approval_gate: 1 },
      },
    });
  };

  const deployPatchNode = async (state: ReleaseState) => {
    const mode = state.approvalDecision ? `approved_by:${state.approvalDecision.reviewer}` : "fast_track";
    const result = `DEPLOYED ${state.ticketId} -> ${state.targetFile} (${mode})`;
    return {
      status: "deployed" as const,
      deployResult: result,
      auditTrail: [`[deploy_patch] ${result}`],
      nodeExecutions: { deploy_patch: 1 },
    };
  };

  const rollbackRejectedNode = async (state: ReleaseState) => {
    const reason =
      state.approvalDecision && !state.approvalDecision.approved
        ? state.approvalDecision.reason
        : "manual_rejection";
    const result = `ABORTED ${state.ticketId}: ${reason}`;
    return {
      status: "rejected" as const,
      deployResult: result,
      auditTrail: [`[rollback_rejected] ${result}`],
      nodeExecutions: { rollback_rejected: 1 },
    };
  };

  const builder = new StateGraph(ReleaseStateAnnotation)
    .addNode("analyze_patch", analyzePatchNode)
    .addNode("run_static_checks", runStaticChecksNode)
    .addNode("human_approval_gate", humanApprovalGateNode, {
      ends: ["deploy_patch", "rollback_rejected"],
    })
    .addNode("deploy_patch", deployPatchNode)
    .addNode("rollback_rejected", rollbackRejectedNode)
    .addEdge(START, "analyze_patch")
    .addEdge("analyze_patch", "run_static_checks")
    .addConditionalEdges("run_static_checks", routeAfterChecks, {
      human_approval_gate: "human_approval_gate",
      deploy_patch: "deploy_patch",
    })
    .addEdge("deploy_patch", END)
    .addEdge("rollback_rejected", END);

  return builder.compile({ checkpointer: options.checkpointer });
}
