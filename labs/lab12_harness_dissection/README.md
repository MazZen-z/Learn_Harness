# Lab 12 · Frontier Harness Dissection: Claude Agent SDK vs. DeepSeek `dsh` / Cordis → Phase 3 RFC

> **Stage 2B Finale & Bridge to Phase 3** · Complete side-by-side white-box architectural dissection of the two defining 2025–2026 coding harness paradigms, proven in runnable TypeScript + strict Vitest assertions, culminating in the formal **[`PHASE3_RFC.md`](./PHASE3_RFC.md)** blueprint for building a standalone commercial TypeScript Harness.

---

## Why This Lab Exists

Before writing line 1 of a commercial TypeScript Harness (Phase 3), a senior systems engineer does not guess architecture from hype — you dissect the two best production blueprints side by side, isolate where each excels and where each has hidden footguns, and fuse their complementary strengths into frozen TypeScript interfaces:

1. **Claude Code / `@anthropic-ai/claude-agent-sdk`**: Sets the gold standard for **developer ergonomics (`for await` AsyncGenerator)**, **defense-in-depth 6-step permissions**, **Deferred Tool Search (prefix KV-cache preservation)**, and **declarative subagent / worktree UX** — but couples tightly to a closed native CLI subprocess and the Anthropic model family.
2. **DeepSeek Harness (`dsh` / Cordis)**: Sets the gold standard for **spatial & temporal plugin composability (Cordis typed DI + reactive `inject()` + LIFO async RAII)**, **4-layer immutable config isolation**, **single-source EventLog with pure multi-provider projection**, and **`K=3` statistical regression gating** — without locking into one model vendor.

---

## 10-Dimension Head-to-Head Dissection Matrix

| # | Dimension | Claude Code / Agent SDK | DeepSeek Harness (`dsh` / Cordis) | Phase 3 Decision (`Forge Harness`) | Adopted From |
| :-: | :--- | :--- | :--- | :--- | :--- |
| 1 | **Kernel & Extensibility** | 2-process host ↔ closed native CLI binary; extensible via hooks & MCP | Everything-is-a-plugin Cordis microkernel (`provide`/`inject`/LIFO RAII) | Single-process Cordis-style TypeScript microkernel (0 loop edits across plugins) | `dsh / Cordis` |
| 2 | **Config & Mutation Boundary** | Hierarchical `CLAUDE.md` + `settings.json` + `.claude/skills` | 4-layer patch stack (Profile → Locked Base → Mutable Genome → CLI) | 4-layer stack **with** `CLAUDE.md`/`AGENTS.md` discovery + immutable audit lock | **Fused Both** |
| 3 | **Session State & Replay** | JSONL transcripts managed inside CLI subprocess | *"Model-Visible Means Logged"*: Append-Only EventLog + pure projection | `node:sqlite` WAL + JSONL dual EventStore + deterministic projectors | `dsh / Cordis` |
| 4 | **Host SDK & Streaming API** | `for await (const ev of query(...))` AsyncGenerator + `AbortSignal` | Cordis event-bus subscribers + headless/sdk profiles | Claude-style `for await` AsyncGenerator `query()` backed by EventStore | `Claude SDK` |
| 5 | **Permission & Hook Pipeline** | Strict 6-step pipeline (`PreToolUse` → Deny → Ask → Mode → Allow → `canUseTool`) | Flexible `ctx.on()` middleware hooks (no fixed 6-step standard) | Exact 6-step Permission Pipeline + regex `PreToolUse`/`PostToolUse` hooks | `Claude SDK` |
| 6 | **Tool Scaling & KV Cache** | Deferred Tool Search freezes `tools[]`; inline `tool_reference` blocks | Byte-frozen prompt/schemas + DeepSeek `reasoning_content` preservation | Deferred Tool Search by default + provider-specific cache projectors | **Fused Both** |
| 7 | **Parallelism & Isolation** | `.claude/agents/*.md` + `isolation: worktree` | External git worktree sandbox + parallel eval runner | First-class WorktreeLane (Lab 08) + Team/Verifier plugin (Lab 09) | **Fused Both** |
| 8 | **Model Portability** | Coupled to Anthropic Claude family | Multi-provider adapters (DeepSeek, OpenAI-compatible, Anthropic) | Provider-agnostic `IModelProvider` (DeepSeek / Anthropic / OpenAI / vLLM) | `dsh / Cordis` |
| 9 | **Verification & Evolution** | Hooks + user commands; no built-in statistical gate | HarnessDev `K=3` denoised gate + Meta-Harness raw trace export + SIM | Built-in `K=3` multi-bucket regression gate + independent Verifier | `dsh / Cordis` |
| 10 | **C++ / UE5 & Studio Fit** | Strong UX, but closed CLI limits custom UBT/Editor/P4 kernel plugins | White-box studio-genome plugins, headless CI, locked-kernel compliance | Owned TS monorepo (`@forge/core`, `@forge/cli`, `@forge/mcp`, `@forge/eval`) | **Fused Both** |

---

## Critical Engineering Invariants Proven in Code

### 1. The `acceptEdits` Permission Footgun (`claude_sdk_patterns.ts`)
In Claude Agent SDK's exact 6-step evaluation order:
`1:PreToolUse` → `2:DenyRules` → `3:AskRules` → `4:PermissionMode` → `5:AllowRules` → `6:canUseTool`

- **Footgun**: When `permissionMode === "acceptEdits"`, Step 4 immediately approves file edits and **short-circuits before Step 6 (`canUseTool`)**! Any security check written only in `canUseTool` is silently skipped.
- **Fix Proven**: Register mandatory policies in Step 1 (`PreToolUse`). Returning `permissionDecision: "ask"` overrides `acceptEdits` and forces Step 6 host confirmation; returning `updatedInput` safely rewrites arguments (e.g. injecting `--dry-run`) before execution.

### 2. Deferred Tool Search Prefix Savings (`claude_sdk_patterns.ts`)
- Sending 18 MCP/domain tool schemas eagerly on every turn bloats `tools[]` to **5,193 chars** and invalidates the prefix KV cache whenever tools are added/removed.
- Freezing `tools[]` to Core Tools + `tool_search` drops the hot prefix to **490 chars** (**90.6% prefix reduction**) while discovering deferred tools dynamically as inline `tool_reference` blocks.

### 3. Cordis Reactive Spatial `inject()` & Cascade LIFO Disposal (`dsh_cordis_patterns.ts`)
- A consumer plugin calling `ctx.inject(["sessionStore", "modelProvider"], setup)` stays dormant while dependencies are missing, activates automatically the instant all dependencies mount, and **cascades async LIFO teardown immediately** if any upstream provider is revoked.

### 4. Single EventLog → Multi-Provider Pure Projection (`dsh_cordis_patterns.ts`)
- One immutable `DshSessionEvent[]` array projects cleanly without mutation into:
  - **DeepSeek Wire Format** (preserving `reasoning_content` across turns), AND
  - **Anthropic Wire Format** (mapping `tool_use`/`tool_result` + explicit `cache_control: { type: "ephemeral" }` breakpoints).

---

## Module Map

| File | Purpose |
| :--- | :--- |
| [`claude_sdk_patterns.ts`](./claude_sdk_patterns.ts) | Exact 6-step Claude Permission Pipeline + `DeferredToolSearchIndex` + prefix budget estimator |
| [`dsh_cordis_patterns.ts`](./dsh_cordis_patterns.ts) | Spatial reactive `CordisContext` (`provide`/`inject`/cascade LIFO) + 4-layer config lock + dual-provider pure projectors |
| [`phase3_contracts.ts`](./phase3_contracts.ts) | Frozen Phase 3 TypeScript interfaces + runnable fused `runFusedForgeQuery()` AsyncGenerator prototype |
| [`dissection_matrix.ts`](./dissection_matrix.ts) | Structured 10-dimension architectural comparison dataset |
| [`demo_runner.ts`](./demo_runner.ts) | End-to-end offline demonstration (`--demo-offline`, zero API keys) |
| [`tests/lab12_core.test.ts`](./tests/lab12_core.test.ts) | 4 strict Vitest suites proving all invariants above |
| [`PHASE3_RFC.md`](./PHASE3_RFC.md) | **Formal Phase 3 Standalone Commercial TypeScript Harness RFC** |
| [`visualizer.html`](./visualizer.html) | Self-contained bilingual (`中文` / `EN`) zero-CDN interactive dissection & Phase 3 blueprint walkthrough |

---

## Quick Run (Zero API Keys)

```powershell
# 1. Strict TypeScript check (0 errors across Labs 10–12)
npm run typecheck

# 2. Run all TypeScript Vitest suites (10/10 passing across Labs 10–12)
npm run test:ts

# 3. Run the live offline dissection + Phase 3 fused runtime demo
npm run lab12:offline
```

Open [`visualizer.html`](./visualizer.html) directly in any browser to step through the 6-step permission pipeline, Cordis reactive cascade, 10-dimension comparison matrix, and Phase 3 fused architecture interactively.
