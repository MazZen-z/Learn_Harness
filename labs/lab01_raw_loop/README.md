# Lab 01：剥掉所有框架黑盒——裸 HTTP 协议最小 Agent Loop

本章使用裸 `httpx` 直接对接 DeepSeek Chat Completions API，不依赖任何高层 Agent 框架或 SDK 封装，彻底看清协议帧、无状态重放机制与 DeepSeek 生产级不变量。

> **交互式动态演示网页（中/英双语，纯本地零依赖）**：用浏览器打开 [`visualizer.html`](./visualizer.html) 即可单步动画透视整个循环、KV Cache 命中/击穿与报错自修流程。

---

## 一、模块架构

```text
+-------------------------------------------------------------------+
|                           AgentLoop (Tick)                        |
|   驱动状态流转、控制 max_turns / finish_reason、编排调用顺序        |
+---------------+-------------------------------+-------------------+
                |                               |
                v                               v
+-------------------------------+   +-------------------------------+
|       DeepSeekTransport       |   |         ToolRegistry          |
|  裸 HTTP POST DeepSeek API     |   |  分离 Schema(声明)与Handler    |
|  透传原始 Wire 报文与 Usage    |   |  沙箱路径校验 + 统一异常兜底   |
+---------------+---------------+   +-------------------------------+
                |
                v
+-------------------------------+
|          WireTracer           |
|  无损落盘每轮 Request/Response |
|  打印 Cache Hit & 耗时遥测     |
+-------------------------------+
```

---

## 二、必须吃透的 4 个底层不变量

1. **无状态全量重放 + `tool_calls` 强配对**
   * LLM 服务端完全无状态，每轮都要发送完整 `messages[]` + `tools[]`。
   * 模型不会执行本地工具，它只是在 `finish_reason == "tool_calls"` 时输出调用意图。
   * 若 `assistant` 消息包含 `tool_calls: [id_1, id_2]`，后续必须紧跟一一对应的 `role: "tool"` 消息，缺一即触发 HTTP 400。
2. **Error-as-Observation（异常边界隔离）**
   * `tool_call.function.arguments` 是概率模型生成的原始字符串，可能出现非法 JSON、缺失参数或路径越界。
   * Harness 绝不能让工具层异常崩掉主循环，必须将其转为清晰报错字符串作为 `role: "tool"` 返回，驱动模型在下一 Tick 自我修正。
3. **DeepSeek Prefix KV Cache（前缀稳定性铁律）**
   * DeepSeek 自动从第 0 个 Token 起匹配磁盘前缀缓存（见响应 `usage.prompt_cache_hit_tokens`），命中部分费用降低约一个数量级。
   * **绝对禁止**每轮修改 `system` Prompt（如拼时间戳/步数）或重排 `tools[]` 顺序，否则整段前缀缓存瞬间击穿。
4. **Thinking Mode 的 `reasoning_content` 回传陷阱**
   * 切到 `deepseek-reasoner` 做多轮工具调用时，服务端返回的 `assistant` 消息会携带 `reasoning_content`。
   * 同一任务的工具闭环内必须原样带回该字段，否则 DeepSeek API 直接报 `400 Bad Request`。

---

## 三、运行方式

确保已在仓库根目录配置好 `.env` 并执行过 `uv sync`：

```powershell
# 默认运行（检查当前仓库结构）
uv run python labs/lab01_raw_loop/main.py

# 指定目标目录和任务
uv run python labs/lab01_raw_loop/main.py --workspace . --goal "读取 pyproject.toml 和 README.md，总结项目依赖与章节规划。"
```

每次运行都会在仓库根目录生成原始抓包文件 `traces/lab01_wire.jsonl`（每行是一轮完整的 `request` + `response` JSON）。

---

## 四、必做的 3 个对照实验

### 实验 A：验证 Prefix KV Cache 命中与击穿
1. 正常执行一次 `uv run python labs/lab01_raw_loop/main.py`，观察终端中从 Turn 2 开始 `hit=` 的增长。
2. 加上内置对照开关重跑一次（它会在每轮往 `system` 末尾拼 `turn=N` 故意破坏前缀）：
   ```powershell
   uv run python labs/lab01_raw_loop/main.py --demo-break-cache
   ```
   对比两次的 `hit` 与 `miss` 数值变化。

### 实验 B：对比 `deepseek-chat` 与 `deepseek-reasoner` 的协议帧
```powershell
uv run python labs/lab01_raw_loop/main.py --model deepseek-reasoner
```
打开 `traces/lab01_wire.jsonl`，观察 Turn 1 Response 与 Turn 2 Request 中 `reasoning_content` 的完整流转。  
可顺手尝试传入 `--demo-drop-reasoning`，亲眼观察丢弃 `reasoning_content` 后触发的 HTTP 400 报错。

### 实验 C：观察 Error-as-Observation 的自修闭环
```powershell
uv run python labs/lab01_raw_loop/main.py --goal "请读取 src/does_not_exist.py；如果文件不存在，请先列目录找到实际存在的 Python 入口文件并读取它。"
```
查看 `traces/lab01_wire.jsonl` 中工具返回 `ERROR: File not found` 后，模型如何在下一轮自动切到 `list_dir` 完成纠偏。

---

## 五、刻意留下的架构债（将在 Lab 02 解决）

1. **状态耦合在易变内存 `messages[]` 中**：无法无损回放、断点续传或做非破坏性历史压缩。
2. **缺少客观评测器（Eval / Verifier）**：无法用确定性指标量化每一次改动的效果与成本变化。
3. **主循环无插件接缝**：护栏、输出裁剪、上下文装配尚未解耦。
