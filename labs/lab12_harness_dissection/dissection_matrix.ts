/**
 * Lab 12 · Module 4: 10 维度前沿 Harness 横向架构拆解矩阵
 *
 * 对比对象：
 *   A. Claude Code / Claude Agent SDK (`@anthropic-ai/claude-agent-sdk`)
 *   B. DeepSeek Harness (`dsh`) + Cordis
 *   C. Phase 3 自研生产目标（Forge Harness · 融合二者精华）
 */

export interface DissectionDimension {
  id: string;
  dimension: string;
  claudeCodeSdk: string;
  deepseekDshCordis: string;
  phase3Decision: string;
  adoptedFrom: "Claude SDK" | "dsh / Cordis" | "Fused Both";
}

export const DISSECTION_MATRIX: readonly DissectionDimension[] = [
  {
    id: "kernel",
    dimension: "1. Kernel & Extensibility",
    claudeCodeSdk: "Two-process model: host Node app talks to bundled native CLI binary; extensible via hooks & MCP",
    deepseekDshCordis: "Everything-is-a-plugin Cordis microkernel: typed Service DI, reactive inject(), LIFO async disposers",
    phase3Decision: "Single-process Cordis-style TypeScript microkernel (0 loop edits across plugins, hot-swappable services)",
    adoptedFrom: "dsh / Cordis",
  },
  {
    id: "config",
    dimension: "2. Configuration & Mutation Boundary",
    claudeCodeSdk: "Hierarchical CLAUDE.md + settings.json (user / project / local) + .claude/skills & .claude/agents",
    deepseekDshCordis: "4-layer patch stack (Profile -> Locked Base -> Mutable Genome -> Runtime CLI) enabling safe RSI",
    phase3Decision: "4-layer config stack WITH CLAUDE.md/AGENTS.md project discovery + immutable audit base lock",
    adoptedFrom: "Fused Both",
  },
  {
    id: "state",
    dimension: "3. Session State & Replay",
    claudeCodeSdk: "JSONL session transcripts with resume/fork session IDs managed inside CLI subprocess",
    deepseekDshCordis: "'Model-Visible Means Logged': single-source Append-Only EventLog + pure dsh-session-projection",
    phase3Decision: "SQLite (node:sqlite WAL) + JSONL dual EventStore with pure deterministic multi-provider projectors",
    adoptedFrom: "dsh / Cordis",
  },
  {
    id: "streaming",
    dimension: "4. Host SDK & Streaming API",
    claudeCodeSdk: "Ergonomic `for await (const msg of query({ prompt, options }))` AsyncGenerator + AbortSignal",
    deepseekDshCordis: "Event-bus & projection subscribers inside Cordis context; headless/sdk CLI profiles",
    phase3Decision: "Expose Claude-style `for await` AsyncGenerator `query()` backed directly by EventStore commits",
    adoptedFrom: "Claude SDK",
  },
  {
    id: "permissions",
    dimension: "5. Permission & Hook Pipeline",
    claudeCodeSdk: "Strict 6-step pipeline (PreToolUse -> Deny -> Ask -> 6 Modes -> Allow -> canUseTool); hooks can rewrite input",
    deepseekDshCordis: "Cordis ctx.on() middleware hooks & sandbox policy plugins (flexible, no fixed 6-step standard)",
    phase3Decision: "Adopt the exact 6-step Permission Pipeline + regex-matched PreToolUse/PostToolUse/PreCompact hooks",
    adoptedFrom: "Claude SDK",
  },
  {
    id: "tools_cache",
    dimension: "6. Tool Scaling & Prompt Caching",
    claudeCodeSdk: "Deferred Tool Search freezes `tools[]` prefix; inline `tool_reference` preserves Anthropic cache breakpoints",
    deepseekDshCordis: "Byte-frozen system prompt & tool schemas + DeepSeek `reasoning_content` preservation across turns",
    phase3Decision: "Deferred Tool Search by default + Provider-specific cache projectors (DeepSeek prefix + Anthropic breakpoints)",
    adoptedFrom: "Fused Both",
  },
  {
    id: "isolation",
    dimension: "7. Parallelism & Worktree Isolation",
    claudeCodeSdk: "Declarative subagents (.claude/agents/*.md) + `isolation: worktree` automatic clean branch checkouts",
    deepseekDshCordis: "External git worktree sandbox + parallel eval runner + background task management",
    phase3Decision: "First-class WorktreeLane service (Lab 08) + Subagent/Team plugin (Lab 09) with selective RAII teardown",
    adoptedFrom: "Fused Both",
  },
  {
    id: "providers",
    dimension: "8. Model Provider Portability",
    claudeCodeSdk: "Coupled to Anthropic Claude family (Bedrock/Vertex/API)",
    deepseekDshCordis: "Multi-provider adapter architecture (DeepSeek first-class, OpenAI-compatible, Anthropic)",
    phase3Decision: "Provider-agnostic `IModelProvider` interface supporting DeepSeek, Anthropic, OpenAI & local vLLM/Ollama",
    adoptedFrom: "dsh / Cordis",
  },
  {
    id: "evals",
    dimension: "9. Verification & Self-Evolution",
    claudeCodeSdk: "Hooks + user-defined test commands; no built-in statistical regression gate",
    deepseekDshCordis: "HarnessDev K=3 denoised gate + Meta-Harness raw trace export + Append-Only SIM evolution memory",
    phase3Decision: "Built-in K=3 multi-bucket regression gate + independent Verifier + lossless trace export for RSI",
    adoptedFrom: "dsh / Cordis",
  },
  {
    id: "ue5_cpp",
    dimension: "10. C++ / UE5 & Commercial Studio Fit",
    claudeCodeSdk: "Strong developer UX, but closed CLI binary limits custom UE5 UBT/Editor/Perforce kernel plugins",
    deepseekDshCordis: "Designed for white-box studio-genome plugins, headless CI, and locked-kernel compliance",
    phase3Decision: "Own a clean TypeScript monorepo (`@forge/core`, `@forge/cli`, `@forge/mcp`, `@forge/eval`) deployable anywhere",
    adoptedFrom: "Fused Both",
  },
];
