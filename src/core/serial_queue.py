# -*- coding: utf-8 -*-
"""
共享异步串行任务队列基座 (UnifiedTaskQueueBase / BaseAsyncTaskQueue / BasePausableSerialQueue)

职责：
1. 抽取全仓后台耗资源任务队列的公共调度内核（严格单 worker 串行、事件循环切换自愈、
   启动 DB 自愈重置、优雅取消/异常隔离、原地重排与移除、暂停/恢复门控、GPU 显存回收与标准化快照）；
2. 保持在 src/core 底层，严禁反向依赖 src/backend、src/analysis 或 src/utils。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable, Coroutine, Dict, List, Optional, Set, Tuple

from .async_tasks import spawn_tracked_task
from .broadcaster import broadcaster
from .task_db import release_gpu_memory


class UnifiedTaskQueueBase:
    """
    全仓任务队列共享内核基座。
    收口日志安全获取、事件循环检测与切换自愈、中断任务 DB 自愈、
    跟踪式后台调度、GPU 显存回收与标准化队列快照构建能力。
    """

    queue_event_name: str = ""
    error_event_name: str = ""
    bg_task_label: str = "queue_snapshot"
    broadcast_label: str = "serial_queue_broadcast"
    engine_label: str = "TaskQueue"
    max_workers: int = 1

    @property
    def _logger(self) -> logging.Logger:
        logger_obj = getattr(self, "__queue_logger", None)
        if logger_obj is None:
            logger_obj = logging.getLogger(type(self).__module__)
            setattr(self, "__queue_logger", logger_obj)
        return logger_obj

    @_logger.setter
    def _logger(self, value: logging.Logger) -> None:
        setattr(self, "__queue_logger", value)

    def _ensure_bg_tasks(self) -> Set[asyncio.Task[Any]]:
        bg_tasks: Optional[Set[asyncio.Task[Any]]] = getattr(self, "_bg_tasks", None)
        if bg_tasks is None:
            bg_tasks = set()
            setattr(self, "_bg_tasks", bg_tasks)
        return bg_tasks

    @staticmethod
    def _get_running_loop_or_none() -> Optional[asyncio.AbstractEventLoop]:
        try:
            return asyncio.get_running_loop()
        except RuntimeError:
            return None

    def _detect_loop_switch(self) -> Tuple[asyncio.AbstractEventLoop, bool]:
        loop = asyncio.get_running_loop()
        prev_loop: Optional[asyncio.AbstractEventLoop] = getattr(self, "_loop", None)
        switched = prev_loop is not None and prev_loop is not loop
        setattr(self, "_loop", loop)
        return loop, switched

    def _schedule_coro(
        self,
        coro_factory: Callable[[], Coroutine[Any, Any, Any]],
        *,
        label: str = "",
    ) -> Optional[asyncio.Task[Any]]:
        """仅在存在运行中事件循环时构造协程并托管执行，避免未 await 警告。"""
        loop = self._get_running_loop_or_none()
        if loop is None:
            self._logger.debug("%s: 无运行中事件循环，跳过后台协程调度", label or self.engine_label)
            return None
        bg_tasks = self._ensure_bg_tasks()
        return spawn_tracked_task(
            coro_factory(),
            bg_tasks,
            label=label or self.broadcast_label,
            loop=loop,
        )

    def _reconcile_interrupted_db(
        self,
        db: Any,
        exclude_task_ids: Optional[List[str]] = None,
    ) -> int:
        """服务/引擎启动自愈：安全重置此前中断的任务状态。"""
        if db is None or not hasattr(db, "reset_interrupted_tasks"):
            return 0
        try:
            count = db.reset_interrupted_tasks(exclude_task_ids=exclude_task_ids or [])
            return int(count or 0)
        except Exception as exc:
            self._logger.warning("%s 启动自愈重置中断任务失败: %s", self.engine_label, exc)
            return 0

    def release_gpu_memory(self) -> None:
        """统一 GPU 显存与 Python 对象回收入口。"""
        release_gpu_memory()

    @staticmethod
    def _build_standard_snapshot(
        *,
        running_tasks: List[Dict[str, Any]],
        waiting_tasks: List[Dict[str, Any]],
        paused: bool = False,
        max_workers: int = 1,
        id_key: str = "task_id",
        current_task_id: Optional[str] = None,
        extra: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """构建跨四套工作台统一且向后兼容的标准化队列快照。"""
        running_ids = [str(item.get(id_key)) for item in running_tasks if item.get(id_key)]
        waiting_ids = [str(item.get(id_key)) for item in waiting_tasks if item.get(id_key)]
        resolved_current_id = (
            current_task_id
            if current_task_id is not None
            else (running_ids[0] if running_ids else None)
        )
        current_item = running_tasks[0] if running_tasks else None
        snapshot: Dict[str, Any] = {
            "max_workers": max_workers,
            "is_busy": len(running_tasks) > 0 or len(waiting_tasks) > 0,
            "is_paused": paused,
            "paused": paused,
            "current_task_id": resolved_current_id,
            "current_task": current_item,
            "running_task": current_item,
            "running": running_ids,
            "queued": waiting_ids,
            "running_count": len(running_tasks),
            "queued_count": len(waiting_tasks),
            "waiting_count": len(waiting_tasks),
            "running_tasks": running_tasks,
            "waiting_tasks": waiting_tasks,
        }
        if extra:
            snapshot.update(extra)
        return snapshot


UnifiedSerialQueueMixin = UnifiedTaskQueueBase


class BaseAsyncTaskQueue(UnifiedTaskQueueBase):
    """
    基于 asyncio.Queue 的异步串行任务队列基类。
    适用于 PhageDiscoveryQueue 与 PhageStructureQueue 等单/受限并发计算队列。
    """

    bg_task_label: str = "async_queue_snapshot"
    engine_label: str = "AsyncTaskQueue"
    cancel_queued_message: str = "排队中的任务已取消"
    cancel_running_step: str = "正在请求中止当前分析..."
    cancel_running_message: str = "已发送中止请求，将在当前步骤安全退出"
    not_found_message: str = "任务不在队列中或已结束"
    _reset_state_on_start: bool = False
    _broadcast_on_task_failed: bool = False

    def __init__(self, max_workers: int = 1, db: Any = None) -> None:
        self.max_workers = max(1, max_workers)
        self.db = db
        self.queue: asyncio.Queue[Tuple[str, Any, Dict[str, Any]]] = asyncio.Queue()
        self.queued_ids: List[str] = []
        self.running_ids: List[str] = []
        self.cancelled_ids: Set[str] = set()
        self._workers: List[asyncio.Task[None]] = []
        self._bg_tasks: Set[asyncio.Task[Any]] = set()
        self._executor: Optional[Callable[[str, Any, Dict[str, Any]], Awaitable[None]]] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._started = False
        self._paused = False
        self._resume_event: Optional[asyncio.Event] = None
        self._logger = logging.getLogger(type(self).__module__)

    def _ensure_resume_event(self, loop_switched: bool = False) -> asyncio.Event:
        paused = bool(getattr(self, "_paused", False))
        resume_event: Optional[asyncio.Event] = getattr(self, "_resume_event", None)
        if resume_event is None or loop_switched:
            resume_event = asyncio.Event()
            if not paused:
                resume_event.set()
            self._resume_event = resume_event
        return resume_event

    @property
    def is_paused(self) -> bool:
        return bool(getattr(self, "_paused", False))

    def pause(self) -> None:
        """暂停队列派发新任务（当前运行中任务继续执行，排队任务保持挂起）。"""
        paused = bool(getattr(self, "_paused", False))
        self._paused = True
        loop = self._get_running_loop_or_none()
        if loop is not None:
            self._ensure_resume_event().clear()
        if not paused:
            self._logger.info("%s 队列已挂起，等待队列中的任务将暂缓派发。", self.engine_label)
            self._schedule_coro(self._broadcast_snapshot, label=self.bg_task_label)

    def resume(self) -> None:
        """恢复队列任务派发。"""
        was_paused = bool(getattr(self, "_paused", False))
        self._paused = False
        loop = self._get_running_loop_or_none()
        if loop is not None:
            self._ensure_resume_event().set()
        if was_paused:
            self._logger.info("%s 队列已恢复，继续按序派发等待任务。", self.engine_label)
            self._schedule_coro(self._broadcast_snapshot, label=self.bg_task_label)

    def set_executor(
        self,
        executor: Callable[[str, Any, Dict[str, Any]], Awaitable[None]],
    ) -> None:
        self._executor = executor

    async def start(self) -> None:
        _loop, loop_switched = self._detect_loop_switch()
        self._ensure_resume_event(loop_switched=loop_switched)
        if (
            self._started
            and not loop_switched
            and any(not w.done() for w in self._workers)
        ):
            return
        self._started = True
        if self._reset_state_on_start:
            self.queue = asyncio.Queue()
            self.queued_ids.clear()
            self.running_ids.clear()
            self.cancelled_ids.clear()
            exclude_ids: List[str] = []
        else:
            if not isinstance(self.queue, asyncio.Queue) or loop_switched:
                pending_items: List[Tuple[str, Any, Dict[str, Any]]] = []
                if isinstance(self.queue, asyncio.Queue):
                    while not self.queue.empty():
                        try:
                            pending_items.append(self.queue.get_nowait())
                        except asyncio.QueueEmpty:
                            break
                rebuilt_queue: asyncio.Queue[Tuple[str, Any, Dict[str, Any]]] = asyncio.Queue()
                for item in pending_items:
                    rebuilt_queue.put_nowait(item)
                self.queue = rebuilt_queue
            exclude_ids = list(set(self.queued_ids + self.running_ids))

        if loop_switched:
            for old_worker in self._workers:
                if not old_worker.done():
                    old_worker.cancel()

        self._workers = []
        self._reconcile_interrupted_db(self.db, exclude_task_ids=exclude_ids)

        for idx in range(self.max_workers):
            self._workers.append(asyncio.create_task(self._worker_loop(idx)))
        self._logger.info("%s 队列引擎已启动 (workers=%s)", self.engine_label, self.max_workers)

    async def stop_workers(self) -> None:
        """优雅停止工作协程（用于服务关闭或测试清理）。"""
        workers = list(getattr(self, "_workers", []))
        self._workers = []
        self._started = False
        for worker in workers:
            if not worker.done():
                worker.cancel()
        if workers:
            await asyncio.gather(*workers, return_exceptions=True)

    async def broadcast_snapshot(self) -> None:
        """向前端广播当前最新队列快照。"""
        await self._broadcast_snapshot()

    async def _broadcast_snapshot(self) -> None:
        if not self.queue_event_name:
            return
        try:
            await broadcaster.broadcast(self.queue_event_name, self.get_queue_snapshot())
        except Exception as exc:
            self._logger.debug("%s 广播队列快照失败: %s", self.engine_label, exc)

    def remove_from_waiting(self, task_id: str) -> bool:
        """从等待队列中同步剔除指定任务并调度快照更新。"""
        removed = False
        if task_id in self.queued_ids:
            self.queued_ids.remove(task_id)
            self.cancelled_ids.add(task_id)
            removed = True
        elif task_id in self.running_ids:
            self.cancelled_ids.add(task_id)

        if removed:
            self._schedule_coro(self._broadcast_snapshot, label=self.bg_task_label)
        return removed

    async def cancel_task(self, task_id: str) -> Dict[str, Any]:
        """取消排队中、正在运行或数据库残留未完结的任务。"""
        if task_id in self.queued_ids:
            self.queued_ids.remove(task_id)
            self.cancelled_ids.add(task_id)
            if self.db is not None:
                self.db.mark_cancelled(task_id)
            if self.error_event_name:
                await broadcaster.broadcast(
                    self.error_event_name,
                    {"task_id": task_id, "error": self.cancel_queued_message, "status": "cancelled"},
                )
            await self._broadcast_snapshot()
            return {"status": "cancelled", "message": self.cancel_queued_message}

        if task_id in self.running_ids:
            self.cancelled_ids.add(task_id)
            if self.db is not None:
                self.db.update_progress(task_id, -1, self.cancel_running_step, status="running")
            await self._broadcast_snapshot()
            return {"status": "cancelling", "message": self.cancel_running_message}

        if self.db is not None and hasattr(self.db, "get_task"):
            db_task = self.db.get_task(task_id)
            if db_task and db_task.get("status") in ("queued", "pending", "running"):
                self.cancelled_ids.add(task_id)
                self.db.mark_cancelled(task_id)
                if self.error_event_name:
                    await broadcaster.broadcast(
                        self.error_event_name,
                        {"task_id": task_id, "error": self.cancel_queued_message, "status": "cancelled"},
                    )
                await self._broadcast_snapshot()
                return {"status": "cancelled", "message": self.cancel_queued_message}

        return {"status": "not_found", "message": self.not_found_message}

    def is_cancelled(self, task_id: str) -> bool:
        return task_id in self.cancelled_ids

    def _extra_task_meta(self, meta: Dict[str, Any]) -> Dict[str, Any]:
        """子类可覆写以从 DB 元数据补充领域特有字段（避免重复查询 DB）。"""
        return {}

    def _build_task_meta(self, task_id: str, position: Optional[int] = None) -> Dict[str, Any]:
        meta = (self.db.get_task(task_id) if self.db is not None else None) or {}
        item: Dict[str, Any] = {
            "task_id": task_id,
            "task_name": meta.get("task_name") or task_id,
            "status": meta.get("status") or ("queued" if position is not None else "running"),
            "progress": meta.get("progress", 0),
            "current_step": meta.get("current_step") or "",
            "created_at": meta.get("created_at") or "",
        }
        extra = self._extra_task_meta(meta)
        if extra:
            item.update(extra)
        if position is not None:
            item["position"] = position
        return item

    def get_queue_snapshot(self) -> Dict[str, Any]:
        running = list(self.running_ids)
        queued = list(self.queued_ids)
        running_tasks = [self._build_task_meta(tid) for tid in running]
        waiting_tasks = [self._build_task_meta(tid, idx + 1) for idx, tid in enumerate(queued)]
        paused = self.is_paused
        return self._build_standard_snapshot(
            running_tasks=running_tasks,
            waiting_tasks=waiting_tasks,
            paused=paused,
            max_workers=self.max_workers,
            id_key="task_id",
            current_task_id=running[0] if running else None,
            extra={
                "running": running,
                "queued": queued,
                "running_count": len(running),
                "queued_count": len(queued),
                "is_busy": len(running) > 0 or len(queued) > 0 or paused,
            },
        )

    async def enqueue(
        self,
        task_id: str,
        req: Any,
        context: Dict[str, Any],
        broadcast: bool = True,
    ) -> Dict[str, Any]:
        await self.start()
        was_busy = len(self.running_ids) > 0 or len(self.queued_ids) > 0 or self.is_paused
        self.queued_ids.append(task_id)
        queue_pos = len(self.queued_ids)
        running_cnt = len(self.running_ids)
        queued_cnt = len(self.queued_ids)
        await self.queue.put((task_id, req, context))
        self._logger.info(
            "%s 任务已入队: %s (当前排队位次 #%s, 运行中 %s)",
            self.engine_label,
            task_id,
            queue_pos,
            running_cnt,
        )
        if broadcast:
            await self._broadcast_snapshot()
        return {
            "task_id": task_id,
            "queue_position": queue_pos,
            "is_busy": was_busy,
            "is_paused": self.is_paused,
            "running_count": running_cnt,
            "queued_count": queued_cnt,
        }

    async def _on_cancelled_before_start(self, task_id: str) -> None:
        if self.db is not None and self.db.get_task(task_id) is not None:
            self.db.mark_cancelled(task_id)

    async def _on_task_started(self, task_id: str) -> None:
        await self._broadcast_snapshot()

    async def _on_task_failed(self, task_id: str, exc: Exception) -> None:
        if self.db is not None:
            self.db.mark_failed(task_id, str(exc))
        if self._broadcast_on_task_failed and self.error_event_name:
            await broadcaster.broadcast(
                self.error_event_name,
                {"task_id": task_id, "error": str(exc), "status": "failed"},
            )

    async def _worker_loop(self, worker_idx: int) -> None:
        self._logger.debug("%s 工作协程-%s 已就绪", self.engine_label, worker_idx)
        while True:
            await self._ensure_resume_event().wait()
            task_id, req, context = await self.queue.get()
            if task_id in self.cancelled_ids:
                if task_id in self.queued_ids:
                    self.queued_ids.remove(task_id)
                self.cancelled_ids.discard(task_id)
                try:
                    await self._on_cancelled_before_start(task_id)
                except Exception as exc:
                    self._logger.warning("%s 前置取消回调异常 (%s): %s", self.engine_label, task_id, exc)
                finally:
                    self.queue.task_done()
                await self._broadcast_snapshot()
                continue

            if self.is_paused:
                # 若取出期间恰好被挂起，原地等待恢复而不回塞队尾，保持与 queued_ids 的严格 FIFO 一致
                while self.is_paused:
                    await asyncio.sleep(0.05)
                if task_id in self.cancelled_ids:
                    if task_id in self.queued_ids:
                        self.queued_ids.remove(task_id)
                    self.cancelled_ids.discard(task_id)
                    self.queue.task_done()
                    await self._broadcast_snapshot()
                    continue

            if task_id in self.queued_ids:
                self.queued_ids.remove(task_id)

            self.running_ids.append(task_id)
            cancelled = False
            try:
                await self._on_task_started(task_id)
                self.release_gpu_memory()
                if self._executor is not None:
                    await self._executor(task_id, req, context)
            except asyncio.CancelledError:
                cancelled = True
                raise
            except Exception as exc:
                self._logger.exception("%s 队列执行异常 (%s): %s", self.engine_label, task_id, exc)
                try:
                    await self._on_task_failed(task_id, exc)
                except Exception as hook_exc:
                    self._logger.warning("%s 失败回调异常 (%s): %s", self.engine_label, task_id, hook_exc)
            finally:
                if task_id in self.running_ids:
                    self.running_ids.remove(task_id)
                self.cancelled_ids.discard(task_id)
                self.release_gpu_memory()
                self.queue.task_done()
                if not cancelled:
                    await self._broadcast_snapshot()


class BasePausableSerialQueue(UnifiedTaskQueueBase):
    """
    可暂停、可原地重排的严格串行任务队列基类。
    适用于 AnnotationQueue 与 PersistentAssemblyQueue。
    """

    broadcast_label: str = "serial_queue_broadcast"
    _broadcast_on_pause_resume: bool = False
    _pause_log_message: str = ""
    _resume_log_message: str = ""

    _queue: Optional[List[Dict[str, Any]]]
    _queued_ids: Set[str]
    _cancelled_ids: Set[str]
    _worker_task: Optional[asyncio.Task[Any]]
    _processor: Optional[Callable[[Dict[str, Any]], Awaitable[None]]]
    _is_running: bool
    _paused: bool
    _resume_event: Optional[asyncio.Event]
    _new_task_event: Optional[asyncio.Event]
    _current_task_id: Optional[str]
    _bg_tasks: Set[asyncio.Task[Any]]
    _loop: Optional[asyncio.AbstractEventLoop]

    def _init_base_state(self) -> None:
        self._queue = []
        self._queued_ids = set()
        self._cancelled_ids = set()
        self._worker_task = None
        self._processor = None
        self._is_running = False
        self._paused = False
        self._resume_event = None
        self._new_task_event = None
        self._current_task_id = None
        self._bg_tasks = set()
        self._loop = None

    def _ensure_queue(self) -> None:
        if self._queue is None:
            self._queue = []
        if getattr(self, "_queued_ids", None) is None:
            self._queued_ids = set()
        if getattr(self, "_cancelled_ids", None) is None:
            self._cancelled_ids = set()
        self._ensure_bg_tasks()

        running_loop = self._get_running_loop_or_none()
        loop_switched = False
        if running_loop is not None:
            prev_loop: Optional[asyncio.AbstractEventLoop] = getattr(self, "_loop", None)
            loop_switched = prev_loop is not None and prev_loop is not running_loop
            self._loop = running_loop

        if loop_switched:
            if getattr(self, "_worker_task", None) is not None:
                old_task = self._worker_task
                if old_task is not None and not old_task.done():
                    old_task.cancel()
            self._worker_task = None
            self._is_running = False
            self._new_task_event = asyncio.Event()
            if self._queue:
                self._new_task_event.set()
            self._resume_event = asyncio.Event()
            if not getattr(self, "_paused", False):
                self._resume_event.set()
            return

        if getattr(self, "_new_task_event", None) is None:
            self._new_task_event = asyncio.Event()
            if self._queue:
                self._new_task_event.set()
        if getattr(self, "_resume_event", None) is None:
            self._resume_event = asyncio.Event()
            if not getattr(self, "_paused", False):
                self._resume_event.set()

    def _get_queue_parts(self) -> Tuple[List[Dict[str, Any]], asyncio.Event, asyncio.Event]:
        self._ensure_queue()
        assert self._queue is not None
        assert self._new_task_event is not None
        assert self._resume_event is not None
        return self._queue, self._new_task_event, self._resume_event

    def _get_db(self) -> Any:
        return getattr(self, "db", None)

    def _schedule_broadcast(self) -> None:
        """在有运行中事件循环时安全调度队列快照广播，避免非异步上下文报错。"""
        self._schedule_coro(self._safe_broadcast_status, label=self.broadcast_label)

    def mark_cancelled(self, task_id: str) -> None:
        """标记任务已被取消（供提交/派发竞态保护使用）。"""
        if not task_id or not isinstance(task_id, str):
            return
        self._ensure_queue()
        self._cancelled_ids.add(task_id)

    def is_cancelled(self, task_id: str) -> bool:
        """检查指定任务是否已被标记取消。"""
        if not task_id or not isinstance(task_id, str):
            return False
        self._ensure_queue()
        return task_id in self._cancelled_ids

    def _remove_task_inplace(self, task_id: str) -> bool:
        """原地切片移除等待队列中指定 task_id，保持 self._queue 列表引用不变。"""
        if not task_id or not isinstance(task_id, str):
            return False
        queue, _, _ = self._get_queue_parts()
        initial_len = len(queue)
        queue[:] = [p for p in queue if p.get("task_id") != task_id]
        self._queued_ids.discard(task_id)
        return len(queue) < initial_len

    def reorder_queue(self, task_ids: List[str]) -> None:
        """根据传入 task_id 列表原地重排等待队列，并保留未提及任务垫底。"""
        queue, _, _ = self._get_queue_parts()
        new_queue: List[Dict[str, Any]] = []
        for tid in task_ids:
            for item in queue:
                if item.get("task_id") == tid:
                    new_queue.append(item)
                    break

        existing_tids = {item.get("task_id") for item in new_queue}
        for item in queue:
            if item.get("task_id") not in existing_tids:
                new_queue.append(item)

        queue[:] = new_queue
        self._schedule_broadcast()

    def pause(self) -> None:
        """暂停队列新任务派发（不中断当前运行任务）。"""
        _, _, resume_event = self._get_queue_parts()
        if not self._paused:
            self._paused = True
            resume_event.clear()
            if self._pause_log_message:
                self._logger.info(self._pause_log_message)
            if self._broadcast_on_pause_resume:
                self._schedule_broadcast()

    def resume(self) -> None:
        """恢复队列任务派发。"""
        _, _, resume_event = self._get_queue_parts()
        if self._paused:
            self._paused = False
            resume_event.set()
            if self._resume_log_message:
                self._logger.info(self._resume_log_message)
            if self._broadcast_on_pause_resume:
                self._schedule_broadcast()

    @property
    def is_paused(self) -> bool:
        return self._paused

    @property
    def current_task_id(self) -> Optional[str]:
        return self._current_task_id

    def get_waiting_ids(self) -> List[str]:
        """按权威排队顺序返回等待中的 task_id 列表。"""
        if not self._queue:
            return []
        return [
            tid
            for item in self._queue
            if isinstance((tid := item.get("task_id")), str) and tid
        ]

    def get_queue_position(self, task_id: str) -> int:
        """返回 task_id 在等待队列中的 1-based 位次；正在运行或未排队统一返回 0。"""
        if not task_id or not self._queue:
            return 0
        for idx, item in enumerate(self._queue, start=1):
            if item.get("task_id") == task_id:
                return idx
        return 0

    def get_queue_size(self) -> int:
        if not self._queue:
            return 0
        return len(self._queue)

    async def start_workers(
        self,
        processor_func: Callable[[Dict[str, Any]], Awaitable[None]],
    ) -> None:
        """启动串行队列处理器并执行中断任务自愈。"""
        self._ensure_queue()
        self._processor = processor_func

        if (
            self._is_running
            and self._worker_task is not None
            and not self._worker_task.done()
        ):
            return

        self._is_running = True
        exclude_ids = list(self._queued_ids)
        if self._current_task_id and self._current_task_id not in exclude_ids:
            exclude_ids.append(self._current_task_id)
        self._reconcile_interrupted_db(self._get_db(), exclude_task_ids=exclude_ids)

        self._worker_task = asyncio.create_task(self._worker_loop())
        await self._safe_broadcast_status()

    async def ensure_workers_started(
        self,
        default_processor: Callable[[Dict[str, Any]], Awaitable[None]],
    ) -> None:
        """仅在工作协程未启动、已退出或事件循环切换时幂等启动，绝不覆写已注入处理器。"""
        self._ensure_queue()
        worker_alive = (
            self._is_running
            and self._worker_task is not None
            and not self._worker_task.done()
        )
        if worker_alive:
            return
        target_processor = self._processor or default_processor
        await self.start_workers(target_processor)

    async def stop_workers(self) -> None:
        """优雅停止串行队列工作协程。"""
        worker_task = getattr(self, "_worker_task", None)
        self._worker_task = None
        self._is_running = False
        if worker_task is not None and not worker_task.done():
            worker_task.cancel()
            await asyncio.gather(worker_task, return_exceptions=True)

    async def _enqueue_payload(self, payload: Dict[str, Any]) -> Tuple[bool, int, bool]:
        """将任务载荷入队并触发唤醒信号，返回 (accepted, position, is_duplicate)。"""
        queue, new_task_event, _ = self._get_queue_parts()
        task_id = payload.get("task_id")
        if not isinstance(task_id, str) or not task_id:
            return False, 0, False

        if task_id in self._queued_ids:
            return True, max(1, self.get_queue_position(task_id)), True

        self._queued_ids.add(task_id)
        queue.append(payload)
        new_task_event.set()
        position = len(queue)
        await self._safe_broadcast_status()
        return True, position, False

    async def _safe_broadcast_status(self) -> None:
        try:
            await self._broadcast_status()
        except Exception as exc:
            self._logger.debug("%s 广播队列状态失败: %s", self.engine_label, exc)

    async def _broadcast_status(self) -> None:
        raise NotImplementedError

    async def _before_dispatch(self, task_id: str, payload: Dict[str, Any]) -> bool:
        return True

    async def _on_dispatch_cancelled(self, task_id: str) -> None:
        return None

    async def _on_dispatch_error(self, task_id: str, exc: Exception) -> None:
        return None

    async def _after_dispatch(self, task_id: str) -> None:
        return None

    async def _worker_loop(self) -> None:
        """严格串行消费者循环（含暂停门控、无竞态唤醒与 GPU 显存回收）。"""
        while True:
            queue, new_task_event, resume_event = self._get_queue_parts()
            await resume_event.wait()

            if not queue:
                new_task_event.clear()
                if not queue:
                    await new_task_event.wait()
                continue

            payload = queue.pop(0)
            task_id = payload.get("task_id")
            if not isinstance(task_id, str) or not task_id:
                continue
            self._queued_ids.discard(task_id)
            if task_id in self._cancelled_ids:
                self._cancelled_ids.discard(task_id)
                try:
                    await self._on_dispatch_cancelled(task_id)
                except Exception as cancel_exc:
                    self._logger.warning("%s 前置取消回调异常 (%s): %s", self.engine_label, task_id, cancel_exc)
                await self._safe_broadcast_status()
                continue
            self._current_task_id = task_id

            cancelled = False
            try:
                should_run = await self._before_dispatch(task_id, payload)
                if not should_run:
                    continue
                self.release_gpu_memory()
                if self._processor is not None:
                    await self._processor(payload)
            except asyncio.CancelledError:
                cancelled = True
                try:
                    await self._on_dispatch_cancelled(task_id)
                except Exception as cancel_exc:
                    self._logger.warning("%s 取消回调异常 (%s): %s", self.engine_label, task_id, cancel_exc)
                raise
            except Exception as exc:
                self._logger.exception("%s 队列任务执行异常 (%s): %s", self.engine_label, task_id, exc)
                try:
                    await self._on_dispatch_error(task_id, exc)
                except Exception as err_exc:
                    self._logger.warning("%s 错误回调异常 (%s): %s", self.engine_label, task_id, err_exc)
            finally:
                self._current_task_id = None
                self._cancelled_ids.discard(task_id)
                self.release_gpu_memory()
                try:
                    await self._after_dispatch(task_id)
                except Exception as after_exc:
                    self._logger.warning("%s 后置清理异常 (%s): %s", self.engine_label, task_id, after_exc)
                if not cancelled:
                    await self._safe_broadcast_status()


__all__ = [
    "UnifiedTaskQueueBase",
    "UnifiedSerialQueueMixin",
    "BaseAsyncTaskQueue",
    "BasePausableSerialQueue",
]
