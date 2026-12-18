# -*- coding: utf-8 -*-
"""
功能注释异步持久化任务队列调度器 (AnnotationQueue)
-----------------------------------------------
1. 顺序派发：串行任务调度控制 (max_workers=1)，保护主机算力与显存资源
2. 持久化与自愈：基于 SQLite 持久化任务元数据，支持服务重启崩溃自愈
3. 状态广播：基于 WebSocket 实时广播队列快照 (排队序号、运行状态)
4. 资源守卫：执行前后主动触发 GPU 显存回收与 CPU 核心保护
"""
from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable, Dict, List, Optional

from ...core.broadcaster import broadcaster
from ...core.serial_queue import BasePausableSerialQueue
from ...core.task_db import release_gpu_memory
from .db import annotation_db
from .engines.phold_worker_client import (
    register_phold_keepalive_predicate,
    release_phold_gpu_worker,
)

logger = logging.getLogger("analysis.annotation.queue")


class AnnotationQueue(BasePausableSerialQueue):
    """功能注释任务队列管理器 (单例)"""

    _instance: Optional["AnnotationQueue"] = None
    _initialized: bool
    broadcast_label = "annotation_queue_broadcast"
    engine_label = "Annotation"
    _broadcast_on_pause_resume = True
    _pause_log_message = "[QUEUE] Queue paused."
    _resume_log_message = "[QUEUE] Queue resumed."

    def __new__(cls) -> "AnnotationQueue":
        if cls._instance is None:
            inst = super(AnnotationQueue, cls).__new__(cls)
            inst._initialized = False
            cls._instance = inst
        return cls._instance

    def __init__(self) -> None:
        if getattr(self, "_initialized", False):
            return
        self._init_base_state()
        self._initialized = True

    def _get_db(self) -> Any:
        return annotation_db

    def _clean_gpu_cache(self) -> None:
        """安全回收 GPU 显存，防止混合计算库显存溢出"""
        self.release_gpu_memory()

    async def start_workers(self, processor_func: Callable[[Dict[str, Any]], Awaitable[None]]) -> None:
        """
        启动队列处理器 (包含服务重启状态自愈)
        :param processor_func: 实际执行注释管线的异步回调
        """
        already_running = (
            self._is_running
            and self._worker_task is not None
            and not self._worker_task.done()
            and self._get_running_loop_or_none() is getattr(self, "_loop", None)
        )
        if not already_running:
            logger.info("[QUEUE] Annotation queue engine initializing...")
        await super().start_workers(processor_func)
        if not already_running:
            logger.info("[QUEUE] Annotation queue engine worker started successfully.")

    async def add_task(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """将新注释任务加入等待队列"""
        task_id = payload.get("task_id")
        accepted, position, is_duplicate = await self._enqueue_payload(payload)
        if not accepted:
            return {"success": False, "error": "Missing or invalid task_id in payload"}
        if is_duplicate:
            logger.info("[QUEUE] Task %s is already queued, ignoring duplicate.", task_id)
            return {"success": True, "task_id": task_id, "status": "queued"}

        logger.info("[QUEUE] Task enqueued: %s, position: #%s", task_id, position)
        return {
            "success": True,
            "task_id": task_id,
            "position": position,
            "status": "queued",
        }

    async def _before_dispatch(self, task_id: str, payload: Dict[str, Any]) -> bool:
        current_task = annotation_db.get_task(task_id)
        if not current_task or current_task.get("status") in ("cancelled", "failed", "completed"):
            logger.info(
                "[QUEUE] Task %s status is %s, skipping execution.",
                task_id,
                current_task.get("status") if current_task else "None",
            )
            return False

        logger.info("[QUEUE] Dispatching annotation task: %s", task_id)
        annotation_db.update_progress(task_id, 5, "正在初始化注释工作区与输入序列...", "running")
        await self._broadcast_status()
        return True

    async def _on_dispatch_cancelled(self, task_id: str) -> None:
        logger.warning("[QUEUE] Task %s was cancelled during execution.", task_id)
        annotation_db.mark_cancelled(task_id)

    async def _on_dispatch_error(self, task_id: str, exc: Exception) -> None:
        logger.error("[QUEUE] Task %s execution failure: %s", task_id, exc, exc_info=True)
        annotation_db.mark_failed(task_id, str(exc))

    async def _after_dispatch(self, task_id: str) -> None:
        logger.info("[QUEUE] Task %s lifecycle finished.", task_id)
        if self.get_queue_size() == 0 or self._paused:
            release_phold_gpu_worker("queue_empty" if self.get_queue_size() == 0 else "queue_paused")

    def is_active_for_gpu_keepalive(self) -> bool:
        """队列存在运行中或等待中任务且未暂停时返回 True，供常驻 GPU Worker 维持心跳保活。"""
        if self._paused:
            return False
        return bool(self._current_task_id) or self.get_queue_size() > 0

    def pause(self) -> None:
        super().pause()
        release_phold_gpu_worker("queue_paused")

    async def stop_workers(self) -> None:
        await super().stop_workers()
        release_phold_gpu_worker("worker_stopped")

    def remove_task_from_queue(self, task_id: str) -> bool:
        """从等待队列或数据库残留排队状态中移除指定任务并通知前端。"""
        removed = self._remove_task_inplace(task_id)
        if not removed:
            db_task = annotation_db.get_task(task_id)
            if db_task and db_task.get("status") in ("queued", "pending") and task_id != self._current_task_id:
                removed = True
        if removed:
            self.mark_cancelled(task_id)
            annotation_db.mark_cancelled(task_id)
            broadcaster.broadcast_sync(
                "annotation_cancelled",
                {"task_id": task_id, "status": "cancelled", "message": "排队中的注释任务已取消"},
            )
            self._schedule_broadcast()
            logger.info("[QUEUE] Task %s removed from waiting queue.", task_id)
            return True
        return False

    def reorder_queue(self, task_ids: List[str]) -> None:
        """根据传入的 task_id 列表对等待队列进行重排"""
        super().reorder_queue(task_ids)
        logger.info("[QUEUE] Waiting queue reordered: %s tasks.", len(self._queue or []))

    def get_queue_snapshot(self) -> Dict[str, Any]:
        """生成标准化队列快照，完整保留既有字段并补齐跨工作台统一字段。"""
        waiting_tasks: List[Dict[str, Any]] = []
        for idx, item in enumerate(self._queue or []):
            tid = item.get("task_id")
            if not tid or not isinstance(tid, str):
                continue
            meta = annotation_db.get_task(tid) or {}
            waiting_tasks.append(
                {
                    "task_id": tid,
                    "task_name": meta.get("task_name") or item.get("task_name") or tid,
                    "sample_type": meta.get("sample_type") or item.get("sample_type", "BACTERIA"),
                    "engine": meta.get("engine") or item.get("engine", "auto"),
                    "status": "queued",
                    "position": idx + 1,
                    "created_at": meta.get("created_at", ""),
                }
            )

        current_info: Optional[Dict[str, Any]] = None
        if self._current_task_id:
            curr_meta = annotation_db.get_task(self._current_task_id) or {}
            current_info = {
                "task_id": self._current_task_id,
                "task_name": curr_meta.get("task_name", self._current_task_id),
                "status": curr_meta.get("status", "running"),
                "progress": curr_meta.get("progress", 0),
                "current_step": curr_meta.get("current_step", ""),
            }

        return self._build_standard_snapshot(
            running_tasks=[current_info] if current_info is not None else [],
            waiting_tasks=waiting_tasks,
            paused=self._paused,
            max_workers=self.max_workers,
            id_key="task_id",
            current_task_id=self._current_task_id,
            extra={
                "is_busy": self._current_task_id is not None or len(waiting_tasks) > 0 or self._paused,
                "is_paused": self._paused,
                "current_task": current_info,
            },
        )

    async def get_queue_status(self) -> Dict[str, Any]:
        """获取当前队列状态快照"""
        return self.get_queue_snapshot()

    async def _broadcast_status(self) -> None:
        """广播最新队列状态快照给前端"""
        try:
            snapshot = self.get_queue_snapshot()
            broadcaster.broadcast_sync("annotation_queue_status", snapshot)
        except Exception as exc:
            logger.debug("[QUEUE] Broadcast queue status error: %s", exc)


# 全局单例
annotation_queue = AnnotationQueue()
register_phold_keepalive_predicate(annotation_queue.is_active_for_gpu_keepalive)
__all__ = ["AnnotationQueue", "annotation_queue", "release_gpu_memory"]
