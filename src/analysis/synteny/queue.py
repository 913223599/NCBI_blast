# -*- coding: utf-8 -*-
"""
基因组共线性分析异步任务调度队列引擎 (SyntenyQueue)。
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from ...core.broadcaster import broadcaster
from ...core.serial_queue import BaseAsyncTaskQueue
from .aligner import active_process_registry
from .db import SyntenyDB, synteny_db

logger = logging.getLogger("analysis.synteny.queue")


class SyntenyQueue(BaseAsyncTaskQueue):
    """共线性分析串行调度任务队列，支持取消排队、中止运行中子进程与挂起/恢复。"""

    queue_event_name = "synteny_queue_update"
    error_event_name = "synteny_error"
    bg_task_label = "synteny_queue_snapshot"
    engine_label = "Synteny"
    cancel_queued_message = "排队中的共线性分析任务已取消"
    cancel_running_step = "正在请求中止当前共线性分析..."
    cancel_running_message = "已发送中止请求并终止比对进程"
    not_found_message = "任务不在队列中或已结束"
    _reset_state_on_start = False

    def __init__(self, max_workers: int = 1, db: Optional[SyntenyDB] = None) -> None:
        super().__init__(max_workers=max_workers, db=db if db is not None else synteny_db)
        self._logger = logger

    def _build_task_meta(self, task_id: str, position: Optional[int] = None) -> Dict[str, Any]:
        meta = (self.db.get_task(task_id) if self.db is not None else None) or {}
        item: Dict[str, Any] = {
            "task_id": task_id,
            "task_name": meta.get("task_name") or task_id,
            "genome_count": int(meta.get("genome_count") or 0),
            "status": meta.get("status") or ("queued" if position is not None else "running"),
            "progress": meta.get("progress", 0),
            "current_step": meta.get("current_step") or "",
            "created_at": meta.get("created_at") or "",
        }
        if position is not None:
            item["position"] = position
        return item

    async def _on_task_started(self, task_id: str) -> None:
        if self.db is not None:
            self.db.update_progress(task_id, 2, "正在初始化共线性比对引擎...", status="running")
        await broadcaster.broadcast(
            "synteny_progress",
            {
                "task_id": task_id,
                "progress": 2,
                "message": "正在初始化共线性比对引擎...",
                "status": "running",
            },
        )
        await self._broadcast_snapshot()

    async def cancel_task(self, task_id: str) -> Dict[str, Any]:
        res = await super().cancel_task(task_id)
        active_process_registry.terminate_task(task_id)
        return res


synteny_queue = SyntenyQueue(max_workers=1)
__all__ = ["SyntenyQueue", "synteny_queue"]
