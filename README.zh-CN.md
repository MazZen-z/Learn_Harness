<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./docs/assets/hero-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="./docs/assets/hero-light.svg" />
    <img alt="Learn Harness" src="./docs/assets/hero-light.svg" width="100%" />
  </picture>
</p>

<p align="center">
  <a href="./README.md">English</a> |
  <strong>简体中文</strong> |
  <a href="./README.ja.md">日本語</a>
</p>

<p align="center">
  <img alt="Python & TypeScript" src="https://img.shields.io/badge/Python%20%2B%20TypeScript-Node%2022%2B-1D4ED8?style=flat-square" />
  <img alt="零第三方 Agent 框架" src="https://img.shields.io/badge/Labs%2001--09-零第三方%20Agent%20框架-1F2937?style=flat-square" />
  <img alt="离线测试" src="https://img.shields.io/badge/离线测试-34%20项通过%20(24%20Py%20%2B%2010%20TS)-047857?style=flat-square" />
  <a href="https://mazzen-z.github.io/Learn_Harness/"><img alt="交互可视化" src="https://img.shields.io/badge/在线交互演示-12%20个双语网页-374151?style=flat-square" /></a>
</p>

绝大多数 Agent 教程把运行时藏在厚重的框架封装之后。一旦生产环境出现 Prefix KV Cache 击穿、多任务写坏工作目录、模型陷入重复报错死循环，或会话异常退出留下孤儿进程，黑盒封装让你无从下手。

**Learn Harness** 从第一性原理出发，手写一套完整、可插拔的现代 Coding Agent Harness——从最底层的裸 HTTP 协议循环一路演进到基于 `git worktree` 物理隔离的异步多 Agent 团队。专为习惯确定性系统思维的后端、C++ 与游戏引擎工程师打造。

---

## 本仓库的核心差异化

- **Lab 05 之后 `kernel/loop.py` 保持 0 行改动**：原生 `stdio` MCP、只读 Sub-agent、持久化 DAG 任务图、非阻塞后台任务、`git worktree` 隔离通道与异步多 Agent 团队，全部作为可逆 RAII 插件动态挂载与无泄漏卸载。
- **零 API 成本即可完整运行与验收**：全部 34 条离线测试（24 条 `pytest` + 10 条 `Vitest`）和各章 `--demo-offline` 脚本都在本地真实拉起 `stdio` MCP 子进程、真实 `git worktree` 沙盒、真实 SQLite 检查点与真实多线程团队，无需任何 API Key。
- **每章自带零 CDN 双语交互演示页**：已完成的所有章节均提供纯本地 `visualizer.html`，支持中/英一键切换、键盘逐帧控制（`←` / `→` / `Space`）、零交叉架构动画与精确源码行号对照。
- **系统工程视角直觉映射**：把 Agent 概念彻底翻译成你已经烂熟的确定性原语——Append-Only 重放日志、C++ RAII 析构守卫、条件变量唤醒与 Perforce 风格隔离工作区。

---

## 全景架构

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./docs/assets/architecture-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="./docs/assets/architecture-light.svg" />
    <img alt="Learn Harness 四层渐进架构" src="./docs/assets/architecture-light.svg" width="100%" />
  </picture>
</p>

---

## 60 秒快速上手（无需 API Key）

安装 [`uv`](https://docs.astral.sh/uv/)，同步环境后直接运行全套离线回归测试与 Lab 09 多 Agent 团队实跑演练：

```bash
git clone https://github.com/MazZen-z/Learn_Harness.git
cd Learn_Harness
uv sync

# 运行 Python 全量 24 条离线测试（Labs 02-09）与 Lab 09 多 Agent 团队演示
uv run pytest -v
uv run python labs/lab09_agent_teams/demo_runner.py --demo-offline

# 运行 Stage 2B TypeScript 类型检查、测试与离线演示（Labs 10-12，Node 22+）
npm install
npm run typecheck
npm run test:ts
npm run lab10:offline
npm run lab11:offline
npm run lab12:offline
```

<details>
<summary><strong>可选：配置 DeepSeek API 实跑 / 浏览器预览全部 12 个交互可视化页面</strong></summary>

1. **配置 DeepSeek API Key**（`.env` 已在 `.gitignore` 中忽略）：

   ```bash
   cp .env.example .env
   # 在 .env 中填入你的 DEEPSEEK_API_KEY
   uv run python labs/lab01_raw_loop/main.py
   ```

2. **打开交互式可视化演示网页**：

   直接用浏览器双击打开任意 `labs/lab*/visualizer.html`（纯本地零 CDN），或在仓库根目录启动静态服务：

   ```bash
   uv run python -m http.server 8000
   # 浏览器访问 http://localhost:8000/labs/lab12_harness_dissection/visualizer.html
   ```

3. **Windows PowerShell 安装 `uv` 与 PyCharm 调试**：

   ```powershell
   powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
   ```

   在 PyCharm 中直接打开仓库目录，将 Python Interpreter 指向 `.venv\Scripts\python.exe` 即可断点调试。

</details>

---

## 渐进式章节路线

### Phase 1：基础 Harness 微内核（Labs 01–06）

零第三方 Agent 框架，从裸协议逐层搭起确定性底座。

| 章节 | 目录 | 核心实现与验证 | 交互演示 | 状态 |
| :---: | :--- | :--- | :---: | :---: |
| **01** | [`lab01_raw_loop`](./labs/lab01_raw_loop/README.md) | 裸 `httpx` 循环、`ToolRegistry`、Wire 抓包、DeepSeek Prefix KV Cache 击穿对照与 `reasoning_content` 保活 | [打开](https://mazzen-z.github.io/Learn_Harness/labs/lab01_raw_loop/visualizer.html) | 已完成 |
| **02** | [`lab02_event_eval`](./labs/lab02_event_eval/README.md) | Append-Only `EventStore`、三路确定性投影、崩溃一致续跑 `--resume`、离线时间旅行与防作弊评测器 | [打开](https://mazzen-z.github.io/Learn_Harness/labs/lab02_event_eval/visualizer.html) | 已完成 |
| **03** | [`lab03_aci_recovery`](./labs/lab03_aci_recovery/README.md) | 防呆 ACI 工具（`ast.parse` 事务回滚 + 94% 测试日志蒸馏）、三阶错误恢复熔断与受控 A/B 评测 | [打开](https://mazzen-z.github.io/Learn_Harness/labs/lab03_aci_recovery/visualizer.html) | 已完成 |
| **04** | [`lab04_context_skills`](./labs/lab04_context_skills/README.md) | 非破坏性安全 Turn 边界压缩、三层渐进 Skills（实测省 82.9% 前缀 Token）与外部笔记 `PLAN.md` 持久化 | [打开](https://mazzen-z.github.io/Learn_Harness/labs/lab04_context_skills/visualizer.html) | 已完成 |
| **05** | [`lab05_cordis_plugins`](./labs/lab05_cordis_plugins/README.md) | 150 行 Cordis 风格 RAII 微内核、LIFO 析构栈、服务级联清理、5 大接缝与 20 次热插拔零泄漏验证 | [打开](https://mazzen-z.github.io/Learn_Harness/labs/lab05_cordis_plugins/visualizer.html) | 已完成 |
| **06** | [`lab06_mcp_subagent`](./labs/lab06_mcp_subagent/README.md) | 零依赖原生 JSON-RPC 2.0 `stdio` MCP（三原语 + RAII 回收）、只读 Sub-agent 噪声隔离（>90%）与 K=3 去噪门禁 | [打开](https://mazzen-z.github.io/Learn_Harness/labs/lab06_mcp_subagent/visualizer.html) | 已完成 |

### Phase 2A：前沿 Coding Harness 插件化进阶（Labs 07–09）

全部直接挂载到 Lab 05 `AgentKernel`，**`kernel/loop.py` 始终保持 0 行改动**。

| 章节 | 目录 | 核心实现与验证 | 交互演示 | 状态 |
| :---: | :--- | :--- | :---: | :---: |
| **07** | [`lab07_taskgraph_bg`](./labs/lab07_taskgraph_bg/README.md) | 持久化 DAG `TaskGraphStore`（DFS 防环 + 自动解锁）、3.5ms 非阻塞后台任务、保 KV Cache 双接缝通知回流与 RAII 秒杀孤儿进程 | [打开](https://mazzen-z.github.io/Learn_Harness/labs/lab07_taskgraph_bg/visualizer.html) | 已完成 |
| **08** | [`lab08_worktree_lanes`](./labs/lab08_worktree_lanes/README.md) | 真实 `git worktree` 隔离通道（双通道并发改同一文件零冲突、主工作区 100% 干净）、零 `.pyc` 污染 Diff 提炼、DAG 守卫联动与 RAII 选择性回收 | [打开](https://mazzen-z.github.io/Learn_Harness/labs/lab08_worktree_lanes/visualizer.html) | 已完成 |
| **09** | [`lab09_agent_teams`](./labs/lab09_agent_teams/README.md) | 异步多 Agent 团队：CAS 原子抢单、游标持久化 JSONL 邮箱、`Condition` 零空转 Idle/Wake、独立 Verifier 打回重修与优雅停机握手 | [打开](https://mazzen-z.github.io/Learn_Harness/labs/lab09_agent_teams/visualizer.html) | 已完成 |

### Phase 2B：商业级 TypeScript 运行时与前沿 Harness 拆解（Labs 10–12 · TypeScript）

商业级 Coding Harness 全面收敛至 **TypeScript**（无 GIL 异步事件循环、编译期判别联合 + Zod、`AbortSignal` 全链路取消、单 CLI 分发）。Stage 2B 正式切换至 TypeScript，并为独立商业化仓库 **Phase 3 自研生产级 TS Harness** 输出正式架构 RFC。

| 章节 | 目录 | 核心实现与验证 | 交互演示 | 状态 |
| :---: | :--- | :--- | :---: | :---: |
| **10** | [`lab10_ts_langgraph`](./labs/lab10_ts_langgraph/README.md) | 商业级 `@langchain/langgraph`（TS）：零原生编译坑的 `NodeSqliteSaver`（`node:sqlite` WAL + `WRITES_IDX_MAP`）、跨进程 HITL `interrupt()` / `Command({ resume })` 零重算续跑、Zod 契约与 SQLite Time-Travel 分叉 | [打开](https://mazzen-z.github.io/Learn_Harness/labs/lab10_ts_langgraph/visualizer.html) | 已完成 |
| **11** | [`lab11_ts_hybrid_arch`](./labs/lab11_ts_hybrid_arch/README.md) | TypeScript 混合生产架构：外层 LangGraph.js × 内层白盒 TS RAII 微内核与真实 `stdio` MCP（96.5% 噪声屏蔽、84ms `AbortSignal` 取消）+ 2026 商业框架选型矩阵 | [打开](https://mazzen-z.github.io/Learn_Harness/labs/lab11_ts_hybrid_arch/visualizer.html) | 已完成 |
| **12** | [`lab12_harness_dissection`](./labs/lab12_harness_dissection/README.md) | 源码级双强横向拆解：**Claude Agent SDK**（6 步权限管道陷阱 + Deferred Tool Search 省 90.6% 前缀）vs **DeepSeek `dsh` / Cordis**（响应式 `inject()` LIFO 级联 + 4 层配置锁 + 多模型纯投影）、融合原型与正式 **[`PHASE3_RFC.md`](./labs/lab12_harness_dissection/PHASE3_RFC.md)** | [打开](https://mazzen-z.github.io/Learn_Harness/labs/lab12_harness_dissection/visualizer.html) | 已完成 |

---

## 系统 / C++ 架构心智映射

| Agent / Harness 概念 | 系统 / C++ / 引擎工程本质映射 |
| :--- | :--- |
| **LLM 推理本身** | 无状态的概率纯函数 `NextTokens = f(Context)` |
| **Agent Loop (Harness)** | 引擎主循环 `Tick()`（状态采样、推理、工具执行、环境反馈） |
| **Context Window** | 容量极小且会退化的 L1 Cache（Context Rot 本质即 Cache Thrashing） |
| **EventStore + 确定性投影** | Append-Only Command / Replay Log + 无副作用派生视图 |
| **Cordis 可逆副作用** | C++ RAII Scope Guard（注册压栈，卸载严格按 LIFO 逆序撤销） |
| **Skills 三层渐进加载** | Soft Reference 元数据常驻 + 按需 Lazy Load 与脚本卸载 |
| **TaskGraph + Worktree 通道** | 持久化 `FGraphEventRef` 依赖图 + Perforce 风格多工作区物理隔离 |
| **JSONL 邮箱 + Idle/Wake** | 持久化只追加队列 + 游标精确消费 + `std::condition_variable` 唤醒 |
| **独立 Verifier + K=3 门禁** | 不可作弊的自动化 CI 测试框架 + 统计去噪回归门禁 |

---

<details>
<summary><strong>仓库目录结构</strong></summary>

```text
Learn_Harness/
├── README.md                     # 英文首页（默认）
├── README.zh-CN.md               # 简体中文首页
├── README.ja.md                  # 日文首页
├── docs/assets/                  # 深/浅色自适应 Hero 与架构图 SVG
├── pyproject.toml                # 极简 Python 依赖（httpx、pydantic、pytest）
├── package.json                  # Stage 2B TypeScript 工具链（LangGraph.js、Zod、Vitest）
├── tsconfig.json                 # 严格 ESM TypeScript 配置
└── labs/
    ├── lab01_raw_loop/           # 裸 HTTP 循环 + visualizer.html
    ├── lab02_event_eval/         # EventStore + 崩溃续跑 + 评测器 + 测试
    ├── lab03_aci_recovery/       # ACI 防呆工具 + 熔断恢复 + A/B 评测
    ├── lab04_context_skills/     # 安全压缩 + 三层 Skills + PLAN.md
    ├── lab05_cordis_plugins/     # 150 行 RAII 微内核 + 6 个可逆插件
    ├── lab06_mcp_subagent/       # 原生 stdio MCP + Sub-agent + K=3 门禁
    ├── lab07_taskgraph_bg/       # 持久化 DAG + 非阻塞后台子进程
    ├── lab08_worktree_lanes/     # 生产级 git worktree 隔离通道
    ├── lab09_agent_teams/        # 异步多 Agent 团队 + JSONL 邮箱 + 独立 Verifier
    ├── lab10_ts_langgraph/       # TS LangGraph.js + node:sqlite WAL + 跨进程 HITL
    ├── lab11_ts_hybrid_arch/     # 混合外层图 × 内层白盒 TS RAII 内核 + stdio MCP
    └── lab12_harness_dissection/ # Claude SDK vs dsh/Cordis 拆解 + PHASE3_RFC.md
```

</details>

---

全套 12 章（Phase 1 + 2A + 2B）已全部完成并通过离线验证。如果这套从零手写、拒绝黑盒的工程视角对你有启发，欢迎点个 Star —— 下一步将基于 [`PHASE3_RFC.md`](./labs/lab12_harness_dissection/PHASE3_RFC.md) 正式启动 **Phase 3 独立商业级 TypeScript Harness** 开发。
