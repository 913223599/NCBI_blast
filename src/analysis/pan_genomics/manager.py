# -*- coding: utf-8 -*-
"""
泛基因组与多样本比较分析单例管理器 (PanGenomicsManager)

职责：
1. 管理泛基因组分析异步排队、非阻塞执行与同步兼容等待 (submit_task / run_and_wait)
2. 维护有界 LRU 结果内存缓存 (OrderedDict)，缓存未命中时自动从 DB 与磁盘 result.json 回读反序列化
3. 协同 SQLite 持久化层与 WebSocket 实时进度/完成/异常广播
4. 安全取消与任务清理（DB + 物理结果目录）
"""
from __future__ import annotations

import asyncio
import json
import logging
import shutil
import threading
import uuid
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from starlette.concurrency import run_in_threadpool

from ...core.broadcaster import broadcaster
from .db import PanGenomicsDB, pan_genomics_db
from .engine import PanGenomicsEngine
from .queue import PanGenomicsQueue, pan_genomics_queue
from .types import PanGenomicsResult, PanGenomicsRunRequest

logger = logging.getLogger("analysis.pan_genomics.manager")

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CACHE_MAX_SIZE = 16


class PanGenomicsManager:
    """泛基因组比较分析全生命周期管理器。"""

    def __init__(
        self,
        root_dir: Optional[Path] = None,
        db: Optional[PanGenomicsDB] = None,
        queue: Optional[PanGenomicsQueue] = None,
        cache_max_size: int = DEFAULT_CACHE_MAX_SIZE,
    ) -> None:
        self.root_dir = Path(root_dir).resolve() if root_dir is not None else PROJECT_ROOT
        self.results_dir = self.root_dir / "results" / "pan_genomics"
        self.results_dir.mkdir(parents=True, exist_ok=True)
        self.db: PanGenomicsDB = db if db is not None else pan_genomics_db
        self.queue: PanGenomicsQueue = queue if queue is not None else pan_genomics_queue
        self.queue.set_executor(self.execute_pipeline_task)

        self._cache_max_size = max(1, int(cache_max_size))
        self._cache_lock = threading.Lock()
        self._results_cache: OrderedDict[str, PanGenomicsResult] = OrderedDict()
        self._waiters: Dict[str, asyncio.Future[PanGenomicsResult]] = {}

    async def initialize_queue_worker(self) -> None:
        """初始化启动泛基因组队列工作协程。"""
        await self.queue.start()

    def _cache_get(self, task_id: str) -> Optional[PanGenomicsResult]:
        with self._cache_lock:
            item = self._results_cache.get(task_id)
            if item is not None:
                self._results_cache.move_to_end(task_id)
            return item

    def _cache_put(self, task_id: str, result: PanGenomicsResult) -> None:
        with self._cache_lock:
            if task_id in self._results_cache:
                self._results_cache.move_to_end(task_id)
            self._results_cache[task_id] = result
            while len(self._results_cache) > self._cache_max_size:
                self._results_cache.popitem(last=False)

    def _cache_remove(self, task_id: str) -> None:
        with self._cache_lock:
            self._results_cache.pop(task_id, None)

    def _resolve_result_file(self, task_id: str, db_task: Optional[Dict[str, Any]] = None) -> Optional[Path]:
        candidates: List[Path] = []
        if db_task:
            raw_path = str(db_task.get("result_path") or "").strip()
            if raw_path:
                p = Path(raw_path)
                if p.is_absolute():
                    candidates.append(p)
                else:
                    candidates.append((self.root_dir / p).resolve())
                    candidates.append(p.resolve())
        candidates.append(self.results_dir / task_id / "result.json")

        for cand in candidates:
            if cand.is_file():
                return cand
        return None

    @staticmethod
    def _build_default_task_name(samples: List[Any]) -> str:
        def _short_name(raw: Any) -> str:
            text = str(getattr(raw, "sample_name", "") or getattr(raw, "sample_id", "") or "").strip()
            return f"{text[:22]}..." if len(text) > 22 else text

        names = [n for n in (_short_name(s) for s in samples[:2]) if n]
        count = len(samples)
        if count == 2 and len(names) == 2:
            return f"{names[0]} vs {names[1]}"
        if count >= 3 and len(names) >= 2:
            return f"{names[0]}、{names[1]} 等 {count} 株"
        return f"泛基因组分析_{count}株"

    async def _enqueue_internal(
        self,
        req: PanGenomicsRunRequest,
        *,
        task_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if len(req.samples) < 2:
            raise ValueError("泛基因组分析至少需要选择 2 个样本")

        resolved_task_id = task_id or f"pan_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        task_name = (req.task_name or "").strip() or self._build_default_task_name(req.samples)

        self.db.create_task(
            task_id=resolved_task_id,
            task_name=task_name,
            sample_count=len(req.samples),
            params=req.model_dump(),
            status="queued",
        )
        enqueue_info = await self.queue.enqueue(
            resolved_task_id,
            req,
            {"task_name": task_name},
        )
        is_busy_now = bool(enqueue_info.get("is_busy", False)) or self.queue.is_paused
        return {
            "success": True,
            "task_id": resolved_task_id,
            "task_name": task_name,
            "status": "queued",
            "queue_position": int(enqueue_info.get("queue_position", 1)),
            "is_busy": is_busy_now,
            "is_paused": self.queue.is_paused,
            "running_count": int(enqueue_info.get("running_count", 0)),
            "queued_count": int(enqueue_info.get("queued_count", 1)),
            "message": "泛基因组分析任务已加入调度队列",
        }

    async def submit_task(self, req: PanGenomicsRunRequest) -> Dict[str, Any]:
        """异步提交泛基因组分析任务至调度队列并立即返回 task_id 与排队位次。"""
        return await self._enqueue_internal(req)

    async def run_and_wait(self, req: PanGenomicsRunRequest) -> PanGenomicsResult:
        """
        将泛基因组分析入队并在线程池执行完成后返回结果，
        既不阻塞 FastAPI 事件循环，又保持对同步调用方的完整向后兼容。
        """
        if len(req.samples) < 2:
            raise ValueError("泛基因组分析至少需要选择 2 个样本")

        loop = asyncio.get_running_loop()
        task_id = f"pan_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        fut: asyncio.Future[PanGenomicsResult] = loop.create_future()
        self._waiters[task_id] = fut
        try:
            await self._enqueue_internal(req, task_id=task_id)
            return await fut
        finally:
            self._waiters.pop(task_id, None)

    async def execute_pipeline_task(
        self,
        task_id: str,
        req: PanGenomicsRunRequest,
        context: Dict[str, Any],
    ) -> None:
        """由 PanGenomicsQueue 调度执行的实际计算管线。"""
        loop = asyncio.get_running_loop()

        def _progress_callback(pct: int, msg: str) -> None:
            self.db.update_progress(task_id, pct, msg, status="running")
            try:
                asyncio.run_coroutine_threadsafe(
                    broadcaster.broadcast(
                        "pan_genomics_progress",
                        {
                            "task_id": task_id,
                            "progress": pct,
                            "message": msg,
                            "status": "running",
                        },
                    ),
                    loop,
                )
            except Exception as exc:
                logger.debug("泛基因组进度事件异步调度失败 (%s): %s", task_id, exc)

        def _is_cancelled() -> bool:
            return self.queue.is_cancelled(task_id)

        def _run_blocking() -> PanGenomicsResult:
            engine = PanGenomicsEngine(root_dir=self.root_dir)
            return engine.run_analysis(
                req,
                task_id=task_id,
                progress_callback=_progress_callback,
                is_cancelled=_is_cancelled,
            )

        try:
            result = await run_in_threadpool(_run_blocking)
            result_file = self.results_dir / task_id / "result.json"
            if not result_file.is_file():
                result_file.parent.mkdir(parents=True, exist_ok=True)
                result_file.write_text(
                    json.dumps(result.model_dump(), ensure_ascii=False),
                    encoding="utf-8",
                )

            try:
                rel_result = str(result_file.relative_to(self.root_dir)).replace("\\", "/")
            except ValueError:
                rel_result = str(result_file)

            summary_dict = result.summary.model_dump()
            files_dict = {"result_json": rel_result}
            self.db.mark_completed(
                task_id=task_id,
                summary=summary_dict,
                files=files_dict,
                result_path=rel_result,
            )
            self._cache_put(task_id, result)

            await broadcaster.broadcast(
                "pan_genomics_progress",
                {
                    "task_id": task_id,
                    "progress": 100,
                    "message": "泛基因组比较分析已完成",
                    "status": "completed",
                },
            )
            await broadcaster.broadcast(
                "pan_genomics_completed",
                {
                    "task_id": task_id,
                    "summary": summary_dict,
                },
            )

            waiter = self._waiters.pop(task_id, None)
            if waiter is not None and not waiter.done():
                waiter.set_result(result)

        except InterruptedError as cancel_exc:
            self.db.mark_cancelled(task_id)
            await broadcaster.broadcast(
                "pan_genomics_error",
                {
                    "task_id": task_id,
                    "error": str(cancel_exc),
                    "status": "cancelled",
                },
            )
            waiter = self._waiters.pop(task_id, None)
            if waiter is not None and not waiter.done():
                waiter.set_exception(cancel_exc)

        except Exception as exc:
            logger.exception("泛基因组分析任务执行失败 (%s): %s", task_id, exc)
            self.db.mark_failed(task_id, str(exc))
            await broadcaster.broadcast(
                "pan_genomics_error",
                {
                    "task_id": task_id,
                    "error": str(exc),
                    "status": "failed",
                },
            )
            waiter = self._waiters.pop(task_id, None)
            if waiter is not None and not waiter.done():
                waiter.set_exception(exc)

    def get_result(self, task_id: str) -> Optional[PanGenomicsResult]:
        """获取分析结果：优先命中 LRU 内存缓存，未命中则从 DB 与磁盘 result.json 回读反序列化。"""
        cached = self._cache_get(task_id)
        if cached is not None:
            return cached

        db_task = self.db.get_task(task_id)
        result_file = self._resolve_result_file(task_id, db_task=db_task)
        if result_file is None:
            return None

        try:
            raw_text = result_file.read_text(encoding="utf-8")
            payload = json.loads(raw_text)
            result = PanGenomicsResult.model_validate(payload)
            self._cache_put(task_id, result)
            return result
        except Exception as exc:
            logger.error("读取或反序列化泛基因组结果失败 (%s): %s", task_id, exc)
            return None

    def get_task_status(self, task_id: str) -> Optional[Dict[str, Any]]:
        """获取指定任务的持久化状态及实时排队位次。"""
        task = self.db.get_task(task_id)
        if not task:
            return None
        if task.get("status") == "queued":
            if task_id in self.queue.queued_ids:
                task["queue_position"] = self.queue.queued_ids.index(task_id) + 1
            else:
                task["queue_position"] = 1
        return task

    def list_history(self, limit: int = 200) -> List[Dict[str, Any]]:
        """列出泛基因组历史分析任务。"""
        tasks = self.db.list_tasks(limit=limit)
        queued_ids = list(self.queue.queued_ids)
        for item in tasks:
            if item.get("status") == "queued":
                tid = item.get("task_id")
                item["queue_position"] = (queued_ids.index(tid) + 1) if tid in queued_ids else 1
        return tasks

    def get_queue_status(self) -> Dict[str, Any]:
        """获取当前队列运行与排队快照。"""
        return self.queue.get_queue_snapshot()

    async def cancel_task(self, task_id: str) -> Dict[str, Any]:
        """取消排队中或正在运行的泛基因组分析任务。"""
        res = await self.queue.cancel_task(task_id)
        if res.get("status") == "cancelled":
            waiter = self._waiters.pop(task_id, None)
            if waiter is not None and not waiter.done():
                waiter.set_exception(InterruptedError("泛基因组分析任务已取消"))
        return res

    def rename_task(self, task_id: str, task_name: str) -> Optional[Dict[str, Any]]:
        """校验并重命名指定泛基因组分析任务，返回最新任务状态或 None。"""
        cleaned = (task_name or "").strip()
        if not cleaned:
            raise ValueError("分析名称不能为空")
        if len(cleaned) > 120:
            raise ValueError("分析名称不能超过 120 个字符")
        if not self.db.rename_task(task_id, cleaned):
            return None
        return self.get_task_status(task_id)

    def delete_task(self, task_id: str) -> bool:
        """同步取消任务并彻底删除数据库记录与物理结果目录。"""
        existed = False
        if self._cache_get(task_id) is not None:
            existed = True
        self._cache_remove(task_id)

        self.queue.remove_from_waiting(task_id)
        if task_id in self.queue.running_ids:
            self.queue.cancelled_ids.add(task_id)

        waiter = self._waiters.pop(task_id, None)
        if waiter is not None and not waiter.done():
            waiter.set_exception(InterruptedError("泛基因组分析任务已删除"))

        db_task = self.db.get_task(task_id)
        if db_task is not None:
            existed = True
            self.db.delete_task(task_id)

        task_dir = self.results_dir / task_id
        if task_dir.exists() and task_dir.is_dir():
            existed = True
            shutil.rmtree(task_dir, ignore_errors=True)

        return existed


_manager_instance: Optional[PanGenomicsManager] = None
_manager_lock = threading.Lock()


def get_pan_genomics_manager() -> PanGenomicsManager:
    global _manager_instance
    with _manager_lock:
        if _manager_instance is None:
            _manager_instance = PanGenomicsManager()
        return _manager_instance


__all__ = ["PanGenomicsManager", "get_pan_genomics_manager"]
