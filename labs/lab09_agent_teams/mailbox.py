"""
Lab 09 · Module 1: 持久化追加式 JSONL 邮箱协议与条件变量唤醒总线（JsonlMailboxStore）

C++ / 系统工程类比：
  - 每个 Agent 拥有独立的只追加磁盘队列：`.team/inbox/<agent_id>.jsonl`（绝不截断删除，100% 可回溯审计）；
  - `.team/cursors.json` 记录每个收件人的已读游标（last_read_seq），实现跨进程重启安全的 Exactly-Once 消费；
  - 内置 `threading.Condition` 唤醒总线：空闲 Teammate 调用 `wait_for_wakeup(agent_id, timeout)` 挂起休眠（0 CPU 空转、0 Token 浪费），
    一旦有新邮件投递或 DAG 解锁广播，立即唤醒对应线程投入工作！
"""

from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


MessageType = Literal[
    "message",
    "task_ready",
    "review_request",
    "review_verdict",
    "shutdown_request",
    "shutdown_response",
]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class MailboxMessage(BaseModel):
    model_config = ConfigDict(frozen=True)

    seq: int
    msg_id: str
    ts: str
    sender: str
    recipient: str
    msg_type: MessageType
    payload: dict[str, Any] = Field(default_factory=dict)
    correlation_id: str | None = None


class JsonlMailboxStore:
    def __init__(self, team_dir: Path) -> None:
        self.team_dir = team_dir.resolve()
        self.inbox_dir = self.team_dir / "inbox"
        self.inbox_dir.mkdir(parents=True, exist_ok=True)
        self.cursors_path = self.team_dir / "cursors.json"

        self._lock = threading.RLock()
        self._wake_cond = threading.Condition(self._lock)
        self._wake_epoch: int = 0
        self._cursors: dict[str, int] = {}
        self._seq_counters: dict[str, int] = {}

        self._load_state()

    def _inbox_path(self, agent_id: str) -> Path:
        safe = "".join(ch if (ch.isalnum() or ch in "-_") else "_" for ch in agent_id.strip())
        if not safe:
            raise ValueError("agent_id cannot be empty")
        return self.inbox_dir / f"{safe}.jsonl"

    def _load_state(self) -> None:
        if self.cursors_path.is_file():
            raw = json.loads(self.cursors_path.read_text(encoding="utf-8"))
            self._cursors = {str(k): int(v) for k, v in raw.items()}
        else:
            self._save_cursors()

        # 扫描已有 inbox 文件恢复每个收件人的最大 seq，支持进程崩溃重连
        for path in self.inbox_dir.glob("*.jsonl"):
            agent_id = path.stem
            last_seq = 0
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    msg = MailboxMessage.model_validate_json(line)
                    last_seq = max(last_seq, msg.seq)
            self._seq_counters[agent_id] = last_seq

    def _save_cursors(self) -> None:
        self.cursors_path.write_text(
            json.dumps(self._cursors, indent=2, sort_keys=True),
            encoding="utf-8",
        )

    def send(
        self,
        sender: str,
        recipient: str,
        msg_type: MessageType = "message",
        payload: dict[str, Any] | None = None,
        correlation_id: str | None = None,
    ) -> MailboxMessage:
        with self._wake_cond:
            next_seq = self._seq_counters.get(recipient, 0) + 1
            self._seq_counters[recipient] = next_seq
            msg = MailboxMessage(
                seq=next_seq,
                msg_id=f"msg_{uuid.uuid4().hex[:8]}",
                ts=_utc_now(),
                sender=sender,
                recipient=recipient,
                msg_type=msg_type,
                payload=payload or {},
                correlation_id=correlation_id,
            )
            path = self._inbox_path(recipient)
            with path.open("a", encoding="utf-8") as f:
                f.write(msg.model_dump_json() + "\n")
            self._wake_epoch += 1
            self._wake_cond.notify_all()
            return msg

    def broadcast(
        self,
        sender: str,
        recipients: list[str],
        msg_type: MessageType,
        payload: dict[str, Any] | None = None,
    ) -> list[MailboxMessage]:
        sent: list[MailboxMessage] = []
        with self._wake_cond:
            for r in recipients:
                if r != sender:
                    sent.append(self.send(sender, r, msg_type=msg_type, payload=payload))
        return sent

    def read_all(self, agent_id: str) -> list[MailboxMessage]:
        """无副作用只读全量审计历史（不推进游标）。"""
        with self._lock:
            path = self._inbox_path(agent_id)
            if not path.is_file():
                return []
            return [
                MailboxMessage.model_validate_json(line)
                for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]

    def unread_count(self, agent_id: str) -> int:
        with self._lock:
            last_seq = self._seq_counters.get(agent_id, 0)
            cursor = self._cursors.get(agent_id, 0)
            return max(0, last_seq - cursor)

    def drain_unread(self, agent_id: str) -> list[MailboxMessage]:
        """原子读取并推进游标（Exactly-Once 投递，同时保留磁盘 JSONL 全量审计）。"""
        with self._lock:
            cursor = self._cursors.get(agent_id, 0)
            all_msgs = self.read_all(agent_id)
            unread = [m for m in all_msgs if m.seq > cursor]
            if unread:
                self._cursors[agent_id] = unread[-1].seq
                self._save_cursors()
            return unread

    def wake_all(self) -> None:
        """显式广播唤醒所有处于 IDLE 的休眠线程（例如 DAG 新解锁任务时）。"""
        with self._wake_cond:
            self._wake_epoch += 1
            self._wake_cond.notify_all()

    def current_epoch(self) -> int:
        with self._lock:
            return self._wake_epoch

    def wait_for_wakeup(self, observed_epoch: int, timeout_sec: float = 0.25) -> bool:
        """若自 observed_epoch 以来尚无新事件，阻塞休眠直至 notify_all 或超时。"""
        with self._wake_cond:
            if self._wake_epoch != observed_epoch:
                return True
            self._wake_cond.wait(timeout=timeout_sec)
            return self._wake_epoch != observed_epoch

    def total_message_count(self) -> int:
        with self._lock:
            return sum(self._seq_counters.values())
