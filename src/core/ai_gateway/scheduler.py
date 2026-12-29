# -*- coding: utf-8 -*-
"""事件驱动的统一 AI 网关本地调度器（asyncio.Event 唤醒，避免 200ms 忙等空转）。"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Dict, Optional

from .orchestrator import GatewayOrchestrator
from .providers import ProviderRegistry
from .schemas import TERMINAL_STATUSES
from .store import GatewayStore

logger = logging.getLogger("core.ai_gateway.scheduler")


class GatewayScheduler:
    """管理本地（mock / http_*）任务并发执行与 DAG 状态推进。"""

    def __init__(
        self,
        store: GatewayStore,
        providers: ProviderRegistry,
        orchestrator: Optional[GatewayOrchestrator] = None,
        max_concurrency: int = 4,
        idle_poll_seconds: float = 5.0,
    ) -> None:
        self.store = store
        self.providers = providers
        self.orchestrator = orchestrator
        self.max_concurrency = max(1, int(max_concurrency))
        self.idle_poll_seconds = max(0.5, float(idle_poll_seconds))
        self.worker_id = f"local-{uuid.uuid4().hex}"
        self.scheduler_error: Optional[str] = None
        self._wakeup = asyncio.Event()
        self._stop_event = asyncio.Event()
        self._runner: Optional[asyncio.Task[None]] = None
        self._jobs: Dict[str, asyncio.Task[None]] = {}

    def notify(self) -> None:
        """外部写入任务/工作流或桥接完成时立即唤醒调度循环。"""
        self._wakeup.set()

    async def start(self) -> None:
        if self._runner is not None and not self._runner.done():
            return
        self._stop_event.clear()
        self.store.recover()
        self.store.expire()
        self._wakeup.set()
        self._runner = asyncio.create_task(self._loop(), name="ai-gateway-scheduler")

    async def stop(self) -> None:
        self._stop_event.set()
        self._wakeup.set()
        if self._runner is not None:
            self._runner.cancel()
            await asyncio.gather(self._runner, return_exceptions=True)
            self._runner = None
        for job in list(self._jobs.values()):
            job.cancel()
        if self._jobs:
            await asyncio.gather(*self._jobs.values(), return_exceptions=True)
        self._jobs.clear()

    async def _execute_one(self, task: Dict[str, object]) -> None:
        task_id = str(task["id"])
        try:
            result = await self.providers.execute(dict(task))
            self.store.finish_local(task_id, self.worker_id, result=result)
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            self.store.finish_local(task_id, self.worker_id, error=str(exc)[:1000])
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("AI 网关本地执行异常 (task=%s): %s", task_id, exc)
            self.store.finish_local(task_id, self.worker_id, error=f"上游请求失败：{type(exc).__name__}")
        finally:
            self.notify()

    async def _reap_finished(self) -> None:
        for task_id, running in list(self._jobs.items()):
            current = self.store.get(task_id)
            if current and current["status"] in TERMINAL_STATUSES and not running.done():
                running.cancel()
            if running.done():
                outcomes = await asyncio.gather(running, return_exceptions=True)
                if isinstance(outcomes[0], BaseException) and current and current["status"] == "running":
                    self.store.finish_local(task_id, self.worker_id, error="执行器异常；请检查服务日志后重试")
                self._jobs.pop(task_id, None)

    def _compute_sleep_seconds(self) -> float:
        earliest = self.store.next_deadline()
        if earliest is None:
            return self.idle_poll_seconds
        remaining = max(0.05, earliest - time.time())
        return min(self.idle_poll_seconds, remaining)

    async def _loop(self) -> None:
        while not self._stop_event.is_set():
            self._wakeup.clear()
            try:
                self.store.expire()
                await self._reap_finished()
                if self.orchestrator is not None:
                    self.orchestrator.tick()
                while len(self._jobs) < self.max_concurrency:
                    job = self.store.claim_local(self.worker_id, self.providers.local_names)
                    if job is None:
                        break
                    self._jobs[str(job["id"])] = asyncio.create_task(self._execute_one(job))
                self.scheduler_error = None
            except Exception as exc:
                self.scheduler_error = type(exc).__name__
                logger.exception("AI 网关调度循环异常: %s", exc)

            wait_s = self._compute_sleep_seconds()
            try:
                await asyncio.wait_for(self._wakeup.wait(), timeout=wait_s)
            except asyncio.TimeoutError:
                pass
