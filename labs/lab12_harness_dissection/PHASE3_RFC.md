# RFC-001: Forge Harness — Standalone Commercial TypeScript Agent Harness Architecture (Phase 3 Blueprint)

> **Status**: Draft for Phase 3 Kickoff (Frozen Contracts verified in [`phase3_contracts.ts`](./phase3_contracts.ts))  
> **Working Name**: `Forge Harness` (user may rename repository/packages prior to Phase 3 bootstrap)  
> **Target Runtime**: Node.js `>= 22.16` (native `node:sqlite` WAL, `AbortSignal`, `fetch`, ESM TypeScript strict mode)  
> **Architectural Lineage**: Fuses **DeepSeek Harness (`dsh` / Cordis)** spatial microkernel + single-source event projection with **Claude Code / Agent SDK** 6-step permission pipeline + Deferred Tool Search + `AsyncGenerator` streaming DX.

---

## 1. Executive Summary & Design Goals

After completing 12 white-box labs spanning microkernels, KV-cache invariants, context compression, git worktree lanes, async multi-agent teams, LangGraph.js durable persistence, stdio MCP, and head-to-head dissection of Claude Agent SDK vs. DeepSeek `dsh`/Cordis, Phase 3 transitions from *educational labs* to a **real, standalone, commercial-grade TypeScript Agent Harness**.

### Core Design Goals
1. **Zero-Framework White-Box Core**: No opaque third-party agent framework lock-in inside the runtime loop. The hot kernel is pure TypeScript + Zod + `node:sqlite`, owned end-to-end.
2. **Spatial & Temporal Composability (`dsh` / Cordis)**: Every subsystem (EventStore, ToolRegistry, MCP Bridge, Worktree Lanes, Verifier, Telemetry) is a typed Cordis plugin with reactive `ctx.inject()` activation and strict **LIFO async RAII teardown** — zero edits to the core loop as features grow.
3. **Model-Agnostic Single Source of Truth**: *"Model-Visible Means Logged."* Every turn commits to an immutable append-only `EventStore` (SQLite WAL + lossless JSONL mirror). Provider payloads (DeepSeek, Anthropic, OpenAI-compatible, local vLLM/Ollama) are computed via **pure deterministic projection functions** — never locked into Anthropic or OpenAI wire state.
4. **Defense-in-Depth 6-Step Security Pipeline (Claude SDK)**: Mandatory policies (`PreToolUse` hooks) execute *before* permission modes (`acceptEdits` / `dontAsk`), preventing the classic `acceptEdits` bypass footgun while supporting input rewriting (`updatedInput`) and host escalation (`permissionDecision: "ask"`).
5. **Prefix KV-Cache First**: Byte-frozen system prompts, **Deferred Tool Search** (`tool_search` returning inline `tool_reference` blocks; measured **90.6%** prefix savings in Lab 12), and provider-aware cache projections (DeepSeek `reasoning_content` preservation + Anthropic `cache_control: ephemeral` breakpoints).
6. **C++ / UE5 & Industrial Repo Ready**: Native git worktree isolation, non-blocking background build probes (UBT / CMake / Ninja / Vitest), bounded output truncation (shielding LLM context from 100 KB compiler logs), and Perforce/Git workspace safety.

### Explicit Non-Goals (Phase 3 v1)
- Building a monolithic web SaaS IDE or hosted cloud control plane (CLI + headless SDK + TUI + optional outer LangGraph adapter come first).
- Depending on native C++ node-gyp bindings (stick strictly to Node 22 built-in `node:sqlite`, pure TS, and clean `child_process` spawning so Windows/macOS/Linux installs are zero-friction).

---

## 2. Monorepo Package Architecture

Phase 3 will live in a dedicated pnpm/npm workspaces TypeScript repository structured with clean dependency DAG boundaries (no circular imports):

```text
forge-harness/
├── packages/
│   ├── core/          # @forge/core     — CordisContext DI/RAII, EventStore (SQLite+JSONL), Pure Projectors, runQuery()
│   ├── providers/     # @forge/providers — DeepSeek, Anthropic, OpenAI-compatible SSE streaming adapters + token/cache accounting
│   ├── security/      # @forge/security — 6-Step Permission Pipeline, Glob/Regex Rule Engine, Pre/PostToolUse Hooks, Sandbox Guards
│   ├── tools/         # @forge/tools    — DeferredToolSearchIndex, Poka-Yoke FS/Edit/Grep/Shell, Truncation Shield, Worktree Lanes
│   ├── mcp/           # @forge/mcp      — Native stdio & Streamable-HTTP MCP client plugin (reaping child procs via RAII)
│   ├── teams/         # @forge/teams    — DAG TaskGraphStore, JSONL Mailbox + Cursors, Subagent & Independent Verifier Gate
│   ├── config/        # @forge/config   — 4-Layer Patch Stack (Profile -> Locked Base -> Genome -> CLI) + CLAUDE.md/AGENTS.md loader
│   ├── eval/          # @forge/eval     — HarnessDev K=3 Denoised Regression Gate, Multi-Bucket Scoring, Lossless Trace Exporter
│   └── cli/           # @forge/cli      — Interactive Terminal UI, Slash Commands, HITL Approval Prompts, Headless JSON-Stream Mode
├── plugins/
│   └── ue5-studio/    # Optional domain pack: UBT/UHT runner, Clang-Tidy/IWYU wrapper, P4 read-only status, CrashLog slicer
└── benchmarks/        # Golden offline + live task suites for K=3 regression gating
```

### Dependency Direction (Strict Acyclic Graph)
```text
@forge/cli ──┬──> @forge/core <── @forge/providers
             ├──> @forge/security ──> @forge/core
             ├──> @forge/tools    ──> @forge/core, @forge/security
             ├──> @forge/mcp      ──> @forge/core, @forge/tools
             ├──> @forge/teams    ──> @forge/core, @forge/tools
             ├──> @forge/config   ──> @forge/core
             └──> @forge/eval     ──> @forge/core, @forge/providers
```

---

## 3. Frozen Core Runtime Contracts

Validated and runnable in [`labs/lab12_harness_dissection/phase3_contracts.ts`](./phase3_contracts.ts).

### 3.1 Host SDK Ergonomics (`AsyncGenerator` + `AbortSignal`)
Inspired by `@anthropic-ai/claude-agent-sdk`, callers consume typed events via native async iteration with end-to-end cancellation:

```ts
for await (const event of forge.query({
  sessionId: "sess_ue5_refactor_01",
  prompt: "Fix UCharacterMovementComponent tick stall and verify with UBT",
  signal: abortController.signal,
})) {
  // Typed discriminated union:
  // session:init | assistant:delta | reasoning:delta | permission:evaluated |
  // tool:started | tool:executed | compaction:applied | assistant:final | error
}
```

### 3.2 Spatial Cordis Service Registry & Lifecycle
- **Service Declaration**: Typed `ForgeServiceMap` (`eventStore`, `toolRegistry`, `permissionEngine`, `worktreeManager`, `taskBoard`, `mcpRegistry`, `telemetry`).
- **Reactive Activation**: `ctx.inject(["eventStore", "toolRegistry"], (scope) => { ... })` keeps plugins dormant until dependencies exist and **automatically runs LIFO async cleanup** if any upstream service unmounts or the root scope disposes.
- **Process Hygiene**: Every spawned MCP child process, background compiler task, and temporary git worktree registers a disposer inside its owning `CordisScope` — guaranteeing zero orphan processes on crash, Ctrl+C, or `AbortSignal`.

### 3.3 Dual-Layer EventStore (`node:sqlite` WAL + JSONL Mirror)
Every state transition writes an immutable, monotonically sequenced `SessionEvent` (`seq: number`):

```sql
CREATE TABLE IF NOT EXISTS sessions (
  session_id     TEXT PRIMARY KEY,
  parent_id      TEXT,           -- Supports Lab 10 Time-Travel Forking!
  fork_from_seq  INTEGER,
  created_at_ms  INTEGER NOT NULL,
  metadata_json  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS session_events (
  session_id     TEXT NOT NULL,
  seq            INTEGER NOT NULL,
  kind           TEXT NOT NULL,  -- session.init | user.message | assistant.turn | tool.result | compaction.summary | meta.audit
  payload_json   TEXT NOT NULL,
  created_at_ms  INTEGER NOT NULL,
  PRIMARY KEY (session_id, seq)
);
```

- **Time-Travel Forking**: Forking a session creates a new `session_id` referencing `(parent_id, fork_from_seq)` without ever mutating historical rows — giving deterministic replay and A/B branch evaluation for free.
- **Pure Projection Invariant**:
  - `projectForDeepSeek(events)` preserves `reasoning_content` across tool-calling turns within an active reasoning chain and keeps prefix tokens byte-stable.
  - `projectForAnthropic(events)` maps tool blocks into `tool_use` / `tool_result` and injects explicit `cache_control: { type: "ephemeral" }` breakpoints at the frozen system prompt + tool boundary + stable history watermark.
  - `projectForOpenAI(events)` emits standard Responses / Chat Completions wire payloads.

---

## 4. Security Architecture: Exact 6-Step Permission Pipeline

Every tool execution passes through a deterministic 6-step gate (proven in [`claude_sdk_patterns.ts`](./claude_sdk_patterns.ts)):

| Step | Stage | Semantics & Invariant |
| :--- | :--- | :--- |
| **1** | `PreToolUse` Hooks | **Always executes first** (cannot be bypassed by `acceptEdits` or `allowedTools`). May return `deny`, `allow`, `ask` (forces Step 6 host prompt), or `updatedInput` (transparently sanitizes/rewrites args before execution). |
| **2** | Static `deny` Rules | Glob/regex match against `toolName` or `toolName(argPattern)` (e.g., `Shell(rm -rf *)`, `WriteFile(.env*)`). Immediately denies. |
| **3** | Static `ask` Rules | Forces explicit host confirmation (`canUseTool`) even if `permissionMode === "acceptEdits"`. |
| **4** | `PermissionMode` | Evaluates active mode (`default`, `acceptEdits`, `plan`, `dontAsk`, `bypassPermissions`). Note: `plan` rejects all non-`read` tools; `acceptEdits` auto-approves `edit` tools *only after* Steps 1–3 passed. |
| **5** | Static `allow` Rules | Explicit allow-list (e.g., `ReadFile`, `Grep`, `Shell(git status)`). |
| **6** | `canUseTool` Host Callback | Interactive CLI approval prompt, IDE modal, or headless policy webhook (with `AbortSignal` timeout). |

> **Golden Rule**: Never enforce security invariants solely inside `canUseTool`. Mandatory security boundaries MUST be registered as Step-1 `PreToolUse` hooks or Step-2 `deny` rules.

---

## 5. Configuration & Self-Evolution Boundary (4-Layer Patch Stack)

Merging `dsh`'s RSI-safe configuration layers with Claude Code's developer-friendly workspace discovery:

1. **Layer 1 · Profile Defaults** (`interactive` / `headless-ci` / `eval-sandbox` / `ue5-studio`): Baseline toolsets, timeouts, output truncation thresholds.
2. **Layer 2 · Immutable Locked Base** (Enterprise / Harness Audit Lock): Non-overridable safety hooks, trace exporter requirements, max budget caps, forbidden shell patterns. **Cannot be tampered with by Layer 3 or workspace files.**
3. **Layer 3 · Mutable Genome & Workspace Discovery**: Auto-discovered `AGENTS.md` / `CLAUDE.md` instructions, `.forge/skills/*/SKILL.md` (on-demand progressive disclosure), `.forge/agents/*.md`, and tunable prompt/compaction parameters.
4. **Layer 4 · Runtime CLI / SDK Overrides**: `--model`, `--permission-mode`, `--max-turns`, `--worktree`, explicit per-session overrides (still bounded by Layer 2 invariants).

---

## 6. Context Engineering & Tool Scaling

1. **Deferred Tool Search (`@forge/tools`)**:
   - The wire `tools[]` array is **byte-frozen at session init** containing only Core Tools (`read_file`, `edit_file`, `grep`, `shell`, `todo_write`) + `tool_search`.
   - All extended domain tools and MCP server tools (whether 15 or 200+) are indexed offline and discovered on demand via `tool_search`, returning compact `tool_reference` blocks inside conversation messages — preserving prefix KV cache hits across turns.
2. **3-Stage Context Compaction (from Lab 03)**:
   - **Micro-Compaction**: Replace aged raw tool outputs (>N turns old) with compact file-path pointers while preserving recent turns verbatim.
   - **Structured Auto-Compaction**: When token usage crosses watermark (e.g. 75% of window), emit a `compaction.summary` event preserving architecture decisions, modified file paths, and failed attempts (without deleting historical events in SQLite!).
   - **Output Truncation Shield**: Cap inline tool output (e.g., 4–8 KB head+tail) and spill full compiler/test logs into `<sessionDir>/artifacts/<callId>.log` so the model can grep exact error lines instead of blowing out context.

---

## 7. Parallelism, Worktree Isolation & Verification Gate

- **Worktree Lanes (`@forge/tools`)**: Any risky refactor or parallel subagent runs inside an isolated `git worktree` lane (`isolation: "worktree"`), with `.git/info/exclude` protection and selective RAII cleanup (`active` lanes reaped on exit; `kept` lanes preserved for PR review).
- **Anti-Self-Grading Verifier (`@forge/teams`)**: A worker agent cannot unilaterally mark a milestone done. Completion routes through an independent `Verifier` check (running typecheck/tests/UBT or independent diff review) with bounded reject→fix loops.
- **HarnessDev `K=3` Statistical Eval Gate (`@forge/eval`)**: Before promoting any harness prompt/tool/compaction mutation (Layer 3 Genome edit), run `K=3` repeated trials across golden task buckets (e.g., *Coding/Refactor*, *Debugging*, *Tool Discipline*, *Security Refusal*) to filter LLM non-determinism and prevent silent regressions.

---

## 8. Phased Implementation Roadmap (Phase 3 Milestones)

| Milestone | Scope | Concrete Acceptance Criteria |
| :--- | :--- | :--- |
| **M0 · Kernel & Store** | Monorepo scaffold (`@forge/core`, `@forge/config`, `@forge/security`, `@forge/providers`) | Cordis DI + LIFO RAII, `node:sqlite` WAL + JSONL EventStore, DeepSeek + Anthropic real SSE streaming adapters, 6-step permission pipeline, 100% strict TS + offline unit tests |
| **M1 · Single-Agent Coding CLI** | `@forge/tools` + `@forge/cli` | Poka-Yoke FS/Edit/Grep/Shell tools, Deferred Tool Search, Truncation Shield, 3-stage Compaction, interactive streaming CLI with HITL prompts, `CLAUDE.md`/`AGENTS.md` discovery, real dogfooding on itself! |
| **M2 · MCP, Worktrees & Teams** | `@forge/mcp` + `@forge/teams` | Real stdio/HTTP MCP client bridge, `git worktree` isolation lanes, persistent DAG TaskBoard, async JSONL Mailbox + Independent Verifier |
| **M3 · K=3 Eval Gate & UE5 Pack** | `@forge/eval` + `plugins/ue5-studio` | `K=3` multi-bucket regression runner, lossless trace viewer, optional UE5 UBT/Clang-Tidy/P4 read-only studio plugin pack, npm publishable package build |

---

## 9. Open Decisions for User Sign-Off Before Bootstrapping Phase 3

1. **Repository Name & Directory**: Default proposal is `E:\Forge_Harness` (or e.g. `E:\My_Harness` / `E:\Aegis_Harness`) with package scope `@forge/*`.
2. **Primary Live Model Provider for M0/M1 Dogfooding**: Start with **DeepSeek** (`deepseek-chat` / `deepseek-reasoner`) + **Anthropic** (`claude-sonnet-*`) + generic OpenAI-compatible adapter simultaneously?
3. **Package Manager**: `npm workspaces` (zero extra install, works out-of-the-box with current Node 22) vs. `pnpm workspaces`.
4. **First Domain Plugin Target**: General TypeScript/C++ coding first (M0–M2), then add `plugins/ue5-studio` in M3 (or integrate UE5 UBT log slicer earlier in M1)?
