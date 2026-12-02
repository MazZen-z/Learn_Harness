# Lab 02：Event-Sourced Session + 确定性投影 + 最小自动评测器

本章直接偿还 Lab 01 刻意留下的前两笔架构债：
1. **彻底消灭主循环里的易变内存 `messages[]`** → 升级为只增不减的不可变事件流（`events.jsonl`）与纯函数派生视图（对应 `deepseek-harness` 的 `dsh-session-projection` 思想）。
2. **告别肉眼“感觉还行”** → 构建带隔离沙箱、防作弊外置验收器（Anti-Cheat Verifier）和客观成绩单 `score.json` 的最小评测闭环。

> **交互式动态演示网页（中/英双语，纯本地零依赖）**：  
> 用浏览器直接打开 [`visualizer.html`](./visualizer.html)，可分步动态查看事件溯源、三路投影实时切换、崩溃断点续跑、时间旅行切片与防作弊评测闭环。

---

## 一、模块架构与职责边界

```text
                       +-----------------------------+          +---------------------------+
                       |         Projections         | messages |       DeepSeek API        |
                       |       projections.py        | -------> |  POST /chat/completions   |
                       | messages[] · md · metrics   |          +-------------+-------------+
                       +--------------^--------------+                        |
                                      | pure fold                             | response
+----------------------+              |                                       v
|      AgentRunner     |   append   +-----------------------------+ flush  +---------------------------+
|      harness.py      | ---------> |         EventStore          | -----> |      Disk Artifacts       |
|  _drive_loop/resume  | <--------- |          events.py          |        | events.jsonl + trace.md   |
+----------+-----------+   reload   +--------------^--------------+        +---------------------------+
           |                                       | ToolResultEvent
           | dispatch                              |
           v                                       |
+----------------------+            +-----------------------------+        +---------------------------+
|     SandboxTools     | ---------> |        Isolated Copy        | verify |      Eval & Verifier      |
|       tools.py       |  edit/test |    temp sandbox / task      | -----> |      eval_runner.py       |
+----------------------+            +-----------------------------+        | Anti-Cheat pytest->score  |
                                                                           +---------------------------+
```

| 文件 | 核心职责 | 关键设计不变量 |
| :--- | :--- | :--- |
| [`events.py`](./events.py) | `SessionEvent` 强类型不可变事件联合体 + `EventStore` | `frozen=True`；`seq` 严格单调 `0, 1, 2...`；每次 `append()` 立即刷盘 `events.jsonl` |
| [`projections.py`](./projections.py) | 三个纯函数折叠视图 + 崩溃恢复推导 | 同一份事件流确定性派生 `messages[]` / `trace_readable.md` / `SessionMetrics` |
| [`tools.py`](./tools.py) | 沙箱化代码读写与单测工具集 | 有序字典保 KV Cache；`replace_in_file` 强制唯一精确匹配；`Error-as-Observation` |
| [`harness.py`](./harness.py) | 事件驱动主循环、`--resume` 续跑与 `--replay-seq` 时间旅行 | 主循环零可变消息状态；自动补齐崩溃前未完成的 `tool_calls` |
| [`eval_runner.py`](./eval_runner.py) | 5 题待修 Bug 考场调度器 + 防作弊外置 Verifier | 每题独立临时沙箱拷贝；验收前强行还原权威 `test_bugs_suite.py` 后跑 `pytest` |
| [`tests/test_lab02_core.py`](./tests/test_lab02_core.py) | 零 API Key 离线确定性单元测试 | 覆盖序列化往返、时间旅行、`reasoning_content` 保留、崩溃续跑与防作弊验证 |

---

## 二、必须吃透的 4 个底层原理

1. **Event Sourcing（单一事实源，C++ 类比：Command / Replay Buffer）**
   * 所有状态变更只做 `append()`，绝不原地修改历史。
   * `LlmResponseEvent` 原封不动保存 `reasoning_content` 与 `tool_calls`，从根源上保证重放和续跑兼容 `deepseek-reasoner`。
2. **Deterministic Projections（`dsh-session-projection` 精髓）**
   * 发给 DeepSeek API 的 `messages[]`、给人排障看的 `trace_readable.md`、给评测用的 `SessionMetrics`，**全部只是同一份事件流的只读投影**。
   * **时间旅行副产品**：对任意前缀切片 `events[:k]` 调用 `project_to_messages()`，即可 100% 确定性复现第 `k` 个事件时刻模型看到的精确上下文。
3. **Crash-Consistent Resume（崩溃一致性恢复）**
   * 最危险的崩溃点不是两轮之间，而是**已提交 `LlmResponseEvent(tool_calls=[id_1])` 后、尚未写入 `ToolResultEvent(id_1)` 前**。
   * 如果直接重启续跑去调 LLM，会立刻违反 `tool_calls` 1:1 配对不变量并触发 HTTP 400。
   * `find_pending_tool_calls()` 在 `--resume` 启动时先扫描尾部缺失的 `tool_call_id`，自动补齐执行并提交 `ToolResultEvent`，再无缝进入下一轮推理。
4. **Eval-Driven Development & Anti-Cheat Verifier（可控性的锚点）**
   * 沙箱隔离确保 Task 1 的修改不会污染 Task 2。
   * **防作弊底线**：Agent 拥有沙箱写权限，理论上可能偷改测试文件让断言恒为 `True`。`run_immutable_pytest_verifier()` 在最终判定前会用只读权威副本覆写测试文件并标记 `test_file_tampered`，确保分数绝对客观。

---

## 三、运行方式

### 0. 先跑零成本离线自检（无需消耗 API Token）

```powershell
# 1. 运行 Lab 02 核心机制单元测试（EventStore、时间旅行、崩溃续跑、Anti-Cheat）
uv run pytest -v labs/lab02_event_eval/tests/test_lab02_core.py

# 2. 零成本干跑考场基线，确认 5 道待修 Bug 初始全部 0/5 FAIL
uv run python labs/lab02_event_eval/eval_runner.py --dry-run-baseline
```

---

## 四、必做的 3 个对照实验

### 实验 A：模拟“已收 tool_calls、未执行工具”中途崩溃，再用 `--resume` 断点续跑
1. 故意在 Turn 1 提交 `LlmResponseEvent` 后、执行工具前抛出模拟崩溃：
   ```powershell
   uv run python labs/lab02_event_eval/harness.py --demo-crash-after-turn 1 --demo-crash-before-tool
   ```
   此时打开 `traces/lab02_session/events.jsonl`，可以看到末尾停在 `seq=1 (llm_response)`，没有对应的 `tool_result`。
2. 用 `--resume` 重启进程恢复：
   ```powershell
   uv run python labs/lab02_event_eval/harness.py --resume
   ```
   观察控制台输出 `[RESUME] Found ... pending tool call(s)`：它会自动补完 Turn 1 缺失的工具调用，然后直接进入 Turn 2（且不重复花 Turn 1 的 Token），最终正常完赛。

### 实验 B：纯离线时间旅行回放（Time-Travel Replay）
无需任何网络请求，对实验 A 生成的 `events.jsonl` 做任意前缀切片，检查历史上任意时刻的模型精确输入与指标快照：
```powershell
# 查看 seq=0（初始状态）的模型输入
uv run python labs/lab02_event_eval/harness.py --replay-seq 0

# 查看 seq=2（执行完第 1 个工具后、进入 Turn 2 前）的模型精确输入与累计指标
uv run python labs/lab02_event_eval/harness.py --replay-seq 2
```

### 实验 C：沙箱自动评测与客观成绩单 `score.json`
先跑单题验证流程（省 Token、快速看完整报告）：
```powershell
uv run python labs/lab02_event_eval/eval_runner.py --task task_01_discount
```
确认顺畅后跑全部 5 题考场：
```powershell
uv run python labs/lab02_event_eval/eval_runner.py
```
跑完后打开：
* `traces/lab02_eval/score.json` — 全局通过率、平均步数、平均 Token 与 KV Cache 命中率；
* `traces/lab02_eval/<task_id>/trace_readable.md` — 每一道题的人类可读全过程排障报告。

---

## 五、刻意留下的架构债（将在 Lab 03 解决）

1. **工具 ACI 与报错引导仍较朴素**：还没有做“坏工具 vs 好工具”的对照量化，也没有针对重复同一报错的死循环熔断钩子。
2. **上下文还没有做长程防污染**：当前任务短，一旦遇到大文件输出或 15+ 轮长任务，仍会撞到 Context Rot（将在 Lab 04 用非破坏性 `CompactionEvent` + Skills 渐进加载解决）。
3. **主循环与护栏/观测仍是硬编码直连**：将在 Lab 05 抽离为 100 行 RAII 插件容器（Cordis 思想）。
