"""
Lab 07 · Module 2: 非阻塞后台任务执行器与通知队列（BackgroundTaskManager）

解决真实工程痛点（例如 UE5 UBT 编译、全量自动化测试）：
  - 传统同步执行：模型调用 build 后整个 Agent Loop 傻等 5 分钟，什么也干不了；
  - 异步后台模式（Claude Code Background Tasks）：
      1. bg_run(cmd) 立即拉起独立子进程并返回 job_id（毫秒级非阻塞返回）；
      2. 后台守护线程等待进程退出/超时，将压缩后的退出码与输出摘要推入线程安全的通知队列；
      3. 主循环在下一个工具返回或推理前自动 drain_notifications() 把完成通知回流给模型；
      4. 配合 Lab 05 RAII scope.effect()，退出时 shutdown_all() 强杀全部未结束后台进程，零孤儿！
"""

from __future__ import annotations

import queue
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal


JobStatus = Literal["running", "completed", "failed", "timed_out", "killed"]


@dataclass
class BackgroundJob:
    job_id: str
    label: str
    command: list[str]
    started_at: float
    timeout_sec: float
    status: JobStatus = "running"
    exit_code: int | None = None
    duration_sec: float = 0.0
    output_tail: str = ""
    _proc: subprocess.Popen[str] | None = None


@dataclass(frozen=True)
class BackgroundNotification:
    job_id: str
    label: str
    status: JobStatus
    exit_code: int | None
    duration_sec: float
    output_tail: str

    def format_compact(self) -> str:
        return (
            f"[BG_DONE job={self.job_id} label='{self.label}' "
            f"status={self.status} exit={self.exit_code} time={self.duration_sec:.2f}s]\n"
            f"{self.output_tail}"
        )


class BackgroundTaskManager:
    def __init__(self, workspace_root: Path, max_output_chars: int = 1200) -> None:
        self.workspace_root = workspace_root.resolve()
        self.max_output_chars = max_output_chars
        self._lock = threading.Lock()
        self._jobs: dict[str, BackgroundJob] = {}
        self._counter = 0
        self._notifications: queue.Queue[BackgroundNotification] = queue.Queue()

    def start_job(
        self,
        command: list[str],
        label: str = "bg_job",
        timeout_sec: float = 60.0,
    ) -> BackgroundJob:
        with self._lock:
            self._counter += 1
            job_id = f"bg_{self._counter:02d}"
            proc = subprocess.Popen(
                command,
                cwd=self.workspace_root,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            job = BackgroundJob(
                job_id=job_id,
                label=label,
                command=list(command),
                started_at=time.perf_counter(),
                timeout_sec=timeout_sec,
                _proc=proc,
            )
            self._jobs[job_id] = job

        watcher = threading.Thread(target=self._watch_job, args=(job,), daemon=True)
        watcher.start()
        return job

    def _watch_job(self, job: BackgroundJob) -> None:
        proc = job._proc
        assert proc is not None
        try:
            stdout, _ = proc.communicate(timeout=job.timeout_sec)
            rc = proc.returncode
            status: JobStatus = "completed" if rc == 0 else "failed"
        except subprocess.TimeoutExpired:
            proc.kill()
            stdout, _ = proc.communicate()
            rc = -1
            status = "timed_out"
        except Exception as e:
            stdout = f"Watcher exception: {e}"
            rc = -1
            status = "failed"

        dur = round(time.perf_counter() - job.started_at, 2)
        cleaned = (stdout or "").strip()
        if len(cleaned) > self.max_output_chars:
            cleaned = "... [trimmed]\n" + cleaned[-self.max_output_chars :]

        with self._lock:
            # 若已被 shutdown_all 主动杀掉，保留 killed 状态，不再推送干扰通知
            if job.status == "killed":
                return
            job.status = status
            job.exit_code = rc
            job.duration_sec = dur
            job.output_tail = cleaned or "(no output)"

        self._notifications.put(
            BackgroundNotification(
                job_id=job.job_id,
                label=job.label,
                status=job.status,
                exit_code=job.exit_code,
                duration_sec=job.duration_sec,
                output_tail=job.output_tail,
            )
        )

    def get_job(self, job_id: str) -> BackgroundJob | None:
        with self._lock:
            return self._jobs.get(job_id)

    def list_jobs(self) -> list[BackgroundJob]:
        with self._lock:
            return list(self._jobs.values())

    def wait_for_job(self, job_id: str, wait_timeout: float = 30.0) -> BackgroundJob:
        deadline = time.perf_counter() + wait_timeout
        while time.perf_counter() < deadline:
            job = self.get_job(job_id)
            if job is None:
                raise KeyError(f"Unknown job_id: '{job_id}'")
            if job.status != "running":
                return job
            time.sleep(0.05)
        job = self.get_job(job_id)
        assert job is not None
        return job

    def drain_notifications(self) -> list[BackgroundNotification]:
        drained: list[BackgroundNotification] = []
        while True:
            try:
                drained.append(self._notifications.get_nowait())
            except queue.Empty:
                break
        return drained

    def active_count(self) -> int:
        with self._lock:
            return sum(1 for j in self._jobs.values() if j.status == "running")

    def shutdown_all(self) -> int:
        """RAII 清理：强杀全部仍在运行的后台子进程，返回被终止数量。"""
        killed = 0
        with self._lock:
            jobs = list(self._jobs.values())
            for job in jobs:
                if job.status == "running" and job._proc is not None and job._proc.poll() is None:
                    job.status = "killed"
                    try:
                        job._proc.terminate()
                        job._proc.wait(timeout=1.5)
                    except Exception:
                        job._proc.kill()
                        job._proc.wait(timeout=1.5)
                    killed += 1
        return killed
