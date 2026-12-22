# -*- coding: utf-8 -*-
"""
PersistentAssemblyQueue - 基因组组装持久化串行任务队列
"""
from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable, Dict, List, Optional

from ...core.serial_queue import BasePausableSerialQueue
from ...core.task_db import release_gpu_memory
from ...core.broadcaster import broadcaster
from ...core.assembly_db import assembly_db

logger = logging.getLogger("Assembly.Queue")


class PersistentAssemblyQueue(BasePausableSerialQueue):
    """
    PersistentAssemblyQueue - 持久化串行任务队列
    -------------------------------------------
    1. 严格串行：同一时间只有一个 Worker (max_workers=1)
    2. 持久化：任务状态实时同步至 SQLite，支持崩溃重启后自愈
    3. 异步驱动：基于 BasePausableSerialQueue 实现轻量级调度
    4. 可暂停/恢复：pause() / resume() 控制新任务派发
    """

    _instance: Optional["PersistentAssemblyQueue"] = None
    broadcast_label = "assembly_queue_broadcast"
    engine_label = "Assembly"
    _broadcast_on_pause_resume = True
    _pause_log_message = "[Queue] 队列已暂停，新任务将等待恢复后再派发。"
    _resume_log_message = "[Queue] 队列已恢复，继续派发任务。"

    def __new__(cls) -> "PersistentAssemblyQueue":
        if cls._instance is None:
            inst = super(PersistentAssemblyQueue, cls).__new__(cls)
            inst._init_base_state()
            inst._queue = None
            cls._instance = inst
        return cls._instance

    def _get_db(self) -> Any:
        return assembly_db

    async def start_workers(self, processor_func: Callable[[Dict[str, Any]], Awaitable[None]]) -> None:
        """
        启动队列处理器 (启动自愈)
        :param processor_func: 实际执行流水线的函数
        """
        already_running = (
            self._is_running
            and self._worker_task is not None
            and not self._worker_task.done()
            and self._get_running_loop_or_none() is getattr(self, "_loop", None)
        )
        if not already_running:
            logger.info("[Queue] 串行持久化队列引擎启动中...")
        await super().start_workers(processor_func)
        if not already_running:
            logger.info("[Queue] 任务队列已重置：之前的未完结任务已设为'已中止'，请在历史记录中按需重跑。")

    async def add_task(self, payload: Dict[str, Any]) -> None:
        """入队新任务"""
        task_id = payload.get("task_id")
        accepted, _pos, is_duplicate = await self._enqueue_payload(payload)
        if not accepted:
            return
        if is_duplicate:
            logger.info("[Queue] 任务 %s 已经在队列中，忽略重复请求。", task_id)
            return
        logger.info("[Queue] 任务已追加至队列: %s", task_id)

    async def _before_dispatch(self, task_id: str, payload: Dict[str, Any]) -> bool:
        current_task = assembly_db.get_task(task_id)
        if not current_task or current_task.get("status") == "aborted":
            logger.info("[Queue] 任务 %s 已取消或不存在，跳过。", task_id)
            return False

        logger.info("[Queue] 正在派发任务: %s", task_id)
        assembly_db.update_task_progress(task_id, "QUEUED", 0, "running")
        await self._broadcast_status()
        return True

    async def _on_dispatch_error(self, task_id: str, exc: Exception) -> None:
        logger.error("[Queue] 任务派发崩溃: %s, 错误: %s", task_id, exc)

    async def _after_dispatch(self, task_id: str) -> None:
        logger.info("[Queue] 任务生命周期结束: %s", task_id)

    def remove_task_from_queue(self, task_id: str) -> bool:
        """从等待队列（含 DB 孤儿排队态）中移除指定任务并通知前端。"""
        removed = self._remove_task_inplace(task_id)
        if not removed and isinstance(task_id, str) and task_id:
            db_task = assembly_db.get_task(task_id)
            if (
                db_task
                and db_task.get("status") in ("pending", "queued")
                and task_id != self._current_task_id
            ):
                removed = True
        if removed:
            self.mark_cancelled(task_id)
            # 同步更新数据库状态为 aborted 以防前端闪烁
            assembly_db.update_task_progress(task_id, "ABORTED", 0, "aborted")
            self._schedule_broadcast()
            return True
        return False

    def get_queue_snapshot(self) -> Dict[str, Any]:
        """基于内存队列权威顺序与数据库元数据生成统一队列快照（供 REST API 与 WS 共用）。"""
        db_tasks = {t["id"]: t for t in assembly_db.get_incomplete_tasks()}

        running_item: Optional[Dict[str, Any]] = None
        active_current_id: Optional[str] = self._current_task_id
        if self._current_task_id:
            meta = db_tasks.get(self._current_task_id) or assembly_db.get_task(self._current_task_id) or {}
            db_status = str(meta.get("status") or "").strip().lower()
            if db_status in ("completed", "failed", "aborted", "cancelled"):
                # 终态落库早于 _worker_loop finally 清空 current_task_id，快照阶段直接剔除防闪回
                active_current_id = None
            else:
                running_item = {
                    "id": self._current_task_id,
                    "name": meta.get("name", self._current_task_id),
                    "status": "running",
                    "position": 0,
                    "tech": meta.get("tech"),
                    "sample_type": meta.get("sample_type"),
                    "progress": meta.get("progress", 0.0),
                    "last_step": meta.get("last_step", ""),
                }

        waiting_items: List[Dict[str, Any]] = []
        for idx, payload in enumerate(self._queue or [], start=1):
            tid = payload.get("task_id")
            if not isinstance(tid, str) or not tid or tid == self._current_task_id:
                continue
            meta = db_tasks.get(tid) or assembly_db.get_task(tid) or {}
            waiting_items.append(
                {
                    "id": tid,
                    "name": meta.get("name") or payload.get("name") or tid,
                    "status": "queued",
                    "position": idx,
                    "tech": meta.get("tech") or payload.get("tech"),
                    "sample_type": meta.get("sample_type") or payload.get("sample_type"),
                    "progress": meta.get("progress", 0.0),
                    "last_step": meta.get("last_step", ""),
                }
            )

        queue_list: List[Dict[str, Any]] = []
        if running_item is not None:
            queue_list.append(running_item)
        queue_list.extend(waiting_items)

        return self._build_standard_snapshot(
            running_tasks=[running_item] if running_item is not None else [],
            waiting_tasks=waiting_items,
            paused=self._paused,
            max_workers=self.max_workers,
            id_key="id",
            current_task_id=active_current_id,
            extra={
                "queue": queue_list,
                "running_task": running_item,
                "paused": self._paused,
                "is_busy": active_current_id is not None or len(waiting_items) > 0 or self._paused,
            },
        )

    async def _broadcast_status(self) -> None:
        """同步并广播当前队列状态快照"""
        try:
            await broadcaster.broadcast("assembly_queue_status", self.get_queue_snapshot())
        except Exception as exc:
            logger.error("广播队列状态失败: %s", exc)

    async def get_queue_status(self) -> List[Dict[str, Any]]:
        """获取当前队列状态快照 (供历史兼容调用)"""
        try:
            snap = self.get_queue_snapshot()
            return list(snap.get("queue", []))
        except Exception as exc:
            logger.error("获取队列状态失败: %s", exc)
            return []


# 全局单例
persistent_queue = PersistentAssemblyQueue()
__all__ = ["PersistentAssemblyQueue", "persistent_queue", "release_gpu_memory"]
