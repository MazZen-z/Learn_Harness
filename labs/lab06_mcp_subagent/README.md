# Lab 06：原生 MCP 开放协议、Sub-agent 上下文隔离与 HarnessDev K=3 去噪门禁

作为整个 `Learn_Harness` 系列的收官之作，本章直接复用 **Lab 05 的 Cordis 风格 RAII `AgentKernel`**，把最后三块生产级拼图以零耦合插件和外层验收门禁的方式补齐：

1. **零第三方依赖原生 MCP（[`mcp_server.py`](./mcp_server.py) + [`mcp_client.py`](./mcp_client.py) + [`mcp_plugin.py`](./mcp_plugin.py)）**：
   * 剥掉 SDK 黑盒，用纯 Python 逐行 JSON-RPC 2.0 `stdio` 完整实现 MCP 的三大标准原语：**Tools**、**Resources**、**Prompts**；
   * 通过 `create_mcp_bridge_plugin()` 动态发现并挂载远端 `mcp__<alias>__*` 工具到 Lab 05 `AgentKernel`，`scope.dispose()` 时按 LIFO 逆序自动注销工具并优雅关闭子进程，杜绝孤儿进程泄漏。
2. **Sub-agent 上下文隔离插件（[`subagent_plugin.py`](./subagent_plugin.py)）**：
   * 回归第一性原理：Sub-agent 不是“多角色闲聊”，而是**上下文隔离 + 最小权限的函数调用**；
   * 子 Agent 运行在全新独立的 `AgentKernel` 与 `EventStore` 中，仅配只读 MCP 工具（绝不挂载写/删或 `spawn_subagent` 自身防递归）；吞下全部高噪音心跳日志后，只向主上下文返回 `<= 1,200` 字符的精炼结论（实测屏蔽 **>90%** 中间噪音）。
3. **HarnessDev 多轮去噪与多桶防退化门禁（[`denoised_eval.py`](./denoised_eval.py)）**：
   * 区分 **`pass@k`**（K 次里碰巧对 1 次）与 **`pass^k`**（K 次全部稳定通过）；
   * 强制执行 4 条生产晋级红线：`K >= 3`、`weighted_delta >= min_score_delta`、多任务桶零退化、`token_cost_ratio <= 1.25`；
   * 内置蒙特卡洛方差仿真，用数据证明为何单次 `K=1` 评测存在极高的误晋级率（False Positive）。

> **交互式动态演示网页（中/英双语，纯本地零依赖）**：  
> 用浏览器打开 [`visualizer.html`](./visualizer.html)，可逐帧查看 JSON-RPC 2.0 MCP 握手、父/子上下文隔离对照、K=3 门禁仪表盘与 6 章全景架构图。

---

## 一、模块地图

| 文件 | 核心职责 |
| :--- | :--- |
| [`mcp_server.py`](./mcp_server.py) | 独立子进程 JSON-RPC 2.0 `stdio` MCP Server（`initialize` + `Tools / Resources / Prompts` 三原语） |
| [`mcp_client.py`](./mcp_client.py) | 原生 `stdio` MCP Client（管道通信、帧记录、幂等 `close()` 防僵尸子进程） |
| [`mcp_plugin.py`](./mcp_plugin.py) | 挂载到 Lab 05 `AgentKernel` 的可逆 MCP 桥接插件（动态发现 + RAII 自动关子进程） |
| [`subagent_plugin.py`](./subagent_plugin.py) | 挂载到 Lab 05 `AgentKernel` 的 Sub-agent 隔离插件（独立子内核、最小权限、噪声屏蔽率统计） |
| [`denoised_eval.py`](./denoised_eval.py) | `pass@k` / `pass^k` 统计、多桶防退化与成本门禁、K=1 vs K=3 vs K=5 蒙特卡洛仿真 |
| [`demo_runner.py`](./demo_runner.py) | 统一演示 CLI（支持 `--demo-mcp`、`--demo-gate` 零成本演练与真实 DeepSeek 联跑） |
| [`fixtures/knowledge_base/`](./fixtures/knowledge_base/) | 模拟生产 503 故障的多份高噪音心跳日志与 `runbook.md` |
| [`tests/test_lab06_core.py`](./tests/test_lab06_core.py) | 零 API Key 离线端到端测试（真实 MCP 子进程 + Sub-agent 噪声屏蔽 + 四重门禁验证） |

---

## 二、运行方式与 3 个必做实验

### 实验 A：零成本实跑真实 `stdio` MCP 子进程 + RAII 自动回收

```powershell
# 1. 运行全仓库所有 6 章单元测试（Labs 02-06 共 16 条测试）
uv run pytest -v

# 2. 真实拉起 mcp_server.py 子进程，验证三原语与 dispose() 自动杀子进程
uv run python labs/lab06_mcp_subagent/demo_runner.py --demo-mcp
```

### 实验 B：零成本体验 HarnessDev K=3 去噪门禁与误晋级率仿真

```powershell
uv run python labs/lab06_mcp_subagent/demo_runner.py --demo-gate
```
重点观察：
* 当候选版本真实能力与基线**完全相同（0 真实提升）**时，`K=1` 单次跑分的误晋级率高达 ~53.8%，而提升至 `K=3` / `K=5` 后误判率显著收敛；
* 候选 A（单桶退化过拟合）被 `BUCKET_REGRESSION` 坚决拒绝，候选 B（多桶均衡提升 + 降 Token）获准 `PROMOTE`。

### 实验 C：真实 DeepSeek API 联跑（主 Agent + 隔离 Sub-agent + 真实 MCP Server）

```powershell
uv run python labs/lab06_mcp_subagent/demo_runner.py
```
运行后对比查看 `traces/lab06_mcp_subagent/` 下的 `parent_trace.md` 与 `sub_01_events.jsonl`：
* `sub_01_events.jsonl` 吞下了全部 `[HEARTBEAT]` 噪音日志并调用了 MCP `calc_sla(184, 10000)`；
* `parent_trace.md` 极其干净，只收到一条带精准根因（`DB_POOL_EXHAUSTED_503`）与 SLA（`98.16%`）的精炼摘要！

---

## 三、全 6 章毕业地图：从这里走向生产落地（UE5 / `dsh` / 自研底座）

至此你已经从零亲手走完了现代 Agent Harness 的全部 6 层核心机理：

1. **Lab 01**：看透裸 HTTP 无状态协议、1:1 `tool_call_id` 配对、DeepSeek Prefix KV Cache 与 `reasoning_content`；
2. **Lab 02**：建立单一事实源 `EventStore`、三路纯函数投影（`dsh-session-projection`）、崩溃续跑、时间旅行与防作弊 Verifier；
3. **Lab 03**：证明 ACI 防呆（AST 事务回滚 + 94% 日志蒸馏）与 `ErrorRecoveryGuard` 死循环打断才是 80% 可控性来源；
4. **Lab 04**：掌握 Context Engineering（82.9% 省流的三层 Skills、安全 Turn 边界非破坏性 Compaction 与外部 `PLAN.md`）；
5. **Lab 05**：亲手落地 Cordis 论文精髓（RAII LIFO 可逆副作用 + Service 依赖级联 + 极薄 5 接缝内核）；
6. **Lab 06**：用开放协议 MCP、上下文隔离 Sub-agent 与 K=3 去噪晋级门禁完成生产工程闭环。

现在无论你下一步是**直接基于 DeepSeek Harness (`dsh`) 按 `UE_DSH_RSI_Engineering_Spec.md` 写工作室插件**，还是**演进自己的定制 Harness**，每一层你都已具备 100% 的白盒排障与效果管控力！
