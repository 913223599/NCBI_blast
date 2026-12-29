# -*- coding: utf-8 -*-
"""
基因组共线性比较分析管理器 (SyntenyManager)：
- 管理异步排队、执行与同步等待 (submit_task / run_and_wait)
- 有界 LRU 内存缓存 + 磁盘 result.json 无损回读
- 提供 TSV / PAF / 参考重排 FASTA 导出及区间 DNA 提取
"""
from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import shutil
import threading
import uuid
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from starlette.concurrency import run_in_threadpool

from ...core.broadcaster import broadcaster
from .aligner import SyntenyAligner, active_process_registry
from .db import SyntenyDB, synteny_db
from .engine import SyntenyEngine
from .loader import extract_region_fasta, list_synteny_sources, reconstruct_reordered_fasta
from .queue import SyntenyQueue, synteny_queue
from .types import SyntenyResult, SyntenyRunRequest

logger = logging.getLogger("analysis.synteny.manager")

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CACHE_MAX_SIZE = 16


class SyntenyManager:
    """基因组共线性分析全生命周期管理器。"""

    def __init__(
        self,
        root_dir: Optional[Path] = None,
        db: Optional[SyntenyDB] = None,
        queue: Optional[SyntenyQueue] = None,
        cache_max_size: int = DEFAULT_CACHE_MAX_SIZE,
        force_fallback_aligner: bool = False,
    ) -> None:
        self.root_dir = Path(root_dir).resolve() if root_dir is not None else PROJECT_ROOT
        self.results_dir = self.root_dir / "results" / "synteny"
        self.results_dir.mkdir(parents=True, exist_ok=True)
        self.db: SyntenyDB = db if db is not None else synteny_db
        self.queue: SyntenyQueue = queue if queue is not None else synteny_queue
        self.queue.set_executor(self.execute_pipeline_task)
        self.force_fallback_aligner = force_fallback_aligner

        self._cache_max_size = max(1, int(cache_max_size))
        self._cache_lock = threading.Lock()
        self._results_cache: OrderedDict[str, SyntenyResult] = OrderedDict()
        self._waiters: Dict[str, asyncio.Future[SyntenyResult]] = {}

    async def initialize_queue_worker(self) -> None:
        await self.queue.start()

    def _cache_get(self, task_id: str) -> Optional[SyntenyResult]:
        with self._cache_lock:
            item = self._results_cache.get(task_id)
            if item is not None:
                self._results_cache.move_to_end(task_id)
            return item

    def _cache_put(self, task_id: str, result: SyntenyResult) -> None:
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
                candidates.append(p if p.is_absolute() else (self.root_dir / p).resolve())
        candidates.append(self.results_dir / task_id / "result.json")
        for cand in candidates:
            if cand.is_file():
                return cand
        return None

    @staticmethod
    def _build_default_task_name(req: SyntenyRunRequest) -> str:
        names = [
            (g.label or g.source_id or f"基因组{i + 1}").strip()[:20]
            for i, g in enumerate(req.genomes[:2])
        ]
        count = len(req.genomes)
        if count == 2 and len(names) == 2:
            return f"{names[0]} vs {names[1]}"
        if count >= 3 and len(names) >= 2:
            return f"{names[0]}、{names[1]} 等 {count} 株共线性"
        return f"基因组共线性_{count}株"

    def list_sources(self) -> Dict[str, Any]:
        payload = list_synteny_sources(self.root_dir)
        payload["capabilities"] = SyntenyAligner.probe_capabilities()
        return payload

    async def _enqueue_internal(
        self,
        req: SyntenyRunRequest,
        *,
        task_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if len(req.genomes) < 2:
            raise ValueError("共线性分析至少需要选择 2 条基因组")

        resolved_task_id = task_id or f"syn_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        task_name = (req.task_name or "").strip() or self._build_default_task_name(req)

        self.db.create_task(
            task_id=resolved_task_id,
            task_name=task_name,
            genome_count=len(req.genomes),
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
            "message": "共线性分析任务已加入调度队列",
        }

    async def submit_task(self, req: SyntenyRunRequest) -> Dict[str, Any]:
        return await self._enqueue_internal(req)

    async def run_and_wait(self, req: SyntenyRunRequest) -> SyntenyResult:
        if len(req.genomes) < 2:
            raise ValueError("共线性分析至少需要选择 2 条基因组")
        loop = asyncio.get_running_loop()
        task_id = f"syn_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        fut: asyncio.Future[SyntenyResult] = loop.create_future()
        self._waiters[task_id] = fut
        try:
            await self._enqueue_internal(req, task_id=task_id)
            return await fut
        finally:
            self._waiters.pop(task_id, None)

    async def execute_pipeline_task(
        self,
        task_id: str,
        req: SyntenyRunRequest,
        context: Dict[str, Any],
    ) -> None:
        del context
        loop = asyncio.get_running_loop()

        def _progress_callback(pct: int, msg: str) -> None:
            self.db.update_progress(task_id, pct, msg, status="running")
            try:
                asyncio.run_coroutine_threadsafe(
                    broadcaster.broadcast(
                        "synteny_progress",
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
                logger.debug("共线性进度事件异步调度失败 (%s): %s", task_id, exc)

        def _is_cancelled() -> bool:
            return self.queue.is_cancelled(task_id)

        def _run_blocking() -> SyntenyResult:
            engine = SyntenyEngine(
                root_dir=self.root_dir,
                force_fallback_aligner=self.force_fallback_aligner,
            )
            return engine.run_analysis(
                req,
                task_id=task_id,
                progress_callback=_progress_callback,
                is_cancelled=_is_cancelled,
            )

        try:
            result = await run_in_threadpool(_run_blocking)
            result_file = self.results_dir / task_id / "result.json"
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
            self.db.mark_completed(
                task_id=task_id,
                summary=summary_dict,
                files={"result_json": rel_result},
                result_path=rel_result,
            )
            self._cache_put(task_id, result)

            await broadcaster.broadcast(
                "synteny_progress",
                {
                    "task_id": task_id,
                    "progress": 100,
                    "message": "共线性比较分析已完成",
                    "status": "completed",
                },
            )
            await broadcaster.broadcast(
                "synteny_completed",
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
                "synteny_error",
                {"task_id": task_id, "error": str(cancel_exc), "status": "cancelled"},
            )
            waiter = self._waiters.pop(task_id, None)
            if waiter is not None and not waiter.done():
                waiter.set_exception(cancel_exc)

        except Exception as exc:
            logger.exception("共线性分析任务执行失败 (%s): %s", task_id, exc)
            self.db.mark_failed(task_id, str(exc))
            await broadcaster.broadcast(
                "synteny_error",
                {"task_id": task_id, "error": str(exc), "status": "failed"},
            )
            waiter = self._waiters.pop(task_id, None)
            if waiter is not None and not waiter.done():
                waiter.set_exception(exc)

    def get_result(self, task_id: str) -> Optional[SyntenyResult]:
        cached = self._cache_get(task_id)
        if cached is not None:
            return cached
        db_task = self.db.get_task(task_id)
        result_file = self._resolve_result_file(task_id, db_task=db_task)
        if result_file is None:
            return None
        try:
            payload = json.loads(result_file.read_text(encoding="utf-8"))
            res = SyntenyResult.model_validate(payload)
            self._cache_put(task_id, res)
            return res
        except Exception as exc:
            logger.error("读取或反序列化共线性结果失败 (%s): %s", task_id, exc)
            return None

    def get_task_status(self, task_id: str) -> Optional[Dict[str, Any]]:
        task = self.db.get_task(task_id)
        if not task:
            return None
        if task.get("status") == "queued":
            task["queue_position"] = (
                self.queue.queued_ids.index(task_id) + 1
                if task_id in self.queue.queued_ids
                else 1
            )
        return task

    def list_history(self, limit: int = 200) -> List[Dict[str, Any]]:
        tasks = self.db.list_tasks(limit=limit)
        queued_ids = list(self.queue.queued_ids)
        for item in tasks:
            if item.get("status") == "queued":
                tid = item.get("task_id")
                item["queue_position"] = (queued_ids.index(tid) + 1) if tid in queued_ids else 1
        return tasks

    def get_queue_status(self) -> Dict[str, Any]:
        return self.queue.get_queue_snapshot()

    async def cancel_task(self, task_id: str) -> Dict[str, Any]:
        res = await self.queue.cancel_task(task_id)
        if res.get("status") == "cancelled":
            waiter = self._waiters.pop(task_id, None)
            if waiter is not None and not waiter.done():
                waiter.set_exception(InterruptedError("共线性分析任务已取消"))
        return res

    def rename_task(self, task_id: str, task_name: str) -> Optional[Dict[str, Any]]:
        cleaned = (task_name or "").strip()
        if not cleaned:
            raise ValueError("分析名称不能为空")
        if len(cleaned) > 120:
            raise ValueError("分析名称不能超过 120 个字符")
        if not self.db.rename_task(task_id, cleaned):
            return None
        return self.get_task_status(task_id)

    def delete_task(self, task_id: str) -> bool:
        existed = self._cache_get(task_id) is not None
        self._cache_remove(task_id)
        self.queue.remove_from_waiting(task_id)
        if task_id in self.queue.running_ids:
            self.queue.cancelled_ids.add(task_id)
            active_process_registry.terminate_task(task_id)

        waiter = self._waiters.pop(task_id, None)
        if waiter is not None and not waiter.done():
            waiter.set_exception(InterruptedError("共线性分析任务已删除"))

        if self.db.get_task(task_id) is not None:
            existed = True
            self.db.delete_task(task_id)

        task_dir = self.results_dir / task_id
        if task_dir.exists() and task_dir.is_dir():
            existed = True
            shutil.rmtree(task_dir, ignore_errors=True)
        return existed

    def export_blocks_tsv(self, task_id: str) -> Optional[str]:
        res = self.get_result(task_id)
        if res is None:
            return None
        label_map = {g.genome_id: g.label for g in res.genomes}
        buf = io.StringIO()
        writer = csv.writer(buf, delimiter="\t", lineterminator="\n")
        writer.writerow(
            [
                "block_id",
                "query_genome",
                "query_contig",
                "q_start",
                "q_end",
                "target_genome",
                "target_contig",
                "t_start",
                "t_end",
                "strand",
                "event_type",
                "identity_pct",
                "length_bp",
                "hit_count",
            ]
        )
        for b in res.blocks:
            writer.writerow(
                [
                    b.block_id,
                    label_map.get(b.query_genome_id, b.query_genome_id),
                    b.query_contig,
                    b.q_start,
                    b.q_end,
                    label_map.get(b.target_genome_id, b.target_genome_id),
                    b.target_contig,
                    b.t_start,
                    b.t_end,
                    b.strand,
                    b.event_type,
                    f"{b.identity:.2f}",
                    b.length_bp,
                    b.hit_count,
                ]
            )
        return buf.getvalue()

    def export_paf(self, task_id: str) -> Optional[str]:
        """以标准 minimap2/PAF 12 列格式导出共线性区块，方便下游生信软件复用。"""
        res = self.get_result(task_id)
        if res is None:
            return None
        genome_map = {g.genome_id: g for g in res.genomes}
        lines: List[str] = []
        for b in res.blocks:
            qg = genome_map.get(b.query_genome_id)
            tg = genome_map.get(b.target_genome_id)
            qlen = qg.total_length if qg else max(1, b.q_end)
            tlen = tg.total_length if tg else max(1, b.t_end)
            matches = int(round(b.length_bp * (b.identity / 100.0)))
            lines.append(
                "\t".join(
                    [
                        f"{qg.label if qg else b.query_genome_id}:{b.query_contig}",
                        str(qlen),
                        str(max(0, b.q_start - 1)),
                        str(b.q_end),
                        b.strand,
                        f"{tg.label if tg else b.target_genome_id}:{b.target_contig}",
                        str(tlen),
                        str(max(0, b.t_start - 1)),
                        str(b.t_end),
                        str(matches),
                        str(b.length_bp),
                        "60",
                        f"ev:Z:{b.event_type}",
                        f"id:f:{b.identity:.2f}",
                    ]
                )
            )
        return "\n".join(lines) + ("\n" if lines else "")

    def export_reordered_fasta(self, task_id: str, genome_id: str) -> Optional[Tuple[str, str]]:
        res = self.get_result(task_id)
        if res is None:
            return None
        track = next((g for g in res.genomes if g.genome_id == genome_id), None)
        if track is None:
            return None
        fasta_text = reconstruct_reordered_fasta(track)
        safe_label = track.label.replace(" ", "_").replace("/", "_").replace("\\", "_")
        return f"{safe_label}_reordered.fasta", fasta_text

    def extract_region(
        self,
        task_id: str,
        *,
        genome_id: str,
        start: int,
        end: int,
        contig_id: Optional[str] = None,
        use_reordered: bool = True,
    ) -> Optional[str]:
        res = self.get_result(task_id)
        if res is None:
            return None
        track = next((g for g in res.genomes if g.genome_id == genome_id), None)
        if track is None:
            return None
        return extract_region_fasta(
            track,
            start=start,
            end=end,
            contig_id=contig_id,
            use_reordered=use_reordered,
        )


_manager_instance: Optional[SyntenyManager] = None
_manager_lock = threading.Lock()


def get_synteny_manager() -> SyntenyManager:
    global _manager_instance
    with _manager_lock:
        if _manager_instance is None:
            _manager_instance = SyntenyManager()
        return _manager_instance


__all__ = ["SyntenyManager", "get_synteny_manager"]
