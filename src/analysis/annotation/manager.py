# -*- coding: utf-8 -*-
"""
功能注释单例管理器 (AnnotationManager)
"""
import asyncio
import os
import shutil
import json
import logging
from pathlib import Path
from typing import Dict, Any, List, Optional

from ...core.broadcaster import broadcaster
from .types import AnnotationRunRequest
from .db import annotation_db
from .pipeline import AnnotationPipeline
from .fuser import AnnotationFuser
from .queue import annotation_queue

logger = logging.getLogger("analysis.annotation.manager")


class AnnotationManager:
    _instance = None

    def __new__(cls, *args, **kwargs):
        if not cls._instance:
            cls._instance = super(AnnotationManager, cls).__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self, root_dir: Optional[Path] = None):
        if self._initialized:
            return
        from ...workbench.models.tool_config import ToolConfig
        self.root_dir = Path(root_dir) if root_dir else ToolConfig.PROJECT_ROOT
        self.results_dir = self.root_dir / "results" / "annotations"
        self.results_dir.mkdir(parents=True, exist_ok=True)
        self._active_pipelines: Dict[str, AnnotationPipeline] = {}
        self._active_tasks: Dict[str, asyncio.Task[Any]] = {}
        self._initialized = True

    async def initialize_queue_worker(self):
        """初始化启动队列消费工作者"""
        await annotation_queue.start_workers(self.execute_pipeline_task)

    def inspect_fasta(self, fasta_path: Optional[str] = None, fasta_content: Optional[str] = None) -> Dict[str, Any]:
        """
        快速解析 FASTA 序列元信息（Contig ID, 长度, GC% 等）
        用于前端展示序列选择列表
        """
        from Bio import SeqIO
        import io

        records = []
        if fasta_content and fasta_content.strip():
            raw_text = fasta_content.strip()
            if not raw_text.startswith(">"):
                raw_text = f">Sequence_1\n{raw_text}"
            records = list(SeqIO.parse(io.StringIO(raw_text), "fasta"))
        elif fasta_path and Path(fasta_path).exists():
            with open(fasta_path, "r", encoding="utf-8", errors="ignore") as f:
                records = list(SeqIO.parse(f, "fasta"))

        if not records:
            return {
                "success": False,
                "error": "未检测到有效的 FASTA 序列内容或文件不存在",
                "num_contigs": 0,
                "total_length": 0,
                "gc_content": 0.0,
                "contigs": []
            }

        contigs = []
        total_len = 0
        total_gc_bases = 0

        for r in records:
            seq_str = str(r.seq).upper()
            seq_len = len(seq_str)
            total_len += seq_len
            gc_count = seq_str.count("G") + seq_str.count("C")
            total_gc_bases += gc_count
            gc_pct = round((gc_count / seq_len * 100.0), 2) if seq_len > 0 else 0.0
            
            desc = r.description
            if desc.startswith(r.id):
                desc = desc[len(r.id):].strip()

            contigs.append({
                "id": r.id,
                "description": desc,
                "length_bp": seq_len,
                "gc_content": gc_pct,
                "selected": True
            })

        # 按长度降序排列
        contigs.sort(key=lambda x: x["length_bp"], reverse=True)
        overall_gc = round((total_gc_bases / total_len * 100.0), 2) if total_len > 0 else 0.0

        return {
            "success": True,
            "num_contigs": len(contigs),
            "total_length": total_len,
            "gc_content": overall_gc,
            "contigs": contigs
        }

    async def submit_task(self, req: AnnotationRunRequest) -> Dict[str, Any]:
        """提交注释任务至持久化调度队列"""
        await annotation_queue.ensure_workers_started(self.execute_pipeline_task)
        task_id = f"ANNO_{os.urandom(4).hex().upper()}"
        task_name = req.task_name or f"Annotation_{task_id}"
        was_busy = (
            annotation_queue.current_task_id is not None
            or annotation_queue.get_queue_size() > 0
            or annotation_queue.is_paused
        )

        # 1. 注册到数据库，标记为 queued 状态
        annotation_db.create_task(
            task_id=task_id,
            task_name=task_name,
            sample_type=req.sample_type,
            engine=req.engine,
            status="queued"
        )

        # 2. 推送至调度队列
        payload = {
            "task_id": task_id,
            "task_name": task_name,
            "sample_type": req.sample_type,
            "engine": req.engine,
            "req": req
        }
        enqueue_res = await annotation_queue.add_task(payload)
        is_running_now = annotation_queue.current_task_id == task_id
        is_busy_now = (not is_running_now) and bool(
            was_busy or annotation_queue.is_paused or enqueue_res.get("position", 1) > 1
        )

        return {
            "success": True,
            "task_id": task_id,
            "task_name": task_name,
            "position": enqueue_res.get("position", 1),
            "status": "queued" if is_busy_now else "running",
            "is_busy": is_busy_now,
            "is_paused": annotation_queue.is_paused,
            "message": "注释任务已成功加入等待队列",
        }

    def _get_active_tasks(self) -> Dict[str, asyncio.Task[Any]]:
        tasks: Optional[Dict[str, asyncio.Task[Any]]] = getattr(self, "_active_tasks", None)
        if tasks is None:
            tasks = {}
            self._active_tasks = tasks
        return tasks

    def _cancel_active_task_handle(self, task_id: str) -> None:
        exec_task = self._get_active_tasks().get(task_id)
        if exec_task is None or exec_task.done():
            return
        try:
            loop = exec_task.get_loop()
            if not loop.is_closed():
                loop.call_soon_threadsafe(exec_task.cancel)
        except Exception as exc:
            logger.debug("请求取消注释协程任务跳过 (%s): %s", task_id, exc)

    async def execute_pipeline_task(self, payload: Dict[str, Any]):
        """执行具体的流水线任务（由 AnnotationQueue 串行/受控派发）"""
        task_id = payload.get("task_id")
        if not task_id or not isinstance(task_id, str):
            logger.error(f"[MANAGER] Invalid task payload, missing task_id: {payload}")
            return

        if annotation_queue.is_cancelled(task_id):
            logger.info("[MANAGER] Task %s was cancelled before pipeline startup, skipping.", task_id)
            annotation_db.mark_cancelled(task_id)
            return

        db_row = annotation_db.get_task(task_id)
        if db_row and db_row.get("status") == "cancelled":
            logger.info("[MANAGER] Task %s is already marked cancelled in DB, skipping.", task_id)
            return

        raw_req = payload.get("req")
        if isinstance(raw_req, dict):
            req = AnnotationRunRequest(**raw_req)
        elif isinstance(raw_req, AnnotationRunRequest):
            req = raw_req
        else:
            logger.error(f"[MANAGER] Invalid task request for {task_id}: {type(raw_req)}")
            return

        task_work_dir = self.results_dir / task_id
        pipeline = AnnotationPipeline(task_id=task_id, work_dir=task_work_dir)
        self._active_pipelines[task_id] = pipeline

        # 双检消除出队后至注册 _active_pipelines 之间的极短竞态取消窗口
        if annotation_queue.is_cancelled(task_id):
            pipeline.cancel()
            annotation_db.mark_cancelled(task_id)
            self._active_pipelines.pop(task_id, None)
            return

        active_tasks = self._get_active_tasks()
        exec_task = asyncio.create_task(pipeline.execute(req))
        active_tasks[task_id] = exec_task
        try:
            await exec_task
        except asyncio.CancelledError:
            pipeline.cancel()
            annotation_db.mark_cancelled(task_id)
            if not exec_task.done():
                exec_task.cancel()
                await asyncio.gather(exec_task, return_exceptions=True)
            cur_task = asyncio.current_task()
            if cur_task is not None and cur_task.cancelling() > 0:
                # 外层 AnnotationQueue._worker_loop 正在随服务关闭而取消，必须向上传播
                raise
            logger.info("[MANAGER] Active annotation pipeline task %s cancelled cleanly.", task_id)
        finally:
            active_tasks.pop(task_id, None)
            self._active_pipelines.pop(task_id, None)

    def cancel_task(self, task_id: str) -> bool:
        """取消排队中、正在运行或数据库残留未完结的注释任务，并立即强杀底层子进程与 WSL 进程组"""
        # 1. 尝试从等待队列中移出（含 DB 孤儿排队任务兜底）
        if annotation_queue.remove_task_from_queue(task_id):
            return True

        # 2. 若正在执行，立即置位终态、触发底层子进程强杀回调并取消执行协程
        if task_id in self._active_pipelines:
            pipeline = self._active_pipelines[task_id]
            annotation_queue.mark_cancelled(task_id)
            annotation_db.mark_cancelled(task_id)
            pipeline._cancelled_notified = True
            pipeline.cancel()
            self._cancel_active_task_handle(task_id)
            broadcaster.broadcast_sync(
                "annotation_cancelled",
                {"task_id": task_id, "status": "cancelled", "message": "注释任务已取消"},
            )
            annotation_queue._schedule_broadcast()
            return True

        if task_id == annotation_queue.current_task_id:
            annotation_queue.mark_cancelled(task_id)
            annotation_db.mark_cancelled(task_id)
            self._cancel_active_task_handle(task_id)
            broadcaster.broadcast_sync(
                "annotation_cancelled",
                {"task_id": task_id, "status": "cancelled", "message": "注释任务已取消"},
            )
            annotation_queue._schedule_broadcast()
            return True

        # 3. DB 兜底：存在非终态历史僵尸任务（queued/pending/running）
        db_task = annotation_db.get_task(task_id)
        if db_task and db_task.get("status") in ("queued", "pending", "running"):
            annotation_queue.mark_cancelled(task_id)
            annotation_db.mark_cancelled(task_id)
            broadcaster.broadcast_sync(
                "annotation_cancelled",
                {"task_id": task_id, "status": "cancelled", "message": "注释任务已取消"},
            )
            annotation_queue._schedule_broadcast()
            return True

        return False

    async def cancel_task_async(self, task_id: str) -> bool:
        """异步取消入口：将可能阻塞的进程树/WSL 查杀下沉至工作线程，并短暂等待活跃协程彻底收口。"""
        exec_task = self._get_active_tasks().get(task_id)
        success = await asyncio.to_thread(self.cancel_task, task_id)
        if success and exec_task is not None and not exec_task.done():
            try:
                await asyncio.wait_for(asyncio.shield(exec_task), timeout=2.0)
            except (asyncio.CancelledError, asyncio.TimeoutError):
                pass
            except Exception as exc:
                logger.debug("等待已取消注释任务收口时捕获异常 (%s): %s", task_id, exc)
        return success

    async def get_queue_status(self) -> Dict[str, Any]:
        """获取当前排队与运行状态快照"""
        return await annotation_queue.get_queue_status()

    def pause_queue(self) -> Dict[str, Any]:
        """挂起注释队列等待中任务派发。"""
        annotation_queue.pause()
        return annotation_queue.get_queue_snapshot()

    def resume_queue(self) -> Dict[str, Any]:
        """恢复注释队列任务派发。"""
        annotation_queue.resume()
        return annotation_queue.get_queue_snapshot()

    def reorder_queue(self, task_ids: List[str]):
        """调整等待队列排队顺序"""
        annotation_queue.reorder_queue(task_ids)

    def list_history(self, limit: int = 200) -> List[Dict[str, Any]]:
        """获取注释历史列表并自动纠正完成态任务与权威排队位次"""
        tasks = annotation_db.list_tasks(limit=limit)
        waiting_ids = annotation_queue.get_waiting_ids()
        active_task_id = getattr(annotation_queue, "_current_task_id", None)

        for t in tasks:
            if t.get("status") == "running" and t.get("progress", 0) >= 100:
                # 正在活跃收尾的任务交由 pipeline._finalize_and_persist 落库，严禁轮询抢写空摘要
                if t.get("task_id") == active_task_id:
                    continue
                disk_summary = self._load_sidecar_json(
                    self.results_dir / str(t["task_id"]) / "summary.json", "summary.json"
                )
                merged_summary = dict(disk_summary) if isinstance(disk_summary, dict) else {}
                if isinstance(t.get("summary"), dict):
                    for k, v in t["summary"].items():
                        if v not in (None, "", {}, []) or k not in merged_summary:
                            merged_summary[k] = v
                t["status"] = "completed"
                t["summary"] = merged_summary
                try:
                    annotation_db.mark_completed(
                        task_id=t["task_id"],
                        summary=merged_summary,
                        files=t.get("files") or {},
                        safety_audit=t.get("safety_audit"),
                        checkv=t.get("checkv"),
                    )
                except Exception as _exc:
                    logger.warning("注释历史任务状态同步至 DB 失败: %s", _exc)
            elif t.get("status") in ("queued", "pending"):
                if t["task_id"] in waiting_ids:
                    t["position"] = waiting_ids.index(t["task_id"]) + 1
                else:
                    t["position"] = 1
        return tasks

    @staticmethod
    def _load_sidecar_json(path: Path, desc: str) -> Any:
        if not path.exists():
            return None
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as exc:
            logger.warning("读取 %s 失败 (%s): %s", desc, path.name, exc)
            return None

    @staticmethod
    def _refresh_cds_summary(
        summary: Dict[str, Any],
        features: List[Dict[str, Any]],
        primary_checkv: Any,
    ) -> None:
        ann_cnt = 0
        hypo_cnt = 0
        cds_cnt = 0
        rbp_cnt = 0
        cat_dist: Dict[str, int] = {}
        engine_contrib: Dict[str, int] = {}
        for feat in features:
            if feat.get("feature_type") != "CDS":
                continue
            cds_cnt += 1
            if feat.get("is_rbp"):
                rbp_cnt += 1
            if AnnotationFuser.is_unannotated(feat.get("product")):
                hypo_cnt += 1
            else:
                ann_cnt += 1
            cat = feat.get("category") or "Other Functional"
            cat_dist[cat] = cat_dist.get(cat, 0) + 1
            eng = feat.get("source_engine") or "Pharokka"
            engine_contrib[eng] = engine_contrib.get(eng, 0) + 1
        summary["cds_count"] = cds_cnt
        summary["total_features"] = len(features)
        summary["annotated_count"] = ann_cnt
        summary["hypothetical_count"] = hypo_cnt
        summary["rbp_count"] = rbp_cnt
        summary["category_distribution"] = cat_dist
        summary["engine_contributions"] = engine_contrib
        if isinstance(primary_checkv, dict):
            summary.setdefault("checkv_quality", primary_checkv.get("checkv_quality"))
            summary.setdefault("checkv_completeness", primary_checkv.get("completeness"))
            summary.setdefault("checkv_contamination", primary_checkv.get("contamination"))

    @staticmethod
    def _load_gbk_preview(task_work_dir: Path, task_id: str) -> str:
        gbk_file = task_work_dir / f"{task_id}.gbk"
        if not gbk_file.exists():
            gbk_candidates = list(task_work_dir.glob("*.gbk")) + list(task_work_dir.glob("*/*.gbk"))
            if gbk_candidates:
                gbk_file = gbk_candidates[0]
        if not gbk_file.exists() or gbk_file.stat().st_size >= 50 * 1024 * 1024:
            return ""
        try:
            with open(gbk_file, "r", encoding="utf-8", errors="ignore") as f:
                return f.read()
        except Exception as exc:
            logger.error("Failed to read GBK file (%s): %s", gbk_file, exc)
            return ""

    def get_task_result(self, task_id: str) -> Optional[Dict[str, Any]]:
        """获取指定任务的详细结果数据（仅在任务已为 completed 时回填摘要，严禁只读查询篡改状态）"""
        task = annotation_db.get_task(task_id)
        if not task:
            return None

        # 性能优化：若任务处于排队或等待状态，无需扫描磁盘，直接返回状态
        if task.get("status") in ("queued", "pending"):
            waiting_ids = annotation_queue.get_waiting_ids()
            task["position"] = waiting_ids.index(task_id) + 1 if task_id in waiting_ids else 1
            task["features"] = []
            task["feature_count"] = 0
            task["gbk_content"] = ""
            task["work_dir"] = str((self.results_dir / task_id).resolve())
            return task

        task_work_dir = self.results_dir / task_id
        loaded_features = self._load_sidecar_json(task_work_dir / "features.json", "features.json")
        features = loaded_features if isinstance(loaded_features, list) else []

        safety_audit = task.get("safety_audit") or self._load_sidecar_json(
            task_work_dir / "safety_audit.json", "生物安全审计结果"
        )
        if safety_audit:
            task["safety_audit"] = safety_audit

        checkv_data = task.get("checkv") or self._load_sidecar_json(
            task_work_dir / "checkv_result.json", "CheckV 评估结果"
        )
        if checkv_data:
            task["checkv"] = checkv_data

        primary_checkv = checkv_data.get("primary") if isinstance(checkv_data, dict) else None
        summary = task.get("summary")
        if not isinstance(summary, dict):
            summary = {}
            task["summary"] = summary

        # 若 DB 摘要缺失核心基因组指标（例如历史竞态覆盖导致归零），自动从磁盘 summary.json 自愈补全
        if not summary.get("total_length") or not summary.get("cds_count"):
            disk_summary = self._load_sidecar_json(task_work_dir / "summary.json", "summary.json")
            if isinstance(disk_summary, dict):
                for key, val in disk_summary.items():
                    if key not in summary or summary.get(key) in (None, "", 0, 0.0, {}, []):
                        summary[key] = val

        checkv_quality = summary.get("checkv_quality")
        if not checkv_quality and isinstance(primary_checkv, dict):
            checkv_quality = primary_checkv.get("checkv_quality")
        task["checkv_quality"] = checkv_quality

        if features and isinstance(summary, dict):
            self._refresh_cds_summary(summary, features, primary_checkv)
            # 严格守卫：仅当任务状态本身为 completed 时才允许刷新持久化摘要，防止 running/failed/cancelled 被误改写
            if task.get("status") == "completed":
                try:
                    annotation_db.mark_completed(
                        task_id=task_id,
                        summary=summary,
                        files=task.get("files") or {},
                        safety_audit=safety_audit,
                        checkv=checkv_data,
                    )
                except Exception as exc:
                    logger.warning("回填注释结果摘要至 DB 失败: %s", exc)

        task["features"] = features
        task["feature_count"] = len(features)
        task["gbk_content"] = self._load_gbk_preview(task_work_dir, task_id)
        task["work_dir"] = str(task_work_dir.resolve())
        return task

    def _rebuild_ffn_if_needed(self, task_work_dir: Path) -> Optional[Path]:
        """当历史任务未生成核酸 FASTA 或为 0 字节时，自动提取原序列补全"""
        try:
            from Bio import SeqIO
            from Bio.Seq import Seq
            
            input_fasta = task_work_dir / "input_sequence.fasta"
            features_json = task_work_dir / "features.json"
            if not input_fasta.exists() or not features_json.exists():
                return None

            records = list(SeqIO.parse(str(input_fasta), "fasta"))
            if not records:
                return None
            record_seq_map = {r.id: str(r.seq) for r in records if r.seq is not None}
            default_seq = str(records[0].seq) if records[0].seq is not None else ""

            with open(features_json, "r", encoding="utf-8") as f:
                features_data = json.load(f)

            target_ffn = task_work_dir / "ANNO.ffn"
            written_count = 0
            with open(target_ffn, "w", encoding="utf-8") as f:
                for feat in features_data:
                    nuc_seq = feat.get("nucleotide_seq")
                    start = feat.get("start", 0)
                    end = feat.get("end", 0)
                    strand = feat.get("strand", "+")
                    c_id = feat.get("contig_id", "")
                    
                    if not nuc_seq:
                        parent_seq = record_seq_map.get(c_id, default_seq)
                        if parent_seq and start > 0 and end <= len(parent_seq) and start <= end:
                            extracted = parent_seq[start - 1 : end]
                            if strand == "-":
                                nuc_seq = str(Seq(extracted).reverse_complement())
                            else:
                                nuc_seq = extracted

                    if nuc_seq:
                        lt = feat.get("locus_tag") or feat.get("id") or "gene"
                        prod = feat.get("product") or "hypothetical protein"
                        f.write(f">{lt} {prod} [location={start}..{end}({strand})]\n{nuc_seq}\n")
                        written_count += 1

            return target_ffn if written_count > 0 else None
        except Exception as e:
            logger.warning(f"自动修复核酸 ffn 失败: {e}")
            return None

    def get_task_file_path(self, task_id: str, file_type: str) -> Optional[Path]:
        """获取指定任务的产物物理文件路径，支持非空文件查找与自动补全"""
        task_work_dir = self.results_dir / task_id
        if not task_work_dir.exists():
            return None

        # 根据扩展名查找
        ext_map = {
            "gbk": "*.gbk",
            "gff": "*.gff",
            "faa": "*.faa",
            "ffn": "*.ffn",
            "tsv": "*.tsv",
            "json": "summary.json"
        }
        pattern = ext_map.get(file_type.lower(), f"*.{file_type.lower()}")
        
        # 1. 优先查找根目录下非空文件
        root_matches = [p for p in task_work_dir.glob(pattern) if p.is_file()]
        non_empty_root = [p for p in root_matches if p.stat().st_size > 0]
        if non_empty_root:
            return non_empty_root[0]

        # 2. 若根目录下为空或不存在，在子目录查找非空文件
        sub_matches = [p for p in task_work_dir.glob(f"*/{pattern}") if p.is_file() and p.stat().st_size > 0]
        if sub_matches:
            return sub_matches[0]

        # 3. 特殊针对 ffn 检查点修复
        if file_type.lower() == "ffn":
            rebuilt = self._rebuild_ffn_if_needed(task_work_dir)
            if rebuilt and rebuilt.exists() and rebuilt.stat().st_size > 0:
                return rebuilt

        # 4. 兜底回退
        if root_matches:
            return root_matches[0]
        all_matches = list(task_work_dir.glob(pattern)) + list(task_work_dir.glob(f"*/{pattern}"))
        if all_matches:
            return all_matches[0]
        return None

    def delete_task(self, task_id: str) -> bool:
        """删除任务（含结果目录与数据库记录；若运行中先完整中止底层进程）"""
        self.cancel_task(task_id)
        self._active_pipelines.pop(task_id, None)

        # 2. 清理数据库
        annotation_db.delete_task(task_id)

        # 3. 清理物理目录
        task_work_dir = self.results_dir / task_id
        if task_work_dir.exists():
            try:
                shutil.rmtree(task_work_dir, ignore_errors=True)
            except Exception as e:
                logger.error(f"Failed to delete directory {task_work_dir}: {e}")
        return True


def get_annotation_manager() -> AnnotationManager:
    return AnnotationManager()
