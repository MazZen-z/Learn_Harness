# Lab 04：Context Engineering —— 击破 Context Rot（非破坏性压缩 + Skills 三层加载 + 外部笔记）

把上下文窗口当成**极其有限且会退化的 L1 Cache / 工作内存**。长程任务里 Token 越塞越多，模型召回和推理精度会断崖式下降（Context Rot）。本章用三套互补的工程机制彻底解决长程上下文管理难题：

1. **Skills 三层渐进披露（[`skills.py`](./skills.py)）**：Level 1 元数据常驻（实测比全量塞 System Prompt 省 **82.9%** 静态前缀 Token）→ Level 2 命中时按需载入 `SKILL.md` → Level 3 把精确算账/校验卸载给确定性 Python 脚本（零 LLM 数学幻觉）。
2. **非破坏性压缩与安全 Turn 边界（[`compactor.py`](./compactor.py) + [`projections.py`](./projections.py)）**：绝不删除 `events.jsonl` 里的历史事件，只在**已完成 Turn 的完整边界**追加一条不可变 `CompactionEvent`，`project_to_messages()` 自动从压缩锚点往后折叠（既压平上下文曲线，又绝不切碎 `tool_call_id` 配对导致 HTTP 400，且保持 `ignore_compaction=True` 全量无损回放）。
3. **结构化外部工作笔记（[`memory_notes.py`](./memory_notes.py)）**：将已完成步骤、关键发现和下一步计划持久化到上下文窗口之外的 `work_notes.json` + `PLAN.md`，即使短期历史被彻底压缩也能精准续跑。

> **交互式动态演示网页（中/英双语，纯本地零依赖）**：  
> 用浏览器打开 [`visualizer.html`](./visualizer.html)，可直观体验 L1 Cache 预算水位变化、安全 Turn 边界切分、3 层 Skills 逐级激活以及外部笔记 `PLAN.md` 如何穿越全量压缩。

---

## 一、模块地图

| 文件 / 目录 | 核心职责 |
| :--- | :--- |
| [`events.py`](./events.py) | 延续 EventStore，新增 `CompactionEvent` / `SkillLoadedEvent` / `NoteUpdatedEvent` |
| [`projections.py`](./projections.py) | 升级 `project_to_messages()` 支持从最新 `CompactionEvent` 折叠，同时支持 `ignore_compaction=True` 全量审计 |
| [`compactor.py`](./compactor.py) | `find_completed_turn_boundaries()` 安全 Turn 边界对齐 + `ContextCompactor` 预算触发器 |
| [`skills.py`](./skills.py) | `SkillRegistry`：Level 1 索引、Level 2 `SKILL.md` 加载、Level 3 确定性脚本沙箱执行 |
| [`memory_notes.py`](./memory_notes.py) | `ExternalNotesStore`：读写 `work_notes.json` 并自动同步人类可读 `PLAN.md` |
| [`tools.py`](./tools.py) & [`harness.py`](./harness.py) | 集成文件/Skills/笔记工具与自动压缩主循环 CLI |
| [`skills/`](./skills/) | 3 个真实三层技能：`csv_audit`、`config_migration`、`code_review_checklist`（均含 `SKILL.md` + `scripts/*.py`） |
| [`fixtures/audit_workspace/`](./fixtures/audit_workspace/) | 30 行含 3 处异常的财务流水 `ledger.csv` + 待迁移旧版 `legacy_config.json` |
| [`tests/test_lab04_core.py`](./tests/test_lab04_core.py) | 零 API Key 离线确定性单测（覆盖三层技能、Turn 边界压缩与清空历史靠外部笔记续跑） |

---

## 二、运行方式与 3 个必做实验

### 实验 A：零成本量化 Level-1 元数据索引 vs 全量塞 System Prompt

```powershell
# 1. 运行 Lab 04 全部离线单元测试（无需 API Key）
uv run pytest -v labs/lab04_context_skills/tests/test_lab04_core.py

# 2. 零成本测量 3 个 Skills 的前缀 Token 节省比例（实测省 82.9%！）
uv run python labs/lab04_context_skills/harness.py --benchmark-skills-prefix
```

### 实验 B：实跑多步任务 + 触发非破坏性 Compaction（观察预算曲线被压平）

调低 `--context-budget 1800` 或加 `--demo-force-compact-turn 3`，让压缩在多步任务中途真实触发：

```powershell
uv run python labs/lab04_context_skills/harness.py --context-budget 1800 --demo-force-compact-turn 3
```

跑完后打开 `traces/lab04_context/` 下生成的 5 份产物：
* `events.jsonl` — 原始全量事件一字不删，中间多出一条 `type="compaction"` 锚点；
* `trace_readable.md` — 直观查看 `Active vs Raw Est Tokens` 与压缩节省百分比；
* `PLAN.md` & `work_notes.json` — Agent 在上下文之外维护的结构化工作进度；
* `config_v2.json` — 经 `validate_schema.py`（Level-3 脚本）确定性校验通过的迁移配置。

### 实验 C：为什么不能直接 `messages[-4:]`？（安全 Turn 边界验证）

精读 [`compactor.py`](./compactor.py) 的 `find_completed_turn_boundaries()` 与 [`tests/test_lab04_core.py`](./tests/test_lab04_core.py) 中的 `test_non_destructive_compaction_turn_boundary_and_lossless_replay`：
* `seq=1..6` 包含 3 个完整轮次（边界为 `[2, 4, 6]`）；
* 保留最近 1 轮时，切分点严格锁定在 `seq=4`，既不会在 `assistant(tool_calls)` 和 `role="tool"` 之间一刀切出孤儿消息（避免 HTTP 400），也不会动到 `seq=0` 的静态前缀。

---

## 三、刻意留下的架构债（将在 Lab 05 解决）

至此你已经亲手在主循环里接上了 **EventStore、ACI 蒸馏、ErrorRecoveryGuard、ContextCompactor、Skills、ExternalNotes**——你会明显感到 `harness.py` 开始变重、各模块靠 `if/else` 写死耦合在循环体里。

这正是进入 **Lab 05（100 行轻量 RAII 插件容器 —— 吃透 Cordis 论文的“时空可组合性与可逆副作用”）** 的最佳时机：把以上全部能力抽成独立可热插拔插件，让主循环彻底回归 ~120 行极薄内核！
