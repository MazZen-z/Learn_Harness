# Lab 05：150 行轻量 RAII 插件微内核 —— 吃透 Cordis 论文的灵魂

读完前四章，你会发现随着 Guardrail、输出裁剪、报错恢复、Skills、Telemetry 不断叠加，主循环 `harness.py` 已经开始膨胀耦合。  
本章直接把 **DeepSeek Harness (`dsh`)** 背后的核心论文 **Cordis**（*A Programming Paradigm for Spatiotemporal Composability*）以及 `UE_DSH_RSI_Engineering_Spec.md` 的分层插件架构，提炼成 C++ 系统工程师一眼就透的极薄微内核。

> **交互式动态演示网页（中/英双语，纯本地零依赖）**：  
> 用浏览器打开 [`visualizer.html`](./visualizer.html)，可实时查看 **RAII LIFO 析构栈**、**5 大接缝流水线**、**上游服务卸载级联清理** 以及 **Kernel 归零防泄漏监控器**。

---

## 一、Cordis 论文核心概念 ↔ C++ 系统工程精确映射

| Cordis 论文 / `dsh` 概念 | C++ / 引擎工程等价物 | 本章对应实现 |
| :--- | :--- | :--- |
| **No Privileged Kernel** | 极薄引擎内核，所有业务能力皆 Module/Plugin | [`kernel/loop.py`](./kernel/loop.py)（零业务 `import` 与 `if/else`） |
| **Temporal Composability (Revertible Effects)** | **C++ RAII / Scope Guard（LIFO 逆序析构）** | [`PluginScope.dispose()`](./kernel/runtime.py)（先子后父、严格 LIFO 撤销全部工具/Hook/服务） |
| **Strong Exception Safety** | 构造函数抛异常时局部成员自动析构回滚 | `AgentKernel.mount()` 挂载中途失败自动 `scope.dispose()`，零残留 |
| **Spatial Composability (Reactive Coeffects)** | 服务定位器 + 依赖图级联析构（杜绝悬垂指针） | `scope.provide()` / `scope.inject()`；上游服务下线自动级联卸载下游消费者 |
| **5 Standard Seams** | 引擎固定生命周期钩子（`PreTick` / `PostTick` 等） | `before_model_call` / `before_tool_call` / `after_tool_call` / `on_tool_error` / `on_event_committed` |
| **Layered Patches** (`base.patch` + `genome.patch`) | 分层配置覆盖栈 | [`demo_runner.py`](./demo_runner.py) 的 `assemble_layered_kernel()` |

---

## 二、目录结构（严格隔离不可变内核 vs 可变异插件）

```text
labs/lab05_cordis_plugins/
├── kernel/                        # [IMMUTABLE KERNEL] 零业务逻辑
│   ├── runtime.py                 # AgentKernel + PluginScope (RAII LIFO + Service 级联) + 5大接缝
│   ├── events.py                  # 不可变 EventStore（落盘即广播 Seam 5）
│   └── loop.py                    # 彻底瘦身的纯骨架主循环（只发 5 个 Hook，不认识任何业务插件）
├── plugins/                       # [MUTABLE PLUGINS] 一切业务皆可逆插件
│   ├── fs_sandbox_plugin.py       # Service Provider (workspace_service) + 风险分级文件工具
│   ├── guardrails_hitl_plugin.py  # Service Consumer + Seam 2: 拦截 high_risk (如 delete_file)
│   ├── output_trimmer_plugin.py   # Seam 3: 头尾保留裁剪超大工具输出
│   ├── error_recovery_plugin.py   # Seam 3+4: 抽离自 Lab 03 的可插拔死循环打断与熔断
│   ├── skills_context_plugin.py   # Seam 1 (仅 turn==0 保 KV Cache) + load_skill 工具
│   └── telemetry_plugin.py        # Seam 5: 独立投影指标并落盘 trace_readable.md (对应 dsh-trace-exporter)
├── demo_runner.py                 # 分层装配器 + 离线生命周期压测 CLI
└── tests/test_lab05_core.py       # 零 API Key 离线单测
```

---

## 三、运行方式与 3 个必做实验

### 实验 A：零成本生命周期演示（RAII LIFO + 空间级联 + 20 轮热插拔零泄漏）

```powershell
# 1. 运行 Lab 05 离线单元测试（验证 LIFO 顺序、异常回滚、空间级联与 5 大接缝端到端联动）
uv run pytest -v labs/lab05_cordis_plugins/tests/test_lab05_core.py

# 2. 终端直观看上游 fs_sandbox 卸载如何自动级联清理下游 guardrails_hitl + 20 轮零泄漏压测
uv run python labs/lab05_cordis_plugins/demo_runner.py --demo-lifecycle
```

### 实验 B：实跑 5 大接缝联动（亲眼看 HITL 护栏拦住 `delete_file` 保护磁盘！）

```powershell
# 默认严格无头模式：允许读/写，自动拒绝 high_risk 的 delete_file
uv run python labs/lab05_cordis_plugins/demo_runner.py
```
观察 `traces/lab05_plugins/trace_readable.md`：模型企图调用 `delete_file("README.md")` 时被 `guardrails_hitl` 在 Seam 2 精准拦下，磁盘文件毫发无损，同时 `output_trimmer` 与 `telemetry` 各自无耦合生效。

### 实验 C：不改内核 1 行代码，通过 CLI 动态热切换插件行为

```powershell
# 切换成交互式人工审批 HITL（终端弹出 [y/N] 确认）
uv run python labs/lab05_cordis_plugins/demo_runner.py --interactive-hitl

# 禁用输出裁剪插件，对比 trace 中的输出长度变化
uv run python labs/lab05_cordis_plugins/demo_runner.py --disable-plugin output_trimmer
```

---

## 四、此刻回头再读 Cordis 论文与 UE RSI 规范

亲手跑通 Lab 05 后，再回头翻看 **Cordis 论文** 和 `UE_DSH_RSI_Engineering_Spec.md` 第 3 节，一切抽象术语都会立刻落地：
* 你刚写的 `PluginScope._disposers` 就是 Cordis 的 **Revertible Effects**；
* 你刚写的 `_revoke_service()` 级联清理就是 Cordis 空间依赖图的核心安全保证；
* 你的 `kernel/` vs `plugins/` 隔离边界，正是 UE RSI 规范里 **`dsh-kernel/`（锁死） vs `studio-genome/`（唯一变异区）** 能够安全做自动进化的架构前提！

下一章也是最后一章 **Lab 06**：对接开放工具协议 **MCP（Model Context Protocol）**、把高噪音子任务隔离给 **Sub-agent**，并用 **多轮去噪评测（K=3）** 完成整个 Harness 底层学习闭环！
