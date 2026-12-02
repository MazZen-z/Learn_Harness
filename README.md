# Learn Harness

从零手写一个现代 **AI Agent Harness** 的渐进式工程学习仓库。  
**零第三方 Agent 框架**（不用 LangChain / LangGraph / CrewAI），只用原生 HTTP / SDK 与 Python 逐层实现，面向具备系统/引擎开发背景的工程师，彻底吃透 Agent 运行时底层机理与可控性边界。

---

## 核心心智模型（系统 / C++ 架构视角）

| Agent / Harness 概念 | 系统 / C++ 工程本质映射 |
| :--- | :--- |
| **LLM 本身** | 无状态的概率纯函数 `NextTokens = f(Context)` |
| **Agent Loop (Harness)** | 引擎主循环 `Tick()`（输入采样 → 推理 → 工具执行 → 环境反馈） |
| **Context Window** | 极小且会退化的 **L1 Cache / 工作内存**（Context Rot ≈ Cache Thrashing） |
| **Event Log + Projection** (`dsh`) | Append-Only Command/Replay Log + 确定性派生视图 |
| **Cordis: Revertible Effects** | **C++ RAII / Scope Guard**（注册即压栈，卸载按 LIFO 逆序反注册） |
| **Skills 三层渐进加载** | Soft Reference 元数据常驻 + 按需 Lazy Load / Streaming |
| **ACI（Agent-Computer Interface）** | 面向概率调用者的防呆协议层（低歧义 Schema + 高信噪比诊断报错） |
| **Eval & Verifiers** | 自动化单元测试 + 确定性回归门禁（CI Gate） |

---

## 章节进度路线（6-Lab Progressive Curriculum）

| 章节 | 目录 | 核心主题 | 交互可视化 | 状态 |
| :---: | :--- | :--- | :---: | :---: |
| **Lab 01** | [`labs/lab01_raw_loop`](./labs/lab01_raw_loop/README.md) | 裸 HTTP 协议循环、ToolRegistry、Wire 抓包、DeepSeek KV Cache 与 `reasoning_content` | [`visualizer.html`](./labs/lab01_raw_loop/visualizer.html) | ✅ 已完成 |
| **Lab 02** | [`labs/lab02_event_eval`](./labs/lab02_event_eval/README.md) | Event-Sourced Session + 三路确定性投影（`dsh` 思路）+ 崩溃续跑 + 防作弊自动评测器 | [`visualizer.html`](./labs/lab02_event_eval/visualizer.html) | ✅ 已完成 |
| **Lab 03** | [`labs/lab03_aci_recovery`](./labs/lab03_aci_recovery/README.md) | ACI 防呆工具（AST 事务回滚 + 94% 噪声蒸馏）、错误指纹死循环打断与受控 A/B 评测 | [`visualizer.html`](./labs/lab03_aci_recovery/visualizer.html) | ✅ 已完成 |
| **Lab 04** | [`labs/lab04_context_skills`](./labs/lab04_context_skills/README.md) | 非破坏性 Compaction（安全 Turn 边界）、Skills 三层渐进加载（省 82.9% 前缀）与外部笔记 `PLAN.md` | [`visualizer.html`](./labs/lab04_context_skills/visualizer.html) | ✅ 已完成 |
| **Lab 05** | [`labs/lab05_cordis_plugins`](./labs/lab05_cordis_plugins/README.md) | 150 行 Cordis 风格 RAII 插件微内核、Service 级联清理、5 大接缝与 6 个可逆业务插件 | [`visualizer.html`](./labs/lab05_cordis_plugins/visualizer.html) | ✅ 已完成 |
| **Lab 06** | [`labs/lab06_mcp_subagent`](./labs/lab06_mcp_subagent/README.md) | 原生 JSON-RPC 2.0 MCP（三原语 + RAII 回收）、Sub-agent 上下文隔离与 HarnessDev K=3 去噪门禁 | [`visualizer.html`](./labs/lab06_mcp_subagent/visualizer.html) | ✅ 已完成 |

---

## 快速开始

### 1. 环境准备（推荐 `uv`）

Windows PowerShell 安装 `uv`（会自动管理 Python 解释器与虚拟环境）：

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

在仓库根目录同步环境：

```powershell
uv sync
```

> 若使用 **PyCharm**，直接 `Open` 本仓库目录 `E:\Learn_Harness`，并将 Python Interpreter 指向本目录下的 `.venv\Scripts\python.exe` 即可断点调试。

### 2. 配置 API Key

复制环境变量模板并填入你的 DeepSeek API Key（`.env` 已在 `.gitignore` 中忽略）：

```powershell
Copy-Item .env.example .env
# 编辑 .env，填入真实的 DEEPSEEK_API_KEY
```

### 3. 运行 Lab 01

```powershell
uv run python labs/lab01_raw_loop/main.py
```

详细原理与对照实验见 [`labs/lab01_raw_loop/README.md`](./labs/lab01_raw_loop/README.md)。
