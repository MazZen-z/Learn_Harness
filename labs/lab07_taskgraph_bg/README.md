# Lab 07：持久化 DAG 任务图（TaskGraph）与非阻塞后台任务调度

进入 **Phase 2（Stage 2A：前沿 Coding Harness 机制吸收）** 的第一章。

本章直接将 **Claude Code / `learn-claude-code`** 中最关键的两项长程自主执行原语——**带依赖关系的持久化任务图（`blockedBy` DAG）**与**非阻塞后台任务及通知回流**——封装成两个完全可逆的 Cordis 插件，**零修改**挂载到 Lab 05 的 `AgentKernel` 上：

1. **持久化 DAG 任务图（[`task_graph.py`](./task_graph.py)）**：
   * **C++ / UE 类比**：把 Unreal Engine 的 `FGraphEventRef` 依赖图落盘到 `task_graph.json`；
   * **DFS 环检测（`_creates_cycle`）**：创建节点或追加 `blocked_by` 边前强制校验有向环，杜绝 `A -> B -> A` 死锁；
   * **严格依赖守卫（`claim_task`）**：上游依赖未全部 `completed` 时直接返回 `TASK_BLOCKED`，防止概率模型跳过前置编译/检查步骤；
   * **自动解锁（`complete_task`）**：完成节点后计算 `after_ready - before_ready`，即时返回刚刚解锁的下游 `READY` 任务清单；
   * 通过 `scope.provide("task_graph_store", store)` 暴露共享服务，为 **Lab 09（异步多 Agent 团队）** 的自主认领看板打好地基。
2. **非阻塞后台任务与双保险通知回流（[`bg_runner.py`](./bg_runner.py) + [`plugins.py`](./plugins.py)）**：
   * 解决真实工程痛点（如 UE5 UBT 编译、全量自动化回归）：`bg_run_python` 通过 `subprocess.Popen` + 守护监听线程在 **毫秒级（~3.5ms）** 返回 `job_id`，主循环继续推进其他独立任务，绝不干等；
   * **双接缝通知回流（保 DeepSeek Prefix KV Cache）**：
     * **主路径 · Seam 3（`after_tool_call`）**：任意工具执行返回时顺手 `drain_notifications()`，把刚完成的后台摘要追加在工具结果尾部——既永久记入 `EventStore`，又**绝不修改 `system` 前缀**，Prefix KV Cache 100% 稳定；
     * **兜底路径 · Seam 1（`before_model_call`）**：捕获工具返回后到下一轮推理前刚刚结束的后台任务，追加到尾端消息；
   * **RAII 零孤儿回收**：在 `PluginScope` 注册 `scope.effect("shutdown_bg_subprocesses", manager.shutdown_all)`，会话结束或异常卸载时按 LIFO 逆序强杀全部未结束后台子进程。

> **交互式动态演示网页（中/英双语，纯本地零依赖）**：  
> 用浏览器打开 [`visualizer.html`](./visualizer.html)，可逐帧演练 DAG 自动解锁、DFS 成环拦截、非阻塞后台任务与双接缝通知回流、以及 RAII 零孤儿清理。

---

## 一、模块地图

| 文件 | 核心职责 |
| :--- | :--- |
| [`task_graph.py`](./task_graph.py) | 持久化 DAG `TaskGraphStore`（`TaskNode`、DFS 成环检测、阻塞守卫、`complete_task` 自动解锁、Markdown 看板渲染） |
| [`bg_runner.py`](./bg_runner.py) | 非阻塞后台执行器 `BackgroundTaskManager`（`Popen`、守护监听线程、输出尾裁剪、线程安全 `queue.Queue`、超时强杀与 `shutdown_all`） |
| [`plugins.py`](./plugins.py) | 零修改挂载到 Lab 05 `AgentKernel` 的两大可逆插件（`create_task_graph_plugin` 与 `create_background_tasks_plugin`） |
| [`demo_runner.py`](./demo_runner.py) | 统一演示 CLI（支持 `--demo-offline` 零成本演练与真实 DeepSeek API 联跑） |
| [`tests/test_lab07_core.py`](./tests/test_lab07_core.py) | 零 API Key 离线端到端测试（DAG 环检测/解锁/持久化重启 + 真实后台子进程非阻塞回流 + RAII 强杀零孤儿） |

---

## 二、运行方式与 2 个必做实验

### 实验 A：零 API 成本离线演练（全套单元测试 + DAG/异步/RAII 演示）

```powershell
# 1. 运行 Labs 02-07 全量回归测试（18 条测试）
uv run pytest -v

# 2. 运行 Lab 07 零成本离线演示（真实拉起后台子进程，验证 3.5ms 返回、自动解锁与 RAII 秒杀清理）
uv run python labs/lab07_taskgraph_bg/demo_runner.py --demo-offline
```

重点观察终端输出：
* 越级认领 `T3` 与制造 `T1 -> T3` 依赖环均被确定性引擎拦截；
* `bg_run` 在约 **3–5ms** 内立刻返回，后台子进程运行时主线程同步推进完成 `T1` 和 `T2`，自动解锁 `T3`；
* 最后启动一个 60 秒长阻塞任务，调用 `kernel.dispose_all()` 后立刻确认 `active=0`，零孤儿残留。

### 实验 B：真实 DeepSeek API 联跑（多节点 DAG + 后台异步 Python 任务）

```powershell
uv run python labs/lab07_taskgraph_bg/demo_runner.py
```

运行后查看 `traces/lab07_taskgraph_bg/` 下的 `task_graph.json` 与 `trace_readable.md`，观察模型如何先建 3 节点 DAG、并行丢出两个后台任务、经由 `[BACKGROUND NOTIFICATIONS]` 回流完成 `T1`/`T2` 并解锁 `T3`。

---

## 三、架构演进定位（通往 Lab 08 & Lab 09）

* **不改一行内核**：Lab 05 的 `kernel/loop.py` 在 Lab 06 和 Lab 07 中均保持 **0 行改动**，所有新能力完全作为可逆插件挂载；
* **为下一章铺路**：
  * **Lab 08（Git Worktree 隔离执行通道）** 将把后台/并行修改隔离到独立的 `git worktree` 沙盒目录，避免多任务写坏主工作区；
  * **Lab 09（异步多 Agent 团队）** 将直接消费本章提供的 `task_graph_store` 服务，叠加 JSONL Mailbox 邮箱协议，让多个并行 Teammate 自主认领 `READY` 任务并协同交付。
