"""
Lab 08 离线端到端核心单元测试（零 API Key，真实 git worktree 执行验证）：
  1. 双通道并行编辑同一文件 100% 隔离 + 主工作区零污染 + 路径越界/非法通道名拦截；
  2. Cordis 空间组合（自动注入 Lab 07 TaskGraphStore）+ 阻塞守卫 + 完成解锁 + RAII 选择性回收（删 active 保 kept）；
  3. 磁盘 index.json 重载恢复 + events.jsonl 审计日志 + 隔离 Git Commit 校验。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from labs.lab05_cordis_plugins.kernel.runtime import AgentKernel
from labs.lab07_taskgraph_bg.plugins import create_task_graph_plugin
from labs.lab07_taskgraph_bg.task_graph import TaskGraphStore
from labs.lab08_worktree_lanes.demo_runner import init_sandbox_git_repo
from labs.lab08_worktree_lanes.worktree_manager import WorktreeLaneManager
from labs.lab08_worktree_lanes.worktree_plugin import create_worktree_lanes_plugin


def test_parallel_worktree_lanes_isolate_same_file_and_keep_main_clean(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    init_sandbox_git_repo(repo)
    mgr = WorktreeLaneManager(repo)

    # 非法名称拦截（防路径穿越与非法 git branch）
    with pytest.raises(ValueError, match="INVALID_LANE_NAME"):
        mgr.create_lane("../escape")

    lane_a = mgr.create_lane("lane-a")
    lane_b = mgr.create_lane("lane-b")

    # 路径越狱拦截
    with pytest.raises(ValueError, match="PATH_ESCAPE_BLOCKED"):
        mgr.write_file_in_lane("lane-a", "../../outside.txt", "pwned")

    # 两个通道同时改写同一份 pricing.py，并各自新建不同未追踪文件
    mgr.write_file_in_lane("lane-a", "pricing.py", "def total_price(x, r=0.1): return x * (1 + r)\n")
    mgr.write_file_in_lane("lane-b", "pricing.py", "def total_price(x, r=0.1): return x * 0.5\n")
    mgr.write_file_in_lane("lane-a", "notes_a.txt", "lane a note\n")

    # 1. 主工作区完全干净，且原始内容未被改动！
    assert mgr.main_repo_status_short() == ""
    assert "BUG: subtracts tax" in (repo / "pricing.py").read_text(encoding="utf-8")
    assert not (repo / "notes_a.txt").exists()

    # 2. 两通道内执行隔离代码得到各自独立结果
    rc_a, out_a = mgr.run_in_lane("lane-a", [sys.executable, "-c", "import pricing; print(round(pricing.total_price(100), 1))"])
    rc_b, out_b = mgr.run_in_lane("lane-b", [sys.executable, "-c", "import pricing; print(round(pricing.total_price(100), 1))"])
    assert rc_a == 0 and out_a == "110.0"
    assert rc_b == 0 and out_b == "50.0"

    # 3. 各自提取的 Diff 互不污染
    diff_a = mgr.extract_diff("lane-a")
    diff_b = mgr.extract_diff("lane-b")
    assert set(diff_a["changed_files"]) == {"pricing.py", "notes_a.txt"}
    assert diff_b["changed_files"] == ["pricing.py"]
    assert "+++ untracked: notes_a.txt" in diff_a["patch"]

    # 4. 清理验证
    mgr.remove_lane("lane-a")
    mgr.remove_lane("lane-b")
    assert len(mgr.git_worktree_list()) == 1
    assert not Path(lane_a.path).exists()
    assert not Path(lane_b.path).exists()


def test_worktree_plugin_integrates_with_lab07_dag_and_raii_selective_cleanup(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    init_sandbox_git_repo(repo)
    store = TaskGraphStore(tmp_path / "task_graph.json")
    store.create_task("T1", "Fix pricing")
    store.create_task("T2", "Try promo")
    store.create_task("T3", "Release", blocked_by=["T1", "T2"])

    mgr = WorktreeLaneManager(repo)
    cleaned_log: list[str] = []

    kernel = AgentKernel()
    kernel.mount("task_graph", create_task_graph_plugin(store))
    kernel.mount("worktree_lanes", create_worktree_lanes_plugin(mgr, raii_cleaned_log=cleaned_log))

    # 1. 上游 T1/T2 未完时，尝试为 T3 开通道被 Lab 07 TASK_BLOCKED 拦截且不建目录！
    out_err, is_err, _ = kernel.dispatch_tool(
        "lane_create", json.dumps({"name": "release-lane", "task_id": "T3"})
    )
    assert is_err and "TASK_BLOCKED" in out_err
    assert "release-lane" not in mgr.lanes

    # 2. 分别开 T1/T2 通道，保留 T1（带提交）并丢弃 T2 -> 自动解锁 T3
    _, err1, _ = kernel.dispatch_tool("lane_create", json.dumps({"name": "fix-t1", "task_id": "T1"}))
    _, err2, _ = kernel.dispatch_tool("lane_create", json.dumps({"name": "exp-t2", "task_id": "T2"}))
    assert not err1 and not err2
    assert store.tasks["T1"].owner == "lane:fix-t1"

    kernel.dispatch_tool(
        "lane_write_file",
        json.dumps({"lane": "fix-t1", "rel_path": "pricing.py", "content": "def total_price(x, r=0.1): return round(x*(1+r), 2)\n"}),
    )
    out_keep, err_k, _ = kernel.dispatch_tool(
        "lane_close",
        json.dumps({
            "lane": "fix-t1",
            "action": "keep",
            "commit_message": "fix: pricing tax formula",
            "summary": "Fixed & committed",
            "complete_bound_task": True,
        }),
    )
    assert not err_k and "status=kept" in out_keep

    out_rm, err_r, _ = kernel.dispatch_tool(
        "lane_close",
        json.dumps({
            "lane": "exp-t2",
            "action": "remove",
            "summary": "Discarded",
            "complete_bound_task": True,
        }),
    )
    assert not err_r and "['T3']" in out_rm
    assert [t.id for t in store.get_ready_tasks()] == ["T3"]

    # 3. 再开一个未收尾的临时通道，调用 dispose_all() 验证 RAII 选择性回收
    _, err3, _ = kernel.dispatch_tool("lane_create", json.dumps({"name": "abandoned-wip"}))
    assert not err3
    assert len(mgr.active_lanes()) == 1

    kernel.dispose_all()
    assert cleaned_log == ["abandoned-wip"]
    assert mgr.active_lanes() == []
    assert kernel.tool_names == []
    assert kernel.service_names == []

    # kept 通道依然保留在磁盘与 git worktree 中；abandoned 通道已彻底清除
    assert Path(mgr.get_lane("fix-t1").path).is_dir()
    assert not Path(mgr.get_lane("abandoned-wip").path).exists()
    assert len(mgr.git_worktree_list()) == 2  # main + kept fix-t1


def test_lane_persistence_commit_and_audit_trail(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    init_sandbox_git_repo(repo)
    mgr = WorktreeLaneManager(repo)

    mgr.create_lane("audit-lane", task_id="T99")
    mgr.write_file_in_lane("audit-lane", "hello.txt", "isolated world\n")
    kept = mgr.keep_lane("audit-lane", summary="Ready for PR", commit_message="feat: add hello.txt")
    assert kept.commit_sha is not None and len(kept.commit_sha) >= 7

    # 确认提交确实在 lane/audit-lane 分支上，而非主分支 main
    main_files = subprocess.run(
        ["git", "ls-tree", "--name-only", "main"],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    lane_files = subprocess.run(
        ["git", "ls-tree", "--name-only", "lane/audit-lane"],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "hello.txt" not in main_files
    assert "hello.txt" in lane_files

    # 重新实例化管理器，验证 index.json & events.jsonl 持久化完整性
    reloaded = WorktreeLaneManager(repo)
    assert reloaded.get_lane("audit-lane").status == "kept"
    assert reloaded.get_lane("audit-lane").commit_sha == kept.commit_sha
    event_names = [e.event for e in reloaded.read_events()]
    assert "lane.created" in event_names
    assert "lane.committed" in event_names
    assert "lane.kept" in event_names
