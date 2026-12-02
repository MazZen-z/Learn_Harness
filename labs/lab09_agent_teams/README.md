# Lab 09：异步多 Agent 团队（Shared TaskBoard + JSONL Mailbox + Idle/Wake + 独立 Verifier）

**Phase 2 · Stage 2A（自研前沿 Coding Harness 机制）收官之作！**

本章将前序所有核心组件——**Lab 05 Cordis RAII 微内核（`kernel/loop.py` 至今 0 行改动！）**、**Lab 07 持久化 DAG 任务图**、**Lab 08 物理隔离 `git worktree` 通道**——与 `learn-claude-code` 最前沿的异步多 Agent 团队原语拼装成一个**完整、白盒、并发安全、零第三方 Agent 框架**的多智能体 Harness：

1. **持久化只追加 JSONL 邮箱与唤醒总线（[`mailbox.py`](./mailbox.py)）**：
   * 每个成员拥有独立只追加磁盘队列 `.team/inbox/<agent_id>.jsonl`，配合 `.team/cursors.json` 游标实现 **跨进程重启安全的 Exactly-Once 消费**，同时保留 100% 不可变审计日志；
   * 内置 `threading.Condition` 唤醒总线：空闲成员在 `wait_for_wakeup()` 上挂起休眠（0% CPU 空转、0 Token 消耗），一旦有新邮件或 DAG 任务解锁广播立刻秒级唤醒。
2. **并发协调器、自主抢单 FSM 与独立 Verifier（[`team_runtime.py`](./team_runtime.py)）**：
   * **双锁分层并发（C++ 系统工程实践）**：`_board_lock` 保护 CAS 原子抢单 `claim_next_ready()`（杜绝多线程重复认领同一任务）；`_git_lock` 仅序列化 `.git` 元数据操作（防止 `.git/config.lock` 冲突），随即释放锁让各通道文件读写与测试真正多核并发；
   * **独立 Verifier（反自我打分红线）**：Worker 绝不能把自己的 DAG 任务标为 `completed`！必须发 `review_request` 给独立 Verifier，由 Verifier 亲自在目标隔离 Worktree 内跑确定性测试——失败则回发 `review_verdict(REJECTED)` 打回原通道重修，通过才隔离提交晋级 `KEPT`、完成 DAG 并广播 `task_ready` 唤醒空闲队友；
   * **优雅停机握手 FSM**：`shutdown_request` → 成员完成临界区 → 回发带 `correlation_id` 的 `shutdown_response(approved=True)` → 安全 `join()`，彻底杜绝僵尸线程与半写入损坏。
3. **Cordis 空间依赖与 LIFO RAII 卸载（[`team_plugin.py`](./team_plugin.py)）**：
   * 挂载到 Lab 05 `AgentKernel` 时自动 `scope.inject("task_graph_store")` 与 `scope.inject("worktree_manager")`；
   * `kernel.dispose_all()` 严格按 **LIFO 逆序** 先优雅关停全部团队线程，再由 Lab 08 清理遗弃 Worktree（同时保护全部已验收的 `KEPT` 分支），最后卸载 Lab 07 TaskGraph。

> **交互式动态演示网页（中/英双语，纯本地零依赖）**：  
> 用浏览器打开 [`visualizer.html`](./visualizer.html)，可逐帧演练并发 CAS 抢单、独立 Verifier 打回重修闭环、条件变量 Idle/Wake 唤醒以及优雅停机 LIFO 卸载。

---

## 一、模块地图

| 文件 | 核心职责 |
| :--- | :--- |
| [`mailbox.py`](./mailbox.py) | 持久化追加式 JSONL 邮箱 `JsonlMailboxStore`（`.team/inbox/*.jsonl`、`cursors.json` Exactly-Once 游标、`threading.Condition` 唤醒总线） |
| [`team_runtime.py`](./team_runtime.py) | 线程安全 `TeamBoardCoordinator`、自主抢单 + Idle/Wake + 优雅停机 Worker、反自我打分 `IndependentVerifier` 与 `AgentTeamRuntime` |
| [`team_plugin.py`](./team_plugin.py) | 零修改挂载到 Lab 05 `AgentKernel` 的可逆团队插件（自动注入 Lab 07 & Lab 08 服务、5 个指挥工具、RAII 优雅停机效应） |
| [`demo_runner.py`](./demo_runner.py) | 统一演示 CLI（`--demo-offline` 零成本真实多线程 + Git Worktree 团队演示 + DeepSeek Lead 审计实跑） |
| [`tests/test_lab09_core.py`](./tests/test_lab09_core.py) | 零 API Key 离线并发端到端测试（JSONL 游标重启恢复、4 Worker × 6 任务 CAS 零重复抢单、四章合体大联调 + 打回重修 + RAII 零泄漏） |

---

## 二、运行方式与 2 个必做实验

### 实验 A：零 API 成本实跑完整多 Agent 团队（全仓库 24 条单元测试 + 多线程实演）

```powershell
# 1. 运行全仓库 Labs 02-09 所有离线测试（24 条测试，零 API 消耗）
uv run pytest -v

# 2. 运行 Lab 09 离线多 Agent 团队演示（真实多线程 + 真实 git worktree + 独立 Verifier 打回重修）
uv run python labs/lab09_agent_teams/demo_runner.py --demo-offline
```

重点观察终端时间线：
1. `worker-a` 与 `worker-b` 并发原子抢下 `T1` 和 `T2`，各自在独立 `git worktree` 中编码；
2. `T1` 首轮故意提交 off-by-one 缺陷（返回 16 而非 17）→ 独立 `verifier` 拦截并打出 `[verify:REJECT]`；
3. `worker-a` 从 JSONL 邮箱收到诊断后在原通道修复重提（attempt=2）→ `[verify:PASS]` 并自动解锁 `['T3']`；
4. 处于 `IDLE` 休眠态的 `worker-b` 被条件变量瞬间唤醒，抢单交付 `T3` 并通过验收；
5. `kernel.dispose_all()` 完成全员 `Shutdown ACKs: {'verifier': True, 'worker-a': True, 'worker-b': True}`、`Alive threads: 0`、主仓库 `git status` 为空，且 3 条成果分支全部提交并 `KEPT`！

### 实验 B：真实 DeepSeek API Lead 审计与指挥停机

```powershell
uv run python labs/lab09_agent_teams/demo_runner.py
```

---

## 三、Stage 2A 里程碑达成：你已经拥有一套完整的自研白盒 Harness！

从 Lab 01 到 Lab 09，你用**零第三方 Agent 框架**从底层亲手搭起了一整套生产级可插拔架构：
* **协议与可观测**：原生 HTTP + Wire 抓包 + Prefix KV Cache + Event-Sourced 重放（Labs 01–02）；
* **可控与上下文**：ACI AST 回滚 + 死循环熔断 + 非破坏性 Compaction + 三层 Skills（Labs 03–04）；
* **可组合微内核**：150 行 Cordis RAII 微内核（Labs 06–09 全部零改动插件化接入）（Lab 05）；
* **开放与验收**：原生 JSON-RPC 2.0 MCP + 上下文隔离 Sub-agent + K=3 去噪门禁（Lab 06）；
* **前沿自主团队**：持久化 DAG + 非阻塞后台任务 + 真实 `git worktree` 隔离通道 + JSONL 邮箱 + Idle/Wake + 独立 Verifier（Labs 07–09）。

下一站进入 **Stage 2B（Labs 10–11）**：把这套白盒功底迁移到商业编排框架 **LangGraph**（持久化 `StateGraph` + SQLite Checkpointer + 跨进程 HITL `interrupt()/resume`）以及**混合生产架构与 2026 商业框架全景选型**！
