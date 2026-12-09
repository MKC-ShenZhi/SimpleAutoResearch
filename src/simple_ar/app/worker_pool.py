"""Per-task worker pool for native multi-session concurrency in the desktop workbench.

Enforces strict single-writer non-reentrancy per `task_name` while allowing
distinct research sessions (e.g., remote GPU training + local literature review)
to execute concurrently up to a bounded `max_concurrent` limit.
"""
from __future__ import annotations

import threading
from typing import Any


class SessionWorkerPool:
    """Thread-safe per-task worker registry backed by a shared lock and dict."""

    def __init__(
        self,
        lock: threading.Lock,
        workers: dict[str, tuple[Any, threading.Event]],
        *,
        max_concurrent: int = 4,
    ) -> None:
        self._lock = lock
        self._workers = workers
        self._hosts: dict[str, str] = {}
        self.max_concurrent = max(1, int(max_concurrent))

    def is_live(self, task_name: str) -> bool:
        worker = self._workers.get(task_name)
        return bool(worker and worker[0].is_alive())

    def live_tasks(self) -> list[str]:
        return [name for name, (thread, _) in self._workers.items() if thread.is_alive()]

    def live_count(self) -> int:
        return sum(1 for thread, _ in self._workers.values() if thread.is_alive())

    def ensure_can_mutate(self, task_name: str) -> None:
        """Reject re-entrant mutations on an already-running session."""
        if task_name and self.is_live(task_name):
            raise ValueError(f"会话 {task_name} 正在运行，请先暂停再执行此操作。")

    def ensure_can_dispatch(self, task_name: str) -> None:
        """Ensure this session is not already running and global concurrency cap is respected."""
        if self.is_live(task_name):
            raise ValueError(f"会话 {task_name} 正在运行，不能重复启动。")
        if self.live_count() >= self.max_concurrent:
            raise ValueError(
                f"已达到最大并行会话上限（{self.max_concurrent}），请先等待或暂停一个会话。"
            )

    def register_host(self, task_name: str, host_id: str | None) -> None:
        if host_id:
            self._hosts[task_name] = host_id
        else:
            self._hosts.pop(task_name, None)

    def host_contention_warning(self, host_id: str | None, *, exclude_task: str = "") -> str | None:
        """Advise when another live session is already using the same remote GPU host."""
        if not host_id:
            return None
        sharing = [
            name for name in self.live_tasks()
            if name != exclude_task and self._hosts.get(name) == host_id
        ]
        if not sharing:
            return None
        return f"算力节点 {host_id} 当前已有 {len(sharing)} 个运行中会话，请注意 GPU 显存竞争。"
