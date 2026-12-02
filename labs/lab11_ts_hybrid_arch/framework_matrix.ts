/**
 * Lab 11 · Module 5: 2026 商业化 Agent 框架全景选型矩阵与架构决策器
 *
 * 面向真实商业团队选型，告别“跟风选框”，用 5 条硬工程维度给出确定性架构推荐。
 */

export interface FrameworkProfile {
  id: string;
  name: string;
  primaryLanguage: "TypeScript" | "Python" | "TypeScript / Python" | ".NET / Python";
  sweetSpot: string;
  durableHitl: "Native" | "External" | "Limited";
  pluginRaiiControl: "Full White-Box" | "Hook-Based" | "Framework-Bound";
  tradeoff: string;
}

export const FRAMEWORK_MATRIX_2026: readonly FrameworkProfile[] = [
  {
    id: "hybrid_langgraph_custom",
    name: "Hybrid: LangGraph.js (Outer) + Custom TS Harness (Inner)",
    primaryLanguage: "TypeScript",
    sweetSpot: "Enterprise approval workflows that include open-ended coding / incident investigation nodes",
    durableHitl: "Native",
    pluginRaiiControl: "Full White-Box",
    tradeoff: "Two mental models to maintain, but best separation of business durability vs inner tool freedom",
  },
  {
    id: "custom_ts_cordis",
    name: "Custom TS Harness (Cordis RAII + EventStore + MCP)",
    primaryLanguage: "TypeScript",
    sweetSpot: "Proprietary coding agents, UE5/C++ studio toolchains, strict KV-cache & worktree control",
    durableHitl: "External",
    pluginRaiiControl: "Full White-Box",
    tradeoff: "Requires owning your own kernel & evals (exactly what Phase 3 builds!)",
  },
  {
    id: "claude_agent_sdk",
    name: "Claude Agent SDK (TypeScript)",
    primaryLanguage: "TypeScript",
    sweetSpot: "Fastest path to Anthropic-native coding automation with hooks, permissions, skills & subagents",
    durableHitl: "External",
    pluginRaiiControl: "Hook-Based",
    tradeoff: "Tightly coupled to Anthropic model family & managed loop internals",
  },
  {
    id: "langgraph_js",
    name: "LangGraph.js / LangGraph",
    primaryLanguage: "TypeScript / Python",
    sweetSpot: "Deterministic business workflows, multi-day SQLite/Postgres checkpoints, time-travel auditing",
    durableHitl: "Native",
    pluginRaiiControl: "Framework-Bound",
    tradeoff: "Verbose when modeling free-form coding loops with dynamic tool discovery",
  },
  {
    id: "vercel_ai_mastra",
    name: "Vercel AI SDK / Mastra",
    primaryLanguage: "TypeScript",
    sweetSpot: "Full-stack Next.js / web SaaS apps needing streaming UI components & typed tool calls",
    durableHitl: "External",
    pluginRaiiControl: "Hook-Based",
    tradeoff: "Optimized for web UX rather than OS subprocess/worktree coding runtimes",
  },
  {
    id: "maf_crewai",
    name: "Microsoft Agent Framework (MAF) / CrewAI Flows",
    primaryLanguage: ".NET / Python",
    sweetSpot: "Azure/.NET enterprise ecosystems (MAF, successor to AutoGen+SK) or rapid Python role demos (CrewAI)",
    durableHitl: "External",
    pluginRaiiControl: "Framework-Bound",
    tradeoff: "Heavier abstraction layers; harder to guarantee Prefix KV Cache & zero-leak subprocess RAII",
  },
];

export interface ArchitectureRequirements {
  needsCrossProcessHitl: boolean;
  needsFullControlOverKvCacheAndWorktrees: boolean;
  primarySurface: "coding_cli_or_ide" | "enterprise_workflow" | "web_saas_ui";
}

export function recommendArchitecture(req: ArchitectureRequirements): {
  recommendedId: string;
  rationale: string;
} {
  if (req.needsCrossProcessHitl && req.needsFullControlOverKvCacheAndWorktrees) {
    return {
      recommendedId: "hybrid_langgraph_custom",
      rationale:
        "Use LangGraph.js for durable SQLite/Postgres HITL state outside, and mount an ephemeral white-box TS Harness + MCP inside open-ended nodes.",
    };
  }
  if (req.needsFullControlOverKvCacheAndWorktrees || req.primarySurface === "coding_cli_or_ide") {
    return {
      recommendedId: "custom_ts_cordis",
      rationale:
        "Own a thin Cordis-style RAII TypeScript kernel so you control KV cache prefix stability, git worktrees, AbortSignal, and multi-provider adapters.",
    };
  }
  if (req.needsCrossProcessHitl || req.primarySurface === "enterprise_workflow") {
    return {
      recommendedId: "langgraph_js",
      rationale:
        "Deterministic StateGraph + SQLite/Postgres checkpointer provides auditable cross-process interrupts and time-travel replay out of the box.",
    };
  }
  return {
    recommendedId: "vercel_ai_mastra",
    rationale:
      "TypeScript-native streaming UI primitives integrate cleanly into web SaaS products without custom CLI runtime overhead.",
  };
}
