"""
Lab 08 · Module 1: 生产级 Git Worktree 隔离执行通道管理器（WorktreeLaneManager）

C++ / UE / 版本控制工程类比：
  相当于为每个并行任务分配一个独立的 Perforce Workspace / 本地轻量化 Branch Checkout：
  - 共享同一个底层 .git 对象库（近乎零磁盘冗余、毫秒级创建）；
  - 每个 Lane 拥有完全独立的工作目录（.worktrees/<lane>/）与分支（lane/<lane>）；
  - 两个并发任务同时修改同一份文件（例如 calculator.py）彼此 100% 物理隔离，主工作区保持干净；
  - 将 .worktrees/ 写入 .git/info/exclude（不污染受版本控制的 .gitignore）；
  - 全生命周期双落盘：状态快照 .worktrees/index.json + 追加式审计日志 .worktrees/events.jsonl；
  - 区分 ephemeral active 通道与 promoted kept 通道：RAII 卸载时只回收未保留的临时通道，绝不误删已保留成果！
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


LaneStatus = Literal["active", "kept", "removed"]
LANE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class WorktreeLane(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    branch: str
    path: str
    base_ref: str = "HEAD"
    task_id: str | None = None
    status: LaneStatus = "active"
    created_at: str
    closed_at: str | None = None
    commit_sha: str | None = None
    summary: str = ""


class LaneRegistry(BaseModel):
    lanes: dict[str, WorktreeLane] = Field(default_factory=dict)


class LaneEvent(BaseModel):
    model_config = ConfigDict(frozen=True)

    ts: str
    event: str
    lane: str
    task_id: str | None = None
    detail: dict[str, Any] = Field(default_factory=dict)


class WorktreeLaneManager:
    def __init__(self, repo_root: Path, worktrees_dir: Path | None = None) -> None:
        self.repo_root = self._resolve_git_toplevel(repo_root)
        self.worktrees_dir = (worktrees_dir or (self.repo_root / ".worktrees")).resolve()
        self.worktrees_dir.mkdir(parents=True, exist_ok=True)
        self.index_path = self.worktrees_dir / "index.json"
        self.events_path = self.worktrees_dir / "events.jsonl"

        self._ensure_git_local_exclude()
        self._lanes: dict[str, WorktreeLane] = {}
        if self.index_path.is_file():
            self._load_index()
        else:
            self._save_index()

    # -------------------------------------------------------------------------
    # Git 底层命令封装
    # -------------------------------------------------------------------------
    def _run_git(
        self,
        args: list[str],
        cwd: Path | None = None,
        check: bool = True,
        timeout_sec: float = 30.0,
    ) -> subprocess.CompletedProcess[str]:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(cwd or self.repo_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
        )
        if check and proc.returncode != 0:
            err = (proc.stderr or proc.stdout).strip()
            raise RuntimeError(f"git {' '.join(args)} failed (rc={proc.returncode}): {err}")
        return proc

    def _resolve_git_toplevel(self, candidate: Path) -> Path:
        res = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=str(candidate.resolve()),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15.0,
        )
        if res.returncode != 0:
            raise ValueError(f"Not a valid Git repository: {candidate} ({res.stderr.strip()})")
        return Path(res.stdout.strip()).resolve()

    def _ensure_git_local_exclude(self) -> None:
        """把 .worktrees/ 写入本地 .git/info/exclude，保证主工作区 git status 100% 干净且不脏改 .gitignore。"""
        try:
            rel = self.worktrees_dir.relative_to(self.repo_root)
        except ValueError:
            return  # worktrees_dir 在仓库外部，无需 ignore
        entry = rel.as_posix().rstrip("/") + "/"
        common_dir_raw = self._run_git(["rev-parse", "--git-common-dir"]).stdout.strip()
        common_dir = Path(common_dir_raw)
        if not common_dir.is_absolute():
            common_dir = (self.repo_root / common_dir).resolve()
        exclude_file = common_dir / "info" / "exclude"
        exclude_file.parent.mkdir(parents=True, exist_ok=True)
        existing = exclude_file.read_text(encoding="utf-8") if exclude_file.is_file() else ""
        lines = [ln.strip() for ln in existing.splitlines()]
        if entry not in lines:
            prefix = "" if (not existing or existing.endswith("\n")) else "\n"
            exclude_file.write_text(f"{existing}{prefix}{entry}\n", encoding="utf-8")

    # -------------------------------------------------------------------------
    # 状态索引与审计日志持久化
    # -------------------------------------------------------------------------
    def _load_index(self) -> None:
        reg = LaneRegistry.model_validate_json(self.index_path.read_text(encoding="utf-8"))
        self._lanes = dict(reg.lanes)

    def _save_index(self) -> None:
        reg = LaneRegistry(lanes=self._lanes)
        self.index_path.write_text(reg.model_dump_json(indent=2), encoding="utf-8")

    def _log_event(
        self,
        event: str,
        lane: str,
        task_id: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        ev = LaneEvent(
            ts=_utc_now(),
            event=event,
            lane=lane,
            task_id=task_id,
            detail=detail or {},
        )
        with self.events_path.open("a", encoding="utf-8") as f:
            f.write(ev.model_dump_json() + "\n")

    def read_events(self) -> list[LaneEvent]:
        if not self.events_path.is_file():
            return []
        return [
            LaneEvent.model_validate_json(line)
            for line in self.events_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    # -------------------------------------------------------------------------
    # 校验与查询
    # -------------------------------------------------------------------------
    @staticmethod
    def validate_lane_name(name: str) -> str:
        clean = name.strip()
        if not LANE_NAME_RE.match(clean) or ".." in clean:
            raise ValueError(
                f"INVALID_LANE_NAME: '{name}' must match {LANE_NAME_RE.pattern} and contain no '..'"
            )
        return clean

    @property
    def lanes(self) -> dict[str, WorktreeLane]:
        return dict(self._lanes)

    def get_lane(self, name: str) -> WorktreeLane:
        if name not in self._lanes:
            raise KeyError(f"Unknown lane: '{name}'")
        return self._lanes[name]

    def active_lanes(self) -> list[WorktreeLane]:
        return [ln for ln in self._lanes.values() if ln.status == "active"]

    def _require_open_lane(self, name: str) -> tuple[WorktreeLane, Path]:
        lane = self.get_lane(name)
        if lane.status == "removed":
            raise ValueError(f"LANE_REMOVED: lane '{name}' has already been removed")
        lane_path = Path(lane.path).resolve()
        if not lane_path.is_dir():
            raise FileNotFoundError(f"Worktree directory missing on disk: {lane_path}")
        return lane, lane_path

    def _jail_path(self, lane_path: Path, rel_path: str) -> Path:
        target = (lane_path / rel_path).resolve()
        if not target.is_relative_to(lane_path):
            raise ValueError(f"PATH_ESCAPE_BLOCKED: '{rel_path}' escapes worktree '{lane_path.name}'")
        return target

    # -------------------------------------------------------------------------
    # 核心生命周期：Create / I/O / Exec / Diff / Commit / Keep / Remove / RAII
    # -------------------------------------------------------------------------
    def create_lane(
        self,
        name: str,
        task_id: str | None = None,
        base_ref: str = "HEAD",
    ) -> WorktreeLane:
        clean = self.validate_lane_name(name)
        existing = self._lanes.get(clean)
        if existing is not None and existing.status != "removed":
            raise ValueError(f"LANE_EXISTS: lane '{clean}' already exists with status='{existing.status}'")

        lane_dir = (self.worktrees_dir / clean).resolve()
        branch = f"lane/{clean}"
        if lane_dir.exists():
            raise ValueError(f"Worktree path already exists on disk: {lane_dir}")

        self._run_git(["worktree", "add", "-b", branch, str(lane_dir), base_ref])
        lane = WorktreeLane(
            name=clean,
            branch=branch,
            path=str(lane_dir),
            base_ref=base_ref,
            task_id=task_id,
            status="active",
            created_at=_utc_now(),
        )
        self._lanes[clean] = lane
        self._save_index()
        self._log_event(
            "lane.created",
            lane=clean,
            task_id=task_id,
            detail={"branch": branch, "base_ref": base_ref, "path": str(lane_dir)},
        )
        return lane

    def write_file_in_lane(self, name: str, rel_path: str, content: str) -> Path:
        _, lane_path = self._require_open_lane(name)
        target = self._jail_path(lane_path, rel_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return target

    def read_file_in_lane(self, name: str, rel_path: str) -> str:
        _, lane_path = self._require_open_lane(name)
        target = self._jail_path(lane_path, rel_path)
        if not target.is_file():
            raise FileNotFoundError(f"File not found in lane '{name}': {rel_path}")
        return target.read_text(encoding="utf-8")

    def run_in_lane(
        self,
        name: str,
        command: list[str],
        timeout_sec: float = 30.0,
        max_output_chars: int = 1600,
    ) -> tuple[int, str]:
        lane, lane_path = self._require_open_lane(name)
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        try:
            proc = subprocess.run(
                command,
                cwd=str(lane_path),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_sec,
            )
            rc = proc.returncode
            combined = ((proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")).strip()
        except subprocess.TimeoutExpired:
            rc = -1
            combined = f"TIMEOUT after {timeout_sec}s"

        if len(combined) > max_output_chars:
            combined = "... [trimmed]\n" + combined[-max_output_chars:]
        output = combined or "(no output)"
        self._log_event(
            "lane.exec",
            lane=lane.name,
            task_id=lane.task_id,
            detail={"cmd": command[0] if command else "", "rc": rc},
        )
        return rc, output

    def extract_diff(self, name: str, max_patch_chars: int = 3000) -> dict[str, Any]:
        """提取该 Lane 独立变更（包含工作区未暂存、已暂存、相对 base_ref 的提交与未追踪文件）。"""
        lane, lane_path = self._require_open_lane(name)
        status_short = self._run_git(["status", "--short"], cwd=lane_path).stdout.strip()
        diff_stat = self._run_git(["diff", "--stat", lane.base_ref], cwd=lane_path).stdout.strip()
        patch = self._run_git(["diff", lane.base_ref], cwd=lane_path).stdout.strip()
        untracked_raw = self._run_git(
            ["ls-files", "--others", "--exclude-standard"], cwd=lane_path
        ).stdout.strip()
        untracked = [u for u in untracked_raw.splitlines() if u.strip()]

        if untracked:
            previews: list[str] = []
            for rel in untracked:
                content = (lane_path / rel).read_text(encoding="utf-8", errors="replace")
                snippet = content[:400] + ("..." if len(content) > 400 else "")
                previews.append(f"+++ untracked: {rel}\n{snippet}")
            extra = "\n\n".join(previews)
            patch = f"{patch}\n\n{extra}".strip() if patch else extra

        if len(patch) > max_patch_chars:
            patch = patch[:max_patch_chars] + "\n... [patch trimmed]"

        changed_files: list[str] = []
        name_only = self._run_git(["diff", "--name-only", lane.base_ref], cwd=lane_path).stdout.strip()
        for f in name_only.splitlines():
            if f.strip() and f.strip() not in changed_files:
                changed_files.append(f.strip())
        for u in untracked:
            if u not in changed_files:
                changed_files.append(u)

        self._log_event(
            "lane.diff",
            lane=lane.name,
            task_id=lane.task_id,
            detail={"changed_files": changed_files},
        )
        return {
            "lane": lane.name,
            "branch": lane.branch,
            "base_ref": lane.base_ref,
            "status_short": status_short,
            "diff_stat": diff_stat,
            "changed_files": changed_files,
            "is_dirty": bool(status_short),
            "patch": patch or "(no changes vs base_ref)",
        }

    def commit_lane(self, name: str, message: str) -> str | None:
        """在指定 Lane 内创建隔离 Git 提交（不影响主分支），返回短 SHA；若无变更返回 None。"""
        lane, lane_path = self._require_open_lane(name)
        self._run_git(["add", "-A"], cwd=lane_path)
        check_staged = self._run_git(["diff", "--cached", "--quiet"], cwd=lane_path, check=False)
        if check_staged.returncode == 0:
            return lane.commit_sha
        self._run_git(
            [
                "-c", "user.name=Harness Lane",
                "-c", "user.email=lane@learn-harness.local",
                "commit", "-m", message,
            ],
            cwd=lane_path,
        )
        sha = self._run_git(["rev-parse", "--short", "HEAD"], cwd=lane_path).stdout.strip()
        updated = lane.model_copy(update={"commit_sha": sha})
        self._lanes[lane.name] = updated
        self._save_index()
        self._log_event("lane.committed", lane=lane.name, task_id=lane.task_id, detail={"sha": sha})
        return sha

    def keep_lane(self, name: str, summary: str = "", commit_message: str | None = None) -> WorktreeLane:
        """将 Lane 晋级为 kept（保留分支与工作目录供人工 Review / PR，免受 RAII 自动回收）。"""
        lane, _ = self._require_open_lane(name)
        sha = lane.commit_sha
        if commit_message:
            sha = self.commit_lane(name, commit_message)
            lane = self.get_lane(name)
        updated = lane.model_copy(
            update={
                "status": "kept",
                "closed_at": _utc_now(),
                "commit_sha": sha,
                "summary": summary.strip(),
            }
        )
        self._lanes[name] = updated
        self._save_index()
        self._log_event(
            "lane.kept",
            lane=name,
            task_id=lane.task_id,
            detail={"branch": lane.branch, "commit_sha": sha, "summary": updated.summary},
        )
        return updated

    def remove_lane(
        self,
        name: str,
        delete_branch: bool = True,
        force: bool = True,
        summary: str = "",
    ) -> WorktreeLane:
        """彻底回收 Worktree 目录、清理 git worktree 元数据，并按需删除临时分支。"""
        lane = self.get_lane(name)
        if lane.status == "removed":
            return lane
        lane_path = Path(lane.path).resolve()

        if lane_path.exists():
            rm_args = ["worktree", "remove"]
            if force:
                rm_args.append("--force")
            rm_args.append(str(lane_path))
            res = self._run_git(rm_args, check=False)
            if res.returncode != 0 and lane_path.exists():
                shutil.rmtree(lane_path, ignore_errors=True)
        self._run_git(["worktree", "prune"], check=False)

        if delete_branch:
            self._run_git(["branch", "-D", lane.branch], check=False)

        updated = lane.model_copy(
            update={
                "status": "removed",
                "closed_at": _utc_now(),
                "summary": summary.strip() or lane.summary,
            }
        )
        self._lanes[name] = updated
        self._save_index()
        self._log_event(
            "lane.removed",
            lane=name,
            task_id=lane.task_id,
            detail={"branch_deleted": delete_branch, "summary": updated.summary},
        )
        return updated

    def cleanup_active_lanes(self) -> list[str]:
        """RAII 选择性回收：自动销毁未晋级的 active 临时通道，同时完整保留所有 kept 成果通道！"""
        cleaned: list[str] = []
        for lane in list(self.active_lanes()):
            self.remove_lane(
                lane.name,
                delete_branch=True,
                force=True,
                summary="Auto-cleaned by RAII scope teardown",
            )
            cleaned.append(lane.name)
        if cleaned:
            self._log_event("lane.raii_cleanup", lane="*", detail={"cleaned": cleaned})
        return cleaned

    def git_worktree_list(self) -> list[str]:
        """返回 git 视角下的真实 worktree 路径列表（用于断言无幽灵残留）。"""
        out = self._run_git(["worktree", "list", "--porcelain"]).stdout
        paths: list[str] = []
        for line in out.splitlines():
            if line.startswith("worktree "):
                paths.append(line.split(" ", 1)[1].strip())
        return paths

    def main_repo_status_short(self) -> str:
        return self._run_git(["status", "--short"], cwd=self.repo_root).stdout.strip()

    def render_table(self) -> str:
        if not self._lanes:
            return "(No worktree lanes registered)"
        lines = ["# Git Worktree Execution Lanes"]
        for lane in self._lanes.values():
            tid = f"task={lane.task_id}" if lane.task_id else "task=-"
            sha = f" sha={lane.commit_sha}" if lane.commit_sha else ""
            note = f" — {lane.summary}" if lane.summary else ""
            lines.append(
                f"- [{lane.status.upper():<7}] {lane.name} (branch={lane.branch}, {tid}{sha}){note}"
            )
        return "\n".join(lines)
