# Lab 10：商业级 TypeScript `LangGraph.js`（持久化 `StateGraph` + `node:sqlite` Checkpointer + 跨进程 HITL）

进入 **Stage 2B（TypeScript 商业级运行时与前沿 Harness 拆解）** 的第一章！

从本章起，仓库正式切换为 **TypeScript（Node 22 + strict `tsc` + `Zod` + `Vitest`）**——与 Claude Code / Agent SDK、DeepSeek Harness（`dsh` / Cordis）、LangGraph.js 等真实商业 Coding Harness 保持完全一致的工程技术栈。

本章将前 9 章的 Event-Sourced 重放与确定性护栏功底，直接映射到商业级状态机引擎 **`@langchain/langgraph` v1**：

1. **零原生 C++ 编译依赖的白盒 `NodeSqliteSaver`（[`sqlite_checkpointer.ts`](./sqlite_checkpointer.ts)）**：
   * 直接基于 Node 22 内置 **`node:sqlite` (`DatabaseSync`)** 实现完整 `BaseCheckpointSaver` 契约，彻底避开 Windows 上 `better-sqlite3` 的 `node-gyp` 编译坑；
   * 开启 SQLite **WAL 模式**（`PRAGMA journal_mode = WAL`），维护 `checkpoints`（快照与父指针链）和 `checkpoint_writes`（超步挂起写入）两张表；
   * 吃透 LangGraph 官方底层不变量：
     * 使用 **`WRITES_IDX_MAP[channel] ?? idx`** 区分控制通道（负索引 `INSERT OR REPLACE`，如 `__interrupt__` / `__resume__` / `__error__`）与普通数据通道（非负索引 `INSERT OR IGNORE`）；
     * 按 **`compareWritesSortKeys(writesSortKey(task_path, task_id, idx))`** 排序恢复 `pendingWrites`，保证顺序敏感 Reducer 跨进程重放 100% 确定性一致。
2. **强类型 HITL 发布审批状态机（[`release_graph.ts`](./release_graph.ts)）**：
   * 使用 `Annotation.Root` 定义编译期强类型状态通道（含 Append-Only `auditTrail` 与 `nodeExecutions` 执行计数器）；
   * **确定性风险分流**：低风险补丁（`riskScore < 50`）自动 Fast-Track 直通发布；高风险补丁（触及 `auth` / `billing` / `DELETE FROM` / `production`）强制进入 `human_approval_gate`；
   * **真正的跨进程挂起与零重算续跑**：`interrupt(payload)` 冻结状态机并将全量快照落盘 SQLite，进程可彻底退出；新进程重新打开同一 SQLite 文件并提交 `new Command({ resume: decision })`，经 **Zod 判别联合类型 `ApprovalDecisionSchema.parse()`** 严格校验后精准从门禁节点继续执行——实测前置节点 `analyze_patch` 与 `run_static_checks` 执行次数严格为 **1**（零重复计算！）；
   * **不可变历史 Time-Travel 分叉**：通过 `getStateHistory()` 定位驳回前的历史 Checkpoint，再调用 `updateState(pastConfig, ...)` 派生新分叉点（类比 Git 从历史 Commit 拉新分支），在不破坏审计历史的前提下重新走通审批发布！

> **交互式动态演示网页（中/英双语，纯本地零依赖）**：  
> 用浏览器打开 [`visualizer.html`](./visualizer.html)，可逐帧演练跨进程 SQLite HITL 挂起与零重算续跑、低风险 Fast-Track、Zod 契约拦截、以及 Time-Travel 分叉与 `WRITES_IDX_MAP` 底层机理。

---

## 一、模块地图

| 文件 | 核心职责 |
| :--- | :--- |
| [`sqlite_checkpointer.ts`](./sqlite_checkpointer.ts) | 基于 Node 22 `node:sqlite` 的完整 `BaseCheckpointSaver` 实现（WAL 模式、`WRITES_IDX_MAP` 负索引覆写语义、`writesSortKey` 确定性排序） |
| [`release_graph.ts`](./release_graph.ts) | 5 节点持久化 `StateGraph`、风险评分规则、Zod 判别联合审批契约、`interrupt()` / `Command({ resume, goto })` 与节点执行次数审计 |
| [`demo_runner.ts`](./demo_runner.ts) | 统一 TypeScript 演示 CLI（支持 `--demo-offline` 零成本跨进程/分叉演练与 `--live` 真实 DeepSeek API 分析） |
| [`tests/lab10_core.test.ts`](./tests/lab10_core.test.ts) | 零 API Key 离线 Vitest 测试套件（跨进程零重算续跑、低风险直通 + Zod 脏载荷拦截 + 驳回回滚、SQLite Time-Travel 分叉） |

---

## 二、运行方式（零 API Key 即可跑全套测试与演练）

```bash
# 1. 安装 TypeScript & LangGraph.js 依赖（仓库根目录执行一次）
npm install

# 2. 严格 TypeScript 编译期类型检查
npm run typecheck

# 3. 运行 Lab 10 Vitest 离线单元测试（3 条用例 ~160ms）
npm run test:ts

# 4. 运行 Lab 10 零成本跨进程 SQLite HITL + Time-Travel 分叉演示
npm run lab10:offline

# 5.（可选）结合 .env 中的 DeepSeek API 实跑分析节点 + HITL 挂起续跑
npx tsx labs/lab10_ts_langgraph/demo_runner.ts --live
```

---

## 三、下一步演进（Stage 2B → Phase 3）

* **Lab 11（TypeScript 混合商业架构）**：把外层 LangGraph.js 确定性状态机与内层白盒 TS Harness（原生 MCP + `AbortSignal` 全链路取消）融合，并输出 2026 主流商业框架全景选型矩阵；
* **Lab 12（前沿 Harness 源码级双强拆解）**：横向深度拆解 **Claude Code / Claude Agent SDK** 与 **DeepSeek Harness（`dsh` / Cordis）**，产出 **Phase 3 自研商业级 TypeScript Harness** 的正式架构 RFC 与接口契约！
