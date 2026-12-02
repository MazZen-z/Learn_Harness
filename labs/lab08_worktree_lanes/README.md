# Lab 08：生产级 Git Worktree 隔离执行通道（Execution Lanes）

**Phase 2（Stage 2A：前沿 Coding Harness 机制吸收）** 第二章。

Lab 07 解锁了任务级并行（DAG 任务图 + 非阻塞后台任务），但立刻引出一个致命的工程现实：**如果两个并发任务（或一次探索性重构 + 一个紧急修复）同时改写同一个工作目录里的文件，它们会互相覆盖代码、搞脏 `git diff` 并毁掉增量编译缓存。**

本章吸收 `learn-claude-code` 的 **Worktree 任务隔离（Control Plane × Execution Plane）** 思想，基于真实 `git worktree` 命令实现生产级隔离执行通道，并继续**零修改**挂载到 Lab 05 的 `AgentKernel` 上：

1. **执行面引擎（[`worktree_manager.py`](./worktree_manager.py)）**：
   * **C++ / UE / 版本控制类比**：等价于为每个并发任务即时分配一个独立的 Perforce Workspace / 轻量化本地 Branch Checkout，共享同一份底层 `.git` 对象库（近乎零磁盘冗余、毫秒级拉起）；
   * **物理文件隔离 + 主工作区零污染**：两个通道可以同时改写同一份文件（如 `pricing.py`）并各自执行测试，主仓库 `git status --short` 始终保持 100% 干净（`.worktrees/` 写入本地 `.git/info/exclude`，绝不脏改受版本控制的 `.gitignore`）；
   * **防呆工程细节**：通道名正则白名单防路径穿越、`Path.is_relative_to()` 目录越狱拦截、子进程自动注入 `PYTHONDONTWRITEBYTECODE=1` 根治 `__pycache__/*.pyc` 污染 Diff 与提交；
   * **双落盘审计**：状态索引 `.worktrees/index.json` + 追加式事件流 `.worktrees/events.jsonl`（`lane.created` / `lane.exec` / `lane.diff` / `lane.committed` / `lane.kept` / `lane.removed` / `lane.raii_cleanup`）。
2. **控制面 × 执行面 Cordis 空间组合（[`worktree_plugin.py`](./worktree_plugin.py)）**：
   * 若内核已挂载 Lab 07 的 `task_graph` 插件，自动调用 **`scope.inject("task_graph_store")`** 建立活依赖边；
   * **`lane_create(name, task_id)`**：先向 DAG 认领绑定任务，自动继承 Lab 07 的 `TASK_BLOCKED` 守卫（上游未完成绝不建目录！）；
   * **`lane_close(lane, action="keep"|"remove", complete_bound_task=True)`**：支持 **Keep（隔离提交并保留分支供 PR 审阅）** 或 **Remove（彻底删除工作树与临时分支）**，同时原子完成绑定任务并解锁下游 `READY` 节点；
   * **Cordis RAII 选择性回收**：卸载或异常退出时，`cleanup_active_lanes()` **只清理遗弃的 `active` 临时通道**，**完整保留已晋级的 `kept` 成果通道**！

> **交互式动态演示网页（中/英双语，纯本地零依赖）**：  
> 用浏览器打开 [`visualizer.html`](./visualizer.html)，可逐帧演练双通道并行改同一文件、DAG × Worktree 空间组合、独立 Diff 提炼与 Keep/Discard，以及 RAII 选择性回收。

---

## 一、模块地图

| 文件 | 核心职责 |
| :--- | :--- |
| [`worktree_manager.py`](./worktree_manager.py) | 真实 `git worktree` 通道管理器（隔离读写/执行、`PYTHONDONTWRITEBYTECODE=1`、Diff 提炼、隔离提交、`.git/info/exclude`、索引与 JSONL 审计日志） |
| [`worktree_plugin.py`](./worktree_plugin.py) | 零修改挂载到 Lab 05 `AgentKernel` 的可逆插件（7 个防呆 ACI 工具、`scope.inject("task_graph_store")` 空间组合、RAII 选择性清理） |
| [`demo_runner.py`](./demo_runner.py) | 统一演示 CLI（`--demo-offline` 零成本真实 Git 演练 + DeepSeek API 沙盒联跑） |
| [`tests/test_lab08_core.py`](./tests/test_lab08_core.py) | 零 API Key 离线端到端测试（双通道并行同文件隔离、DAG 联动 + RAII 选择性回收、持久化与审计日志校验） |

---

## 二、运行方式与 2 个必做实验

### 实验 A：零 API 成本离线演练（全仓库 21 条单元测试 + 真实 Git Worktree 隔离演示）

```powershell
# 1. 运行 Labs 02-08 全量回归测试（21 条测试，零 API 消耗）
uv run pytest -v

# 2. 运行 Lab 08 离线演示（真实 git worktree 并行同文件修改 + Keep/Remove + RAII 选择性回收）
uv run python labs/lab08_worktree_lanes/demo_runner.py --demo-offline
```

重点观察终端输出：
1. 上游 `T1`/`T2` 未完成时尝试为 `T3` 开通道被 `TASK_BLOCKED` 拦截，零目录泄露；
2. `fix-tax` 与 `exp-promo` 两个通道同时修改 `pricing.py`，分别跑出 `110.0` 与 `88.0`，此时主仓库 `git status --short` 仍为空；
3. `fix-tax` 干净提交并晋级 `KEPT`（`changed_files=['pricing.py']`，无 `.pyc` 污染），`exp-promo` 丢弃 `REMOVED`，自动解锁 `T3`；
4. 最后新开一个遗弃通道 `abandoned-wip` 后执行 `kernel.dispose_all()`：`abandoned-wip` 被瞬间销毁，而 `fix-tax` 完好保留在磁盘与 `git worktree list` 中！

### 实验 B：真实 DeepSeek API 沙盒联跑

```powershell
uv run python labs/lab08_worktree_lanes/demo_runner.py
```

运行后在 `traces/lab08_worktree_lanes/sandbox_repo/.worktrees/` 下查看 `index.json`、`events.jsonl` 与独立保留的 `fix-tax` 工作树分支。

---

## 三、架构演进定位（通往 Lab 09）

至此，你自己的 Harness 已经齐备了多 Agent 并行协作所需的**全部基础设施**：
* **Lab 05**：Cordis RAII 可逆微内核（`loop.py` 至今保持 0 行改动）；
* **Lab 07**：持久化 DAG 控制面（`task_graph_store`）+ 非阻塞后台通知；
* **Lab 08**：物理隔离的 Git Worktree 执行面（`worktree_manager`）。

下一章 **Lab 09（异步多 Agent 团队）** 将直接把这些服务拼装起来，引入 JSONL Mailbox 邮箱协议、Idle/Wake 休眠唤醒、Teammate 自主认领 `READY` 任务并各自在独立 Worktree 通道中干活 + 独立 Verifier 验收闭环！
