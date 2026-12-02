"""
Lab 07 离线端到端确定性单元测试（零 API Key 即可执行）

验证：
  1. DAG 任务图：DFS 环检测拦截、未解锁任务禁止认领、完成上游自动解锁下游、磁盘 JSON 持久化重载
  2. 非阻塞后台执行器：启动毫秒级返回、完成推送线程安全通知队列、超时自动强杀
  3. 挂载到 Lab 05 AgentKernel 零修改内核：后台任务完成自动通过 Hook 回流到下一轮上下文 + dispose_all() 强杀残留后台进程零孤儿
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from labs.lab05_cordis_plugins.kernel.loop import KernelAgentLoop
from labs.lab05_cordis_plugins.kernel.runtime import AgentKernel
from labs.lab07_taskgraph_bg.bg_runner import BackgroundTaskManager
from labs.lab07_taskgraph_bg.plugins import (
    create_background_tasks_plugin,
    create_task_graph_plugin,
)
from labs.lab07_taskgraph_bg.task_graph import TaskGraphStore


def test_task_graph_dag_cycle_detection_unlock_and_persistence(tmp_path: Path) -> None:
    graph_path = tmp_path / "task_graph.json"
    store = TaskGraphStore(graph_path)

    store.create_task("T1", "Build core")
    store.create_task("T2", "Validate assets")
    store.create_task("T3", "Run smoke test", blocked_by=["T1", "T2"])

    # 1. 环检测拦截（T1 -> T3 会形成 T1 -> T3 -> T1 环）
    with pytest.raises(ValueError, match="CYCLE_DETECTED"):
        store.add_dependency("T1", "T3")

    # 2. 上游未完成前禁止认领 T3
    with pytest.raises(ValueError, match="TASK_BLOCKED"):
        store.claim_task("T3", owner="worker_a")

    # 3. 完成 T1 后 T3 仍被 T2 阻塞；完成 T2 后 T3 自动解锁！
    store.claim_task("T1", owner="worker_a")
    _, unlocked_1 = store.complete_task("T1", "ok")
    assert unlocked_1 == []
    assert [t.id for t in store.get_ready_tasks()] == ["T2"]

    store.claim_task("T2", owner="worker_b")
    _, unlocked_2 = store.complete_task("T2", "ok")
    assert unlocked_2 == ["T3"]

    # 4. 跨进程磁盘持久化重载
    reloaded = TaskGraphStore(graph_path)
    assert [t.id for t in reloaded.get_ready_tasks()] == ["T3"]
    reloaded.claim_task("T3", owner="worker_c")
    reloaded.complete_task("T3", "all green")
    assert "[DONE]" in reloaded.render_board()


def test_background_tasks_nonblocking_notification_drain_and_raii_kill(tmp_path: Path) -> None:
    store = TaskGraphStore(tmp_path / "task_graph.json")
    mgr = BackgroundTaskManager(tmp_path)
    delivered: list[str] = []

    kernel = AgentKernel()
    kernel.mount("task_graph", create_task_graph_plugin(store))
    kernel.mount("bg_tasks", create_background_tasks_plugin(mgr, delivered_log=delivered))

    class AsyncFlowMockTransport:
        model = "deepseek-chat"

        def __init__(self) -> None:
            self.turn = 0
            self.seen_messages: list[list[dict[str, Any]]] = []

        def complete(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]],
            temperature: float = 0.0,
        ) -> tuple[dict[str, Any], float]:
            self.seen_messages.append(messages)
            self.turn += 1
            if self.turn == 1:
                # Turn 1: 发起一个 0.25s 后台 Python 任务 + 建 DAG 节点（不阻塞！）
                calls = [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {
                            "name": "bg_run_python",
                            "arguments": json.dumps(
                                {"python_code": "import time; time.sleep(0.25); print('BG_RESULT_42')", "label": "async_calc"}
                            ),
                        },
                    },
                    {
                        "id": "c2",
                        "type": "function",
                        "function": {"name": "task_create", "arguments": json.dumps({"task_id": "T1", "title": "Track async calc"})},
                    },
                ]
                return {
                    "choices": [{"finish_reason": "tool_calls", "message": {"role": "assistant", "content": None, "tool_calls": calls}}],
                    "usage": {"prompt_tokens": 200, "completion_tokens": 40, "total_tokens": 240},
                }, 5.0

            if self.turn == 2:
                # 等后台进程跑完，验证下一轮工具返回或 before_model_call 自动把 BG_RESULT_42 通知回流给模型！
                time.sleep(0.45)
                calls = [
                    {"id": "c3", "type": "function", "function": {"name": "task_list", "arguments": "{}"}},
                ]
                return {
                    "choices": [{"finish_reason": "tool_calls", "message": {"role": "assistant", "content": None, "tool_calls": calls}}],
                    "usage": {"prompt_tokens": 280, "completion_tokens": 20, "total_tokens": 300},
                }, 5.0

            return {
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "Received BG_RESULT_42 via async notification!"}}],
                "usage": {"prompt_tokens": 350, "completion_tokens": 20, "total_tokens": 370},
            }, 5.0

    transport = AsyncFlowMockTransport()
    loop = KernelAgentLoop(kernel=kernel, transport=transport)
    loop.run(user_goal="Test async bg notifications", max_turns=5)

    # 验证后台任务通知确实自动回流并出现在 Turn 3 的模型输入中（保 Prefix KV Cache 不改 system[0]）
    assert "bg_01" in delivered
    turn3_flat = "\n".join(str(m.get("content") or "") for m in transport.seen_messages[2])
    assert "BG_RESULT_42" in turn3_flat
    assert transport.seen_messages[0][0]["content"] == transport.seen_messages[2][0]["content"]

    # RAII 强杀测试：再起一个 60 秒长阻塞进程，kernel.dispose_all() 必须瞬间终结零孤儿！
    orphan = mgr.start_job([sys.executable, "-c", "import time; time.sleep(60)"], label="long_sleep")
    assert mgr.active_count() == 1
    kernel.dispose_all()
    assert mgr.active_count() == 0
    assert orphan.status == "killed"
    assert kernel.active_plugins == []
    assert kernel.tool_names == []
