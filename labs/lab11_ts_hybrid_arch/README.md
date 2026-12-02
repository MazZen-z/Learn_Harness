# Lab 11：TypeScript 混合商业架构与 2026 商业框架选型矩阵

**Stage 2B 第二章（TypeScript）**。

在真实商业生产中，成熟团队极少“一刀切”地只用纯图编排框架或只手写所有业务状态机——最稳健的架构往往是 **外层确定性状态机 × 内层白盒 Coding Harness** 的双层混合分工：

1. **外层（LangGraph.js + Lab 10 `NodeSqliteSaver`）**：
   * 托管跨进程持久化的业务状态流转、风险路由与可能持续数小时/数天的人机审批（`interrupt()` / `Command({ resume })`）。
2. **内层（白盒 TypeScript `TsMiniKernel` + 原生 `stdio` MCP + `AbortSignal`）**：
   * 仅在开放式排障节点（`investigate_with_harness`）内**按需瞬时创建**，挂载真实独立子进程 `mcp_server.mjs`，执行多轮自由工具推理；
   * 在 `try { ... } finally { await innerKernel.disposeAll(); }` 边界内强制做到两件事：
     * **96.5% 噪声屏蔽（实测 `4,329 -> 152` 字符）**：60 行 `[HEARTBEAT]` 原始日志全部被内层消化，外层 SQLite 检查点只写入经 **Zod** 校验的极简结构化 `DistilledFinding`；
     * **HITL 挂起前零孤儿进程**：在状态机进入跨进程人工审批休眠之前，异步 LIFO 析构已 100% 终止 MCP 子进程（`alive === false`）！
3. **全链路 `AbortSignal` 毫秒级取消**：
   * 单个 `AbortController.abort()` 同时穿透外层超时、内层 LLM `fetch`、工具派发与挂起中的 `StdioMcpClient` JSON-RPC 请求——实测 5,000ms 阻塞探针在 **~84ms** 内立即抛出 `AbortError` 并干净回收子进程，展示 TypeScript 原生异步取消相对 Python 线程模型的显著商业优势。

> **交互式动态演示网页（中/英双语，纯本地零依赖）**：  
> 用浏览器打开 [`visualizer.html`](./visualizer.html)，可逐帧演练双层混合接缝、96.5% 日志屏蔽与子进程预回收、`AbortSignal` 84ms 取消实测以及 2026 商业框架决策矩阵。

---

## 一、2026 商业化 Agent 框架全景选型矩阵

代码级决策器见 [`framework_matrix.ts`](./framework_matrix.ts)：

| 方案 / 框架 | 主力语言 | 最佳适用场景 | 跨进程 HITL | 插件与 RAII 可控性 | 核心权衡 |
| :--- | :---: | :--- | :---: | :---: | :--- |
| **Hybrid: LangGraph.js + 自研 TS Harness（本章）** | TypeScript | 企业审批流中嵌套开放式编码 / 排障节点 | 原生支持 | 100% 白盒 | 需理解双层边界，但业务持久化与工具自由度兼得 |
| **自研 TS Cordis Harness（Phase 3 目标）** | TypeScript | 专用 Coding Agent、UE5/C++ 工作室管线、强 KV-Cache/Worktree 控制 | 按需外接 | 100% 白盒 | 需自建核心与评测体系（正是本仓库前 12 章打下的底子） |
| **Claude Agent SDK** | TypeScript | 追求最快上线 Anthropic 原生编码自动化（Hooks/Permissions/Subagents） | 外接 | Hook 级扩展 | 深度绑定 Anthropic 模型栈与托管循环内部实现 |
| **LangGraph.js / LangGraph** | TS / Python | 确定性业务审批流、多日持久化 Checkpoint、Time-Travel 合规审计 | 原生支持 | 框架受限 | 用固定图边建模自由多轮 Coding 循环较为冗长 |
| **Vercel AI SDK / Mastra** | TypeScript | Next.js / Web SaaS 流式 UI 组件与类型安全工具调用 | 外接 | Hook 级扩展 | 偏向 Web 交互体验，非重度 OS 子进程 / Worktree 运行时 |
| **Microsoft Agent Framework (MAF) / CrewAI Flows** | .NET / Python | Azure/.NET 企业生态（MAF 取代 AutoGen+SK）或快速 Python 原型 | 外接 | 框架受限 | 抽象层较厚，难以精细管控 Prefix KV Cache 与 RAII 子进程回收 |

---

## 二、模块地图

| 文件 | 核心职责 |
| :--- | :--- |
| [`ts_mini_kernel.ts`](./ts_mini_kernel.ts) | 内层白盒 TypeScript Cordis RAII 微内核（异步 LIFO `disposeAll()`、Zod 参数校验、全链路 `AbortSignal`、原生 `fetch` DeepSeek 适配器） |
| [`mcp_server.mjs`](./mcp_server.mjs) | 零依赖独立子进程 JSON-RPC 2.0 `stdio` MCP Server（高噪音日志、爆炸半径评分、可中断 `slow_probe`） |
| [`ts_mcp_bridge.ts`](./ts_mcp_bridge.ts) | 强类型 `StdioMcpClient`（支持按次 RPC 绑定 `AbortSignal`）+ 可逆 `mountMcpBridgePlugin()` |
| [`hybrid_workflow.ts`](./hybrid_workflow.ts) | 外层 LangGraph.js `StateGraph` × 内层瞬态 `TsMiniKernel` 混合工作流与跨进程 HITL 审批 |
| [`framework_matrix.ts`](./framework_matrix.ts) | 2026 商业框架画像与确定性架构推荐器 `recommendArchitecture()` |
| [`demo_runner.ts`](./demo_runner.ts) | 统一演示 CLI（`--demo-offline` 零成本实跑 + `--live` DeepSeek 模式） |
| [`tests/lab11_core.test.ts`](./tests/lab11_core.test.ts) | 3 条零 API Key Vitest 测试（混合双层跨进程恢复 + 96.5% 屏蔽、84ms `AbortSignal` 取消、选型矩阵校验） |

---

## 三、运行方式

```bash
# 1. 严格 TypeScript 编译期检查
npm run typecheck

# 2. 运行全部 TypeScript Vitest 测试（Labs 10-11 共 6 条，~430ms，零 API 消耗）
npm run test:ts

# 3. 运行 Lab 11 混合商业架构 + AbortSignal 取消演示
npm run lab11:offline

# 4.（可选）结合 .env 中的 DeepSeek API 驱动内层 MCP 排障循环
npx tsx labs/lab11_ts_hybrid_arch/demo_runner.ts --live
```

---

## 四、下一站：Stage 2B 压轴重头戏 · Lab 12

下一章 **Lab 12（前沿 Harness 源码级双强拆解）** 将横向白盒剖析 **Claude Code / Agent SDK** 与 **DeepSeek Harness（`dsh` / Cordis）** 的每一处核心机制，并正式产出 **Phase 3 自研商业级 TypeScript Harness** 的完整架构 RFC 与核心接口契约！
