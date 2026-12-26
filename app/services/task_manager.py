from __future__ import annotations

import asyncio
import threading
import time
import uuid
from typing import Any, Dict, Optional, Tuple


class TaskCancelledError(Exception):
    """后台任务（总结 / 补抓）收到手动取消指令时抛出的受控异常。"""


class TaskManager:
    """
    统一后台任务管理中心（覆盖总结任务与离线补抓任务）：
    - 统一状态存储与查询，避免各模块维护散落的内存字典
    - 按 (kind, group_id) 提供运行中去重与 asyncio.Lock 并发互斥，防止同群重复总结/补抓
    - 统一取消令牌：支持补抓与长群聊 Map-Reduce 总结中途安全停止
    - 已完成任务按最大数量 + TTL 自动淘汰，杜绝长期挂机内存泄漏
    """

    def __init__(self, max_finished_tasks: int = 50, finished_ttl_seconds: int = 3600):
        self.max_finished_tasks = max(5, int(max_finished_tasks))
        self.finished_ttl_seconds = max(60, int(finished_ttl_seconds))
        self._lock = threading.RLock()
        self._tasks: Dict[str, Dict[str, Any]] = {}
        self._cancel_flags: Dict[str, bool] = {}
        self._group_locks: Dict[Tuple[str, str], asyncio.Lock] = {}

    def group_lock(self, kind: str, group_id: str) -> asyncio.Lock:
        """获取按 (任务类型, 群号) 隔离的异步互斥锁，防止并发重复执行。"""
        key = (str(kind), str(group_id))
        with self._lock:
            lock = self._group_locks.get(key)
            if lock is None:
                lock = asyncio.Lock()
                self._group_locks[key] = lock
            return lock

    def create_task(
        self,
        *,
        kind: str,
        group_id: str,
        group_name: str,
        id_prefix: str = "",
        initial_fields: Optional[Dict[str, Any]] = None,
    ) -> str:
        now = int(time.time())
        task_id = f"{id_prefix}{uuid.uuid4().hex[:12]}"
        record: Dict[str, Any] = {
            "task_id": task_id,
            "kind": kind,
            "group_id": str(group_id),
            "group_name": group_name,
            "status": "running",
            "stage": "init",
            "current": 0,
            "total": 1,
            "message": "任务准备中...",
            "result": None,
            "error": None,
            "created_at": now,
            "updated_at": now,
        }
        if initial_fields:
            record.update(initial_fields)
        with self._lock:
            self._evict_finished_locked(now)
            self._tasks[task_id] = record
            self._cancel_flags[task_id] = False
        return task_id

    def publish_snapshot(self, snapshot: Dict[str, Any]) -> None:
        """已持久化的任务沿用原编号，重启后仍可通过统一任务接口查询。"""
        with self._lock:
            self._tasks[snapshot["task_id"]] = dict(snapshot)
            self._evict_finished_locked(int(time.time()))

    def get_task(self, task_id: str, kind: Optional[str] = None) -> Optional[Dict[str, Any]]:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return None
            if kind is not None and task.get("kind") != kind:
                return None
            return task

    def find_running(self, kind: str, group_id: str) -> Optional[Dict[str, Any]]:
        gid = str(group_id)
        with self._lock:
            for task in self._tasks.values():
                if task.get("kind") == kind and task.get("group_id") == gid and task.get("status") == "running":
                    return task
            return None

    def list_tasks(self, kind: Optional[str] = None) -> Dict[str, Dict[str, Any]]:
        with self._lock:
            if kind is None:
                return dict(self._tasks)
            return {tid: t for tid, t in self._tasks.items() if t.get("kind") == kind}

    def update_task(self, task_id: Optional[str], **kwargs: Any) -> None:
        if not task_id:
            return
        now = int(time.time())
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return
            for key, val in kwargs.items():
                if val is not None or key in ("result", "error"):
                    if key in ("result", "error") and val is None:
                        continue
                    task[key] = val
            task["updated_at"] = now
            if task.get("status") in ("done", "partial", "failed", "cancelled"):
                self._cancel_flags.pop(task_id, None)
                self._evict_finished_locked(now)

    def request_cancel(self, task_id: str, cancel_message: Optional[str] = None) -> bool:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return False
            self._cancel_flags[task_id] = True
            if task.get("status") == "running" and cancel_message:
                task["message"] = cancel_message
                task["updated_at"] = int(time.time())
            return True

    def is_cancelled(self, task_id: Optional[str]) -> bool:
        if not task_id:
            return False
        with self._lock:
            return bool(self._cancel_flags.get(task_id, False))

    def clear_cancel(self, task_id: Optional[str]) -> None:
        if not task_id:
            return
        with self._lock:
            self._cancel_flags.pop(task_id, None)

    def _evict_finished_locked(self, now: int) -> None:
        finished = [
            (tid, t)
            for tid, t in self._tasks.items()
            if t.get("status") in ("done", "partial", "failed", "cancelled")
        ]
        if not finished:
            return

        # 1) 淘汰超过 TTL 的已完成任务
        cutoff = now - self.finished_ttl_seconds
        remaining = []
        for tid, t in finished:
            ts = int(t.get("updated_at") or t.get("created_at") or 0)
            if ts < cutoff:
                self._tasks.pop(tid, None)
                self._cancel_flags.pop(tid, None)
            else:
                remaining.append((tid, ts))

        # 2) 若已完成任务仍超出上限，按时间顺序清理最老记录
        overflow = len(remaining) - self.max_finished_tasks
        if overflow > 0:
            remaining.sort(key=lambda item: item[1])
            for tid, _ in remaining[:overflow]:
                self._tasks.pop(tid, None)
                self._cancel_flags.pop(tid, None)
