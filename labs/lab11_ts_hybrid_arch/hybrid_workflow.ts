/**
 * Lab 11 · Module 4: 混合商业生产架构（外层 LangGraph.js × 内层白盒 TS Harness）
 *
 * 2026 生产级黄金双层分工：
 *   - 外层（LangGraph.js + Lab 10 NodeSqliteSaver）：
 *       管跨进程持久化业务工作流、风险路由与跨小时/跨天 HITL `interrupt()` 审批；
 *   - 内层（TsMiniKernel + 原生 stdio MCP + AbortSignal）：
 *       在 `investigate_with_harness` 开放式排障节点内按需拉起；
 *       在 `try { ... } finally { await innerKernel.disposeAll(); }` 块内确保：
 *         1. 吞掉 60+ 行原始高噪音心跳日志，只向 SQLite 状态机写回极简结构化 `DistilledFinding`；
 *         2. 在进入外层 HITL 休眠挂起前，100% 销毁 MCP 子进程，绝不残留僵尸进程！
 */

import path from "node:path";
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
import {
  TsMiniKernel,
  runInnerHarnessLoop,
  type TsLlmTransport,
} from "./ts_mini_kernel.js";
import { mountMcpBridgePlugin, type StdioMcpClient } from "./ts_mcp_bridge.js";

export const DistilledFindingSchema = z.object({
  rootCause: z.string().min(1),
  affectedNodes: z.number().int().min(0),
  riskScore: z.number().min(0).max(100),
  recommendedAction: z.string().min(1),
});

export type DistilledFinding = z.infer<typeof DistilledFindingSchema>;

export const HybridApprovalSchema = z.discriminatedUnion("approved", [
  z.object({ approved: z.literal(true), approver: z.string().min(1) }),
  z.object({ approved: z.literal(false), approver: z.string().min(1), reason: z.string().min(1) }),
]);

export type HybridApproval = z.infer<typeof HybridApprovalSchema>;

export const HybridIncidentAnnotation = Annotation.Root({
  incidentId: Annotation<string>(),
  serviceName: Annotation<string>(),
  finding: Annotation<DistilledFinding | null>({
    reducer: (_p, n) => n,
    default: () => null,
  }),
  rawNoiseChars: Annotation<number>({
    reducer: (_p, n) => n,
    default: () => 0,
  }),
  distilledChars: Annotation<number>({
    reducer: (_p, n) => n,
    default: () => 0,
  }),
  mcpToolsInvoked: Annotation<string[]>({
    reducer: (_p, n) => n,
    default: () => [],
  }),
  mcpChildAliveAfterNode: Annotation<boolean>({
    reducer: (_p, n) => n,
    default: () => false,
  }),
  approval: Annotation<HybridApproval | null>({
    reducer: (_p, n) => n,
    default: () => null,
  }),
  outcome: Annotation<string>({
    reducer: (_p, n) => n,
    default: () => "pending",
  }),
  auditLog: Annotation<string[]>({
    reducer: (prev, next) => [...prev, ...next],
    default: () => [],
  }),
});

export type HybridIncidentState = typeof HybridIncidentAnnotation.State;

/**
 * 零 API 成本确定性内层 Transport：模拟多轮调用真实 MCP 工具并输出结构化 JSON 结论。
 */
export function createScriptedInvestigationTransport(): TsLlmTransport {
  let step = 0;
  return {
    async complete({ messages }) {
      step += 1;
      if (step === 1) {
        const userText = messages.find((m) => m.role === "user")?.content ?? "";
        const svcMatch = userText.match(/service='([^']+)'/);
        const service = svcMatch?.[1] ?? "payment-gateway";
        return {
          content: "",
          toolCalls: [
            {
              id: "call_mcp_logs",
              name: "mcp__telemetry__query_telemetry_logs",
              argumentsRaw: JSON.stringify({ service }),
            },
          ],
        };
      }
      if (step === 2) {
        const logOut = messages[messages.length - 1]?.content ?? "";
        const codeMatch = logOut.match(/code=([A-Z0-9_]+)/);
        const nodesMatch = logOut.match(/affected_nodes=(\d+)/);
        return {
          content: "",
          toolCalls: [
            {
              id: "call_mcp_blast",
              name: "mcp__telemetry__calc_blast_radius",
              argumentsRaw: JSON.stringify({
                error_code: codeMatch?.[1] ?? "UNKNOWN",
                affected_nodes: Number(nodesMatch?.[1] ?? 1),
              }),
            },
          ],
        };
      }

      const blastJson = JSON.parse(messages[messages.length - 1]?.content ?? "{}") as {
        error_code?: string;
        affected_nodes?: number;
        risk_score?: number;
        recommended_action?: string;
      };
      const distilled: DistilledFinding = {
        rootCause: blastJson.error_code ?? "UNKNOWN",
        affectedNodes: blastJson.affected_nodes ?? 1,
        riskScore: blastJson.risk_score ?? 50,
        recommendedAction: blastJson.recommended_action ?? "Manual triage",
      };
      return {
        content: JSON.stringify(distilled),
        toolCalls: [],
      };
    },
  };
}

export function buildHybridIncidentGraph(options: {
  checkpointer: BaseCheckpointSaver;
  transportFactory?: () => TsLlmTransport;
  mcpServerPath?: string;
  onMcpClientCreated?: (client: StdioMcpClient) => void;
}) {
  const serverPath =
    options.mcpServerPath ?? path.resolve(import.meta.dirname, "mcp_server.mjs");
  const transportFactory = options.transportFactory ?? createScriptedInvestigationTransport;

  // 节点 1（内层白盒 TS Harness + 原生 MCP + RAII 即用即焚！）
  const investigateWithHarnessNode = async (state: HybridIncidentState) => {
    const innerKernel = new TsMiniKernel();
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort("inner_harness_timeout"), 10_000);
    let mcpClient: StdioMcpClient | null = null;

    try {
      await innerKernel.mount("telemetry_mcp", async (scope) => {
        mcpClient = await mountMcpBridgePlugin({
          scope,
          alias: "telemetry",
          serverScriptPath: serverPath,
          signal: controller.signal,
        });
        options.onMcpClientCreated?.(mcpClient);
      });

      const run = await runInnerHarnessLoop({
        kernel: innerKernel,
        transport: transportFactory(),
        systemPrompt:
          "Investigate the production incident using MCP tools and return ONLY JSON matching {rootCause, affectedNodes, riskScore, recommendedAction}.",
        userPrompt: `Investigate incident='${state.incidentId}' for service='${state.serviceName}'.`,
        maxTurns: 5,
        signal: controller.signal,
      });

      const jsonMatch = run.finalAnswer.match(/\{[\s\S]*\}/);
      const parsed = DistilledFindingSchema.parse(JSON.parse(jsonMatch ? jsonMatch[0] : run.finalAnswer));
      const distilledJson = JSON.stringify(parsed);

      // 关键边界：先在 finally 外记录提取结果，随后立即 disposeAll() 回收 MCP 子进程！
      await innerKernel.disposeAll();
      const aliveAfter = mcpClient ? (mcpClient as StdioMcpClient).alive : false;

      return {
        finding: parsed,
        rawNoiseChars: run.rawToolOutputChars,
        distilledChars: distilledJson.length,
        mcpToolsInvoked: run.toolCallsExecuted,
        mcpChildAliveAfterNode: aliveAfter,
        auditLog: [
          `[inner_harness] rootCause=${parsed.rootCause} risk=${parsed.riskScore} (shielded ${run.rawToolOutputChars} -> ${distilledJson.length} chars; mcpAlive=${aliveAfter})`,
        ],
      };
    } finally {
      clearTimeout(timer);
      await innerKernel.disposeAll();
    }
  };

  const routeByRisk = (state: HybridIncidentState): "human_approval" | "apply_remediation" => {
    return (state.finding?.riskScore ?? 100) >= 50 ? "human_approval" : "apply_remediation";
  };

  const humanApprovalNode = async (state: HybridIncidentState) => {
    const raw = interrupt({
      kind: "hybrid_remediation_approval",
      incidentId: state.incidentId,
      finding: state.finding,
      note: "Inner MCP subprocess already terminated before suspension (0 orphan procs).",
    });
    const decision = HybridApprovalSchema.parse(raw);
    if (decision.approved) {
      return new Command({
        goto: "apply_remediation",
        update: {
          approval: decision,
          auditLog: [`[outer_hitl] APPROVED by ${decision.approver}`],
        },
      });
    }
    return new Command({
      goto: "close_rejected",
      update: {
        approval: decision,
        auditLog: [`[outer_hitl] REJECTED by ${decision.approver}: ${decision.reason}`],
      },
    });
  };

  const applyRemediationNode = async (state: HybridIncidentState) => {
    const action = state.finding?.recommendedAction ?? "noop";
    const by = state.approval ? `approved:${state.approval.approver}` : "auto_fast_track";
    return {
      outcome: `REMEDIATED (${by}): ${action}`,
      auditLog: [`[apply_remediation] ${action}`],
    };
  };

  const closeRejectedNode = async (state: HybridIncidentState) => {
    const reason = state.approval && !state.approval.approved ? state.approval.reason : "rejected";
    return {
      outcome: `ABORTED: ${reason}`,
      auditLog: [`[close_rejected] ${reason}`],
    };
  };

  return new StateGraph(HybridIncidentAnnotation)
    .addNode("investigate_with_harness", investigateWithHarnessNode)
    .addNode("human_approval", humanApprovalNode, {
      ends: ["apply_remediation", "close_rejected"],
    })
    .addNode("apply_remediation", applyRemediationNode)
    .addNode("close_rejected", closeRejectedNode)
    .addEdge(START, "investigate_with_harness")
    .addConditionalEdges("investigate_with_harness", routeByRisk, {
      human_approval: "human_approval",
      apply_remediation: "apply_remediation",
    })
    .addEdge("apply_remediation", END)
    .addEdge("close_rejected", END)
    .compile({ checkpointer: options.checkpointer });
}
