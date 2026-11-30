# -*- coding: utf-8 -*-
"""
泛基因组比较分析异步任务调度队列引擎 (PanGenomicsQueue)
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from ...core.broadcaster import broadcaster
from ...core.serial_queue import BaseAsyncTaskQueue
from ...core.task_db import release_gpu_memory
from .db import PanGenomicsDB, pan_genomics_db

logger = logging.getLogger("analysis.pan_genomics.queue")


class PanGenomicsQueue(BaseAsyncTaskQueue):
    """泛基因组比较分析串行调度任务队列。"""

    queue_event_name = "pan_genomics_queue_update"
    error_event_name = "pan_genomics_error"
    bg_task_label = "pan_genomics_queue_snapshot"
    engine_label = "PanGenomics"
    cancel_queued_message = "排队中的泛基因组分析任务已取消"
    cancel_running_step = "正在请求中止当前泛基因组分析..."
    cancel_running_message = "已发送中止请求，将在当前步骤安全退出"
    not_found_message = "任务不在队列中或已结束"
    _reset_state_on_start = False

    def __init__(self, max_workers: int = 1, db: Optional[PanGenomicsDB] = None) -> None:
        super().__init__(max_workers=max_workers, db=db if db is not None else pan_genomics_db)
        self._logger = logger

    def _build_task_meta(self, task_id: str, position: Optional[int] = None) -> Dict[str, Any]:
        meta = (self.db.get_task(task_id) if self.db is not None else None) or {}
        item: Dict[str, Any] = {
            "task_id": task_id,
            "task_name": meta.get("task_name") or task_id,
            "sample_count": int(meta.get("sample_count") or 0),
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
            self.db.update_progress(task_id, 2, "正在初始化泛基因组计算引擎...", status="running")
        await broadcaster.broadcast(
            "pan_genomics_progress",
            {
                "task_id": task_id,
                "progress": 2,
                "message": "正在初始化泛基因组计算引擎...",
                "status": "running",
            },
        )
        await self._broadcast_snapshot()


pan_genomics_queue = PanGenomicsQueue(max_workers=1)
__all__ = ["PanGenomicsQueue", "pan_genomics_queue", "release_gpu_memory"]
