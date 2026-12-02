# Lab 03：ACI 工具防呆设计、高信噪比诊断蒸馏与重复报错自修熔断

本章做一场**严格受控的 A/B 工程实验**——保持**底模、静态 System Prompt 与防作弊考场完全一致**，仅切换工具 ACI 层与自修守卫，验证现代 Agent 工程最核心的经验法则：

> **生产环境中超过 80% 的 Agent 异常并非模型能力上限所致，而是糟糕的工具接口（ACI）、低信噪比原始日志与缺乏死循环保护造成的。**

> **交互式动态演示网页（中/英双语，纯本地零依赖）**：  
> 用浏览器打开 [`visualizer.html`](./visualizer.html)，可直观对比 Naive ACI 翻车链、AST 事务级回滚、94% 日志噪声蒸馏与 ErrorRecoveryGuard 三级升级状态机。

---

## 一、对照组 A（Naive ACI）vs 实验组 B（Poka-Yoke ACI + Recovery）

| 工程维度 | 对照组 A：`naive_tools.py`（反面教材） | 实验组 B：`aci_tools.py` + `recovery.py`（防呆+自修） |
| :--- | :--- | :--- |
| **路径模型** | 有状态 `change_dir (cd)`，多轮易漂移幻觉 | 无状态规范相对路径 + `difflib` 拼写纠偏提示 |
| **代码编辑** | 按行号区间 `edit_lines(start, end)`，双 Bug 改完第一处第二处行号漂移 | 内容寻址 `patch_file(old_text, new_text)` 唯一精确匹配 |
| **语法安全** | 无校验直接写盘，缩进/括号写错污染整个工作区 | **AST 事务门禁**：写盘前执行 `ast.parse()`，出错自动 `SYNTAX_ROLLBACK` |
| **测试反馈** | `run_pytest_raw (-vv -s)` 把 90+ 行噪声日志原样塞进上下文 | `distill_pytest_output()` 剥离噪声，压缩 **~94%** 无关字符，返回结构化 JSON |
| **死循环防护** | 无保护，模型盲试直到撞满 `max_turns` | `ErrorRecoveryGuard`：指纹归类 → 模式指引 → 重复 2 次打断死循环 → 连续 5 次熔断 |
| **KV Cache 保护** | 原始噪声撑爆窗口，重算成本飙升 | 干预指令**仅追加在 `tool` 消息尾端**，绝不修改 `system` 前缀，保 KV Cache 命中 |

---

## 二、模块地图

| 文件 | 核心职责 |
| :--- | :--- |
| [`naive_tools.py`](./naive_tools.py) | 对照组 A：刻意复现 `cd`、`edit_lines`、无语法校验与原始噪声测试输出 |
| [`aci_tools.py`](./aci_tools.py) | 实验组 B：无状态规范路径、`ast.parse()` 事务回滚 `patch_file` 与结构化蒸馏 `distill_pytest_output` |
| [`recovery.py`](./recovery.py) | `ErrorRecoveryGuard`：错误指纹归一化、三级升级策略（`pattern_hint` → `loop_break` → `circuit_break`） |
| [`events.py`](./events.py) & [`projections.py`](./projections.py) | 延续 Lab 02 EventStore，新增不可变 `RecoveryInterventionEvent` 与工具噪声压缩率统计 |
| [`harness.py`](./harness.py) | A/B 共用的事件驱动主循环（严格锁定同一 `SHARED_SYSTEM_PROMPT`） |
| [`ab_benchmark.py`](./ab_benchmark.py) | 3 题多目录双 Bug 高噪声考场 A/B 对比调度器 + Anti-Cheat 外置验收器 → `ab_comparison.json` |
| [`tests/test_lab03_core.py`](./tests/test_lab03_core.py) | 零 API Key 离线确定性单测（验证 AST 回滚、>=80% 压缩率、死循环熔断与 Anti-Cheat） |

---

## 三、运行方式与必做对照实验

### 0. 零成本离线验证（先确认所有机制与 94% 噪声压缩率）

```powershell
# 1. 运行 Lab 03 全部离线单元测试（无需 API Key）
uv run pytest -v labs/lab03_aci_recovery/tests/test_lab03_core.py

# 2. 零成本干跑考场基线（验证 3 道双 Bug 题初始 0/3 FAIL，实测日志压缩率 ~94.2%）
uv run python labs/lab03_aci_recovery/ab_benchmark.py --dry-run-baseline
```

### 实验 A：单题 A/B 实战对照（最直观、省 Token）

```powershell
uv run python labs/lab03_aci_recovery/ab_benchmark.py --profile both --task aci_01_pricing_dual_bug
```

对比终端打印的 A/B 表格以及 `traces/lab03_ab/naive/.../trace_readable.md` vs `traces/lab03_ab/poka_yoke/.../trace_readable.md`，重点观察：
* `AvgTurns`、`AvgErr`、`NoiseCut` 和 `AvgTokens` 的真实差距；
* `naive` 组在 `src/pricing/engine.py` 同时修顶部和底部两处 Bug 时是否发生行号错位或上下文膨胀；
* `poka_yoke` 组触发的 `[RECOVERY:...]` 干预记录。

### 实验 B：全套 3 题 A/B 基准对比

```powershell
uv run python labs/lab03_aci_recovery/ab_benchmark.py --profile both
```

查看汇总成绩单 `traces/lab03_ab/ab_comparison.json`。

---

## 四、刻意留下的架构债（将在 Lab 04 & Lab 05 解决）

1. **长程上下文防退化尚未到位**：虽然单次工具输出已压缩 94%，但 15+ 轮长程任务仍会累积历史消息导致 Context Rot（将在 Lab 04 用**非破坏性 `CompactionEvent` + Skills 三层按需加载 + 外部状态笔记**解决）。
2. **`ErrorRecoveryGuard` 目前直接耦合在 `harness.py` 循环里**：将在 Lab 05 抽离为 **Cordis 思想的 100 行 RAII 插件容器（`PluginScope` + 5 大生命周期接缝）**，让主循环彻底回归 ~120 行纯骨架。
