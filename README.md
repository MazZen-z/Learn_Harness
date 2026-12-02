<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./docs/assets/hero-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="./docs/assets/hero-light.svg" />
    <img alt="Learn Harness" src="./docs/assets/hero-light.svg" width="100%" />
  </picture>
</p>

<p align="center">
  <strong>English</strong> |
  <a href="./README.zh-CN.md">简体中文</a> |
  <a href="./README.ja.md">日本語</a>
</p>

<p align="center">
  <img alt="Python & TypeScript" src="https://img.shields.io/badge/Python%20%2B%20TypeScript-Node%2022%2B-1D4ED8?style=flat-square" />
  <img alt="Zero Agent Frameworks" src="https://img.shields.io/badge/Labs%2001--09-Zero%20Agent%20Frameworks-1F2937?style=flat-square" />
  <img alt="Offline Tests" src="https://img.shields.io/badge/Offline%20Tests-34%20Passing%20(24%20Py%20%2B%2010%20TS)-047857?style=flat-square" />
  <a href="https://mazzen-z.github.io/Learn_Harness/"><img alt="Visualizers" src="https://img.shields.io/badge/Live%20Visualizers-12%20Interactive%20(EN%2FZH)-374151?style=flat-square" /></a>
</p>

Most AI agent tutorials hide the runtime behind framework abstractions. When a production agent drops KV cache, corrupts a working tree, loops on the same compiler error, or leaves orphaned subprocesses behind, black-box wrappers give you nowhere to look.

**Learn Harness** builds a complete, pluggable coding agent harness from scratch — starting with raw HTTP requests and ending with async multi-agent teams operating in isolated `git worktree` sandboxes. Written for systems, backend, and engine developers who prefer deterministic invariants over prompt luck.

---

## What Makes This Repository Different

- **Zero edits to `kernel/loop.py` after Lab 05**: Native `stdio` MCP, read-only sub-agents, persistent DAG task graphs, non-blocking background workers, `git worktree` lanes, and async multi-agent teams all mount and tear down as reversible RAII plugins.
- **Run and verify everything at \$0 API cost**: All 34 offline tests (24 `pytest` + 10 `Vitest`) and every `--demo-offline` runner spawn real `stdio` MCP servers, real `git worktree` repositories, real SQLite checkpoints, and real multi-threaded agent teams locally with no API key.
- **Interactive walkthrough for every chapter**: Each completed lab ships with a self-contained, zero-CDN `visualizer.html` supporting Chinese and English, keyboard playback (`←` / `→` / `Space`), animated architecture diagrams, and source-line citations.
- **Grounded in systems engineering**: Every agent pattern maps directly to deterministic runtime primitives — append-only replay logs, C++ RAII scope guards, condition variables, and workspace isolation.

---

## Architecture at a Glance

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./docs/assets/architecture-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="./docs/assets/architecture-light.svg" />
    <img alt="Learn Harness 4-tier progressive architecture" src="./docs/assets/architecture-light.svg" width="100%" />
  </picture>
</p>

---

## Quick Start (60 Seconds, No API Key Required)

Install [`uv`](https://docs.astral.sh/uv/), sync the environment, and run the full offline test suite plus the multi-agent team demo:

```bash
git clone https://github.com/MazZen-z/Learn_Harness.git
cd Learn_Harness
uv sync

# Run all 24 Python offline tests (Labs 02-09) & Lab 09 multi-agent demo
uv run pytest -v
uv run python labs/lab09_agent_teams/demo_runner.py --demo-offline

# Run Stage 2B TypeScript checks, tests & offline demos (Labs 10-12, Node 22+)
npm install
npm run typecheck
npm run test:ts
npm run lab10:offline
npm run lab11:offline
npm run lab12:offline
```

<details>
<summary><strong>Optional: Run live labs with DeepSeek API or open 12 visualizers in browser</strong></summary>

1. **Configure DeepSeek API key** (`.env` is gitignored):

   ```bash
   cp .env.example .env
   # Add your DEEPSEEK_API_KEY in .env
   uv run python labs/lab01_raw_loop/main.py
   ```

2. **Explore all 12 interactive HTML visualizers**:

   Open any `labs/lab*/visualizer.html` directly in a browser (zero CDN, works offline), or serve the repo locally:

   ```bash
   uv run python -m http.server 8000
   # Open http://localhost:8000/labs/lab12_harness_dissection/visualizer.html
   ```

3. **Windows PowerShell `uv` install**:

   ```powershell
   powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
   ```

</details>

---

## Curriculum Roadmap

### Phase 1: Core Harness Microkernel (Labs 01–06)

Zero third-party agent frameworks. Build every core runtime layer from first principles.

| Lab | Module | What You Build & Prove | Visualizer | Status |
| :---: | :--- | :--- | :---: | :---: |
| **01** | [`lab01_raw_loop`](./labs/lab01_raw_loop/README.md) | Raw `httpx` loop, `ToolRegistry`, wire capture, DeepSeek Prefix KV Cache break test, and `reasoning_content` preservation | [Open](https://mazzen-z.github.io/Learn_Harness/labs/lab01_raw_loop/visualizer.html) | Done |
| **02** | [`lab02_event_eval`](./labs/lab02_event_eval/README.md) | Append-only `EventStore`, triple deterministic projections, crash-consistent `--resume`, time-travel replay, and anti-cheat evaluator | [Open](https://mazzen-z.github.io/Learn_Harness/labs/lab02_event_eval/visualizer.html) | Done |
| **03** | [`lab03_aci_recovery`](./labs/lab03_aci_recovery/README.md) | Poka-Yoke ACI tools (`ast.parse` rollback + 94% pytest noise distillation), 3-tier `ErrorRecoveryGuard`, and controlled A/B benchmark | [Open](https://mazzen-z.github.io/Learn_Harness/labs/lab03_aci_recovery/visualizer.html) | Done |
| **04** | [`lab04_context_skills`](./labs/lab04_context_skills/README.md) | Non-destructive turn-boundary compaction, 3-tier progressive Skills (82.9% prefix token savings), and external `PLAN.md` persistence | [Open](https://mazzen-z.github.io/Learn_Harness/labs/lab04_context_skills/visualizer.html) | Done |
| **05** | [`lab05_cordis_plugins`](./labs/lab05_cordis_plugins/README.md) | 150-line Cordis-inspired RAII microkernel, LIFO disposers, spatial service cascade, 5 standard seams, and 20x hot-swap zero-leak proof | [Open](https://mazzen-z.github.io/Learn_Harness/labs/lab05_cordis_plugins/visualizer.html) | Done |
| **06** | [`lab06_mcp_subagent`](./labs/lab06_mcp_subagent/README.md) | Zero-dependency JSON-RPC 2.0 `stdio` MCP (Tools / Resources / Prompts), read-only sub-agent isolation (>90% noise shielded), and K=3 denoised gate | [Open](https://mazzen-z.github.io/Learn_Harness/labs/lab06_mcp_subagent/visualizer.html) | Done |

### Phase 2A: Frontier Coding Harness Plugins (Labs 07–09)

Mounted directly onto Lab 05's `AgentKernel` with **zero changes to `kernel/loop.py`**.

| Lab | Module | What You Build & Prove | Visualizer | Status |
| :---: | :--- | :--- | :---: | :---: |
| **07** | [`lab07_taskgraph_bg`](./labs/lab07_taskgraph_bg/README.md) | Persistent DAG `TaskGraphStore` (DFS cycle detection + auto-unlock), 3.5ms non-blocking background workers, KV-safe dual-seam notification drain, and RAII orphan kill | [Open](https://mazzen-z.github.io/Learn_Harness/labs/lab07_taskgraph_bg/visualizer.html) | Done |
| **08** | [`lab08_worktree_lanes`](./labs/lab08_worktree_lanes/README.md) | Real `git worktree` execution lanes editing the same file concurrently with a 100% clean main tree, `.pyc`-free diff extraction, DAG guard synergy, and selective RAII cleanup | [Open](https://mazzen-z.github.io/Learn_Harness/labs/lab08_worktree_lanes/visualizer.html) | Done |
| **09** | [`lab09_agent_teams`](./labs/lab09_agent_teams/README.md) | Async multi-agent team: CAS atomic task claiming, cursor-tracked JSONL mailbox, `Condition` Idle/Wake bus, independent Verifier reject/retry loop, and graceful shutdown handshake | [Open](https://mazzen-z.github.io/Learn_Harness/labs/lab09_agent_teams/visualizer.html) | Done |

### Phase 2B: Commercial TypeScript Runtime & Frontier Harness Dissection (Labs 10–12 · TypeScript)

Commercial coding harnesses converge on **TypeScript** (event loop without GIL, strict discriminated unions + Zod, `AbortSignal`, single-CLI distribution). Stage 2B transitions to TypeScript and prepares the RFC for a standalone **Phase 3 Production TypeScript Harness**.

| Lab | Module | What You Build & Prove | Visualizer | Status |
| :---: | :--- | :--- | :---: | :---: |
| **10** | [`lab10_ts_langgraph`](./labs/lab10_ts_langgraph/README.md) | Commercial `@langchain/langgraph` (TS): zero-addon `NodeSqliteSaver` (`node:sqlite` WAL + `WRITES_IDX_MAP`), cross-process HITL `interrupt()` / `Command({ resume })` with 0 recompute, Zod validation, and SQLite Time-Travel forking | [Open](https://mazzen-z.github.io/Learn_Harness/labs/lab10_ts_langgraph/visualizer.html) | Done |
| **11** | [`lab11_ts_hybrid_arch`](./labs/lab11_ts_hybrid_arch/README.md) | TypeScript hybrid production architecture: outer LangGraph.js + inner white-box TS RAII kernel & real `stdio` MCP (96.5% log shielding, 84ms `AbortSignal` cancel) + 2026 framework matrix | [Open](https://mazzen-z.github.io/Learn_Harness/labs/lab11_ts_hybrid_arch/visualizer.html) | Done |
| **12** | [`lab12_harness_dissection`](./labs/lab12_harness_dissection/README.md) | Side-by-side white-box dissection: **Claude Agent SDK** (6-step permission footgun + Deferred Tool Search -90.6% prefix) vs **DeepSeek `dsh` / Cordis** (reactive `inject()` LIFO cascade + 4-layer config lock + dual-provider pure projection), fused prototype & formal **[`PHASE3_RFC.md`](./labs/lab12_harness_dissection/PHASE3_RFC.md)** | [Open](https://mazzen-z.github.io/Learn_Harness/labs/lab12_harness_dissection/visualizer.html) | Done |

---

## Systems Mental Model

If you come from C++, game engines, or distributed systems, every concept in this repository maps cleanly to familiar engineering primitives:

| Agent / Harness Concept | Systems / C++ Engineering Equivalent |
| :--- | :--- |
| **LLM inference** | Stateless probabilistic function `NextTokens = f(Context)` |
| **Agent Loop (Harness)** | Engine `Tick()` loop (sample state, infer, execute tool, observe feedback) |
| **Context Window** | Small, degrading L1 cache (context rot behaves like cache thrashing) |
| **EventStore + Projections** | Append-only command / replay log with deterministic derived views |
| **Cordis Revertible Effects** | C++ RAII scope guard (register pushes onto stack; unload unwinds in LIFO order) |
| **3-Tier Skills** | Soft-reference metadata registry with on-demand lazy loading and script offloading |
| **TaskGraph + Worktree Lanes** | Persistent `FGraphEventRef` dependency graph paired with Perforce-style isolated workspaces |
| **JSONL Mailbox + Idle/Wake** | Durable append-only inbox with cursor tracking and `std::condition_variable` wakeup |
| **Independent Verifier + K=3 Gate** | Uncheatable CI test harness with statistical regression gating |

---

<details>
<summary><strong>Repository Structure</strong></summary>

```text
Learn_Harness/
├── README.md                     # English homepage (default)
├── README.zh-CN.md               # Simplified Chinese homepage
├── README.ja.md                  # Japanese homepage
├── docs/assets/                  # Adaptive dark/light Hero & Architecture SVGs
├── pyproject.toml                # Minimal Python dependencies (httpx, pydantic, pytest)
├── package.json                  # Stage 2B TypeScript toolchain (LangGraph.js, Zod, Vitest)
├── tsconfig.json                 # Strict ESM TypeScript configuration
└── labs/
    ├── lab01_raw_loop/           # Raw HTTP loop + visualizer.html
    ├── lab02_event_eval/         # EventStore + crash resume + verifier + tests
    ├── lab03_aci_recovery/       # Poka-Yoke ACI + recovery guard + A/B eval
    ├── lab04_context_skills/     # Safe compaction + 3-tier Skills + PLAN.md
    ├── lab05_cordis_plugins/     # 150-line RAII AgentKernel + 6 plugins
    ├── lab06_mcp_subagent/       # Native stdio MCP + sub-agent + K=3 gate
    ├── lab07_taskgraph_bg/       # Persistent DAG + async background workers
    ├── lab08_worktree_lanes/     # Production git worktree execution lanes
    ├── lab09_agent_teams/        # Async multi-agent teams + JSONL mailbox + verifier
    ├── lab10_ts_langgraph/       # TS LangGraph.js + node:sqlite WAL + cross-process HITL
    ├── lab11_ts_hybrid_arch/     # Hybrid outer graph + inner TS RAII kernel + stdio MCP
    └── lab12_harness_dissection/ # Claude SDK vs dsh/Cordis dissection + PHASE3_RFC.md
```

</details>

---

All 12 labs (Phases 1, 2A & 2B) are complete and verified offline. If this white-box approach helps you reason about agent runtimes with clarity, consider starring the repository — next up is **Phase 3**, building a standalone commercial TypeScript Harness from [`PHASE3_RFC.md`](./labs/lab12_harness_dissection/PHASE3_RFC.md).
