# -*- coding: utf-8 -*-
"""
AssemblyManager - 基因组组装管理器
基于 NGCS (Neural Genome Coordinate System) 组装引擎，提供基因组拼接与指标解析服务。
"""

import asyncio
import json
import math
import time
import logging
from pathlib import Path
from typing import Dict, Any, Optional

from .core.base import PipelineContext
from .steps.assembler import AssemblerStep
from .steps.phage_postprocess_step import PhagePostprocessStep
from .steps.phage_preprocess_step import PhagePreprocessStep
from .utils.file_handler import AssemblyFileHandler
from src.core.broadcaster import broadcaster
from src.core.assembly_db import assembly_db
from src.core.bio_services.checkv_service import run_checkv_quality


class AssemblyManager:
    """
    基因组组装管理器
    负责 NGCS 组装流程调度与任务生命周期管理
    """
    def __init__(self, project_root: Path):
        self.project_root = project_root
        self.logger = logging.getLogger("Assembly.Manager")
        self.results_base = project_root / "results" / "assembly"
        self.results_base.mkdir(parents=True, exist_ok=True)
        self.file_handler = AssemblyFileHandler()
        
        # 活跃任务追踪 (用于强制停止)
        self.active_steps: Dict[str, Any] = {}

    @staticmethod
    def _resolve_pipeline_duration(raw_elapsed: float, stats: Dict[str, Any]) -> float:
        """计算流水线实际运行耗时；缓存跳过导致实测极短时复用 manifest 记录耗时。"""
        safe_elapsed = max(0.0, float(raw_elapsed))
        manifest_dur = stats.get("duration_seconds")
        if (
            safe_elapsed < 0.05
            and not isinstance(manifest_dur, bool)
            and isinstance(manifest_dur, (int, float))
            and math.isfinite(float(manifest_dur))
            and float(manifest_dur) > 0.0
        ):
            return round(float(manifest_dur), 2)
        return round(safe_elapsed, 2) if safe_elapsed >= 0.01 else round(safe_elapsed, 4)

    @staticmethod
    def _build_persisted_results(stats: Dict[str, Any]) -> Dict[str, Any]:
        """构建落盘至 assembly_tasks.results 的标准化指标摘要。"""
        total_len = int(stats.get("total_length", 0) or 0)
        n50_val = int(stats.get("n50", 0) or 0)
        max_len = int(stats.get("max_contig_length", 0) or 0)
        effective_max = max_len if max_len > 0 else (n50_val if n50_val > 0 else total_len)
        persisted: Dict[str, Any] = {
            "total_length": total_len,
            "contigs": int(stats.get("contigs", 0) or 0),
            "n50": n50_val,
            "gc_percent": float(stats.get("gc_percent", 0.0) or 0.0),
            "is_circular": bool(stats.get("is_circular", False)),
            "avg_depth": float(stats.get("avg_depth", 0.0) or 0.0),
            "max_contig_length": effective_max,
        }
        if stats.get("engine"):
            persisted["engine"] = str(stats["engine"])
        if stats.get("engine_version"):
            persisted["engine_version"] = str(stats["engine_version"])
        return persisted

    def stop_task(self, task_id: str) -> Optional[str]:
        """强制停止指定任务"""
        target_id = task_id
        if task_id == "current":
            running_tasks = [t for t in assembly_db.get_incomplete_tasks() if t.get('status') == 'running']
            if running_tasks:
                target_id = running_tasks[-1]['id']
            elif self.active_steps:
                target_id = list(self.active_steps.keys())[-1]
            else:
                self.logger.warning("尝试停止 'current' 任务，但无运行中的任务。")
                return None

        # 1. 标记数据库状态为 ABORTED
        assembly_db.update_task_progress(target_id, "ABORTED", 0, "aborted")
        
        # 2. 终止本地进程
        if target_id in self.active_steps:
            step = self.active_steps[target_id]
            self.logger.warning(f"正在强制停止组装任务: {target_id}")
            if hasattr(step, 'context'):
                step.context.is_aborted = True
            if hasattr(step, 'runner'):
                step.runner.terminate()
            self.active_steps.pop(target_id, None)

        return target_id

    async def run_pipeline(self, 
                           task_id: Optional[str], 
                           sample_type: str,
                           r1_input: str, 
                           r2_input: Optional[str] = None, 
                           long_reads_input: Optional[str] = None,
                           config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """
        NGCS 基因组拼接流水线主调度入口
        """
        config = config or {}
        task_id = task_id or f"Assembly_{int(time.time())}"
        task_dir = self.results_base / task_id
        task_dir.mkdir(parents=True, exist_ok=True)

        engine_name = str(
            (config.get("params") or {}).get("engine")
            if isinstance(config.get("params"), dict)
            else ""
        ).strip().lower() or str(config.get("engine") or "ngcs").strip().lower()
        engine_tag = "SPAdes" if engine_name == "spades" else "NGCS"
        self.logger.info(f"启动 {engine_tag} 基因组组装任务: {task_id} | 样本类型: {sample_type}")

        # 1. 确保数据库初始任务记录存在；若在派发前已被取消则直接中止
        existing = assembly_db.get_task(task_id)
        if existing and existing.get("status") in ("aborted", "cancelled"):
            self.logger.info(f"任务 {task_id} 在启动前已取消，跳过执行")
            return {"status": "aborted", "task_id": task_id}
        if not existing:
            sample_name = config.get("name") or task_id
            tech_val = config.get("tech") or "NGS"
            assembly_db.create_task(task_id, sample_name, task_id, sample_type, tech_val, config)

        # 2. 检查输入数据完整性
        r1_path = Path(r1_input) if r1_input else None
        r2_path = Path(r2_input) if r2_input else None
        long_reads_path = Path(long_reads_input) if long_reads_input else None

        if not r1_path or not r1_path.exists():
            err_msg = f"输入测序数据 R1 不存在: {r1_input}"
            self.logger.error(err_msg)
            assembly_db.update_task_progress(task_id, "ERROR", 0, "failed", error=err_msg)
            return {"status": "error", "message": err_msg}

        # 2. 初始化上下文与实际运行计时起点（不计排队等待时长）
        pipeline_started_mono = time.monotonic()
        ctx = PipelineContext(task_id, task_dir, config)
        ctx.update("r1", r1_path)
        if r2_path and r2_path.exists():
            ctx.update("r2", r2_path)
        if long_reads_path and long_reads_path.exists():
            ctx.update("long_reads", long_reads_path)

        # 3. 实例化核心组装器
        assembler = AssemblerStep(ctx)
        self.active_steps[task_id] = assembler

        # 单调递增保护锁：记录当前任务已报告的最大进度，防止回退；终态后拒绝再发 running
        current_max_progress = 0.0
        is_finalized = False

        # 进度与状态广播回调 (线程安全派发，单调递增保护；中止态或终态直接忽略)
        def on_step_progress(progress_val: float, desc_text: Optional[str] = None):
            nonlocal current_max_progress
            if is_finalized or getattr(ctx, "is_aborted", False):
                return
            desc = desc_text or "计算中..."
            clamped_progress = min(99.0, float(progress_val))
            safe_progress = max(current_max_progress, clamped_progress)
            current_max_progress = safe_progress

            self.logger.info(f"[{task_id}] 组装进度: {safe_progress:.1f}% - {desc}")
            assembly_db.update_task_progress(task_id, desc, safe_progress, "running")
            # 广播到前端 WebSocket (线程安全，支持从工作线程直接广播)
            broadcaster.broadcast_sync("assembly_progress", {
                "task_id": task_id,
                "step": desc,
                "progress": safe_progress,
                "status": "running"
            })

        # 实时底层输出日志广播回调
        def on_step_log(log_line: str):
            print(f"[{engine_tag}] {log_line}", flush=True)
            broadcaster.broadcast_sync("assembly_log", {
                "task_id": task_id,
                "line": log_line,
                "timestamp": time.time()
            })

        assembler.on_progress = on_step_progress
        assembler.on_log = on_step_log

        try:
            raw_params = config.get("params")
            params: Dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}
            if params.get("enable_host_filter") or params.get("enable_depth_downsample"):
                pre_step = PhagePreprocessStep(ctx)
                pre_step.on_progress = on_step_progress
                pre_step.on_log = on_step_log
                await pre_step.execute()

            if current_max_progress < 5.0:
                current_max_progress = 5.0
                assembly_db.update_task_progress(task_id, "准备测序数据与组装环境...", 5, "running")
            success = await assembler.execute()

            if getattr(ctx, "is_aborted", False):
                is_finalized = True
                self.logger.warning(f"任务 {task_id} 已被用户中止")
                assembly_db.update_task_progress(task_id, "ABORTED", 0, "aborted")
                return {"status": "aborted", "task_id": task_id}

            if success:
                asm_fasta = ctx.get("assembly_fasta")
                stats = dict(ctx.get("assembly_stats") or {})
                self.logger.info(f"任务 {task_id} 组装成功完成! 产物: {asm_fasta} | 指标: {stats}")

                post_report: Optional[Dict[str, Any]] = None
                is_phage_or_virus = sample_type.upper() in ("PHAGE", "VIRUS")
                if is_phage_or_virus and params.get("enable_phage_postprocess", True) and asm_fasta:
                    try:
                        post_step = PhagePostprocessStep(ctx)
                        post_step.on_progress = on_step_progress
                        post_step.on_log = on_step_log
                        await post_step.execute()
                        raw_post_report = ctx.get("phage_postprocess_report")
                        if isinstance(raw_post_report, dict) and not raw_post_report.get("skipped"):
                            post_report = raw_post_report
                    except Exception as pp_exc:
                        self.logger.warning(f"任务 {task_id} 噬菌体后置精修失败（保留原始组装产物）: {pp_exc}")

                std_fasta_path = ctx.get("standardized_fasta")
                if std_fasta_path and Path(std_fasta_path).is_file():
                    stats["standardized_fasta"] = str(std_fasta_path)

                if post_report is not None:
                    circ_info = post_report.get("circularity") or {}
                    dtr_info = post_report.get("dtr_itr") or {}
                    pkg_info = post_report.get("packaging") or {}
                    reor_info = post_report.get("reorientation") or {}
                    # 以噬菌体后置校验结果同步环化状态，避免 CheckV 与入库指标脱节
                    if "verified_circular" in circ_info:
                        stats["is_circular"] = bool(circ_info["verified_circular"])
                    stats["phage_postprocess"] = {
                        "primary_contig": post_report.get("primary_contig"),
                        "primary_length_bp": post_report.get("primary_length_bp"),
                        "core_length_bp": circ_info.get("core_length_bp"),
                        "verified_circular": bool(circ_info.get("verified_circular", False)),
                        "circular_method": circ_info.get("method"),
                        "spanning_reads": int(circ_info.get("spanning_reads") or 0),
                        "spanning_pairs": int(circ_info.get("spanning_pairs") or 0),
                        "dtr_len": int(dtr_info.get("dtr_len") or 0),
                        "itr_len": int(dtr_info.get("itr_len") or 0),
                        "packaging_strategy": pkg_info.get("strategy"),
                        "packaging_confidence": pkg_info.get("confidence"),
                        "rotated_contigs": int(reor_info.get("rotated_contigs") or 0),
                        "reorient_method": reor_info.get("method"),
                        "standardized_fasta": stats.get("standardized_fasta"),
                    }

                checkv_input_fasta = stats.get("standardized_fasta") or asm_fasta
                if (
                    is_phage_or_virus
                    and config.get("enable_checkv", True)
                    and checkv_input_fasta
                ):
                    asm_fasta_path = Path(checkv_input_fasta)
                    if asm_fasta_path.is_file():
                        try:
                            cv_res = await asyncio.to_thread(
                                run_checkv_quality,
                                asm_fasta_path,
                                task_dir / "checkv_res",
                            )
                            if cv_res.available and cv_res.primary is not None:
                                cv_dict = cv_res.to_dict()
                                (task_dir / "checkv_summary.json").write_text(
                                    json.dumps(cv_dict, ensure_ascii=False, indent=2),
                                    encoding="utf-8",
                                )
                                stats["checkv"] = cv_dict["primary"]
                                self.logger.info(
                                    "任务 %s CheckV 评估完成 (%s): quality=%s completeness=%s contamination=%s",
                                    task_id,
                                    cv_res.status,
                                    cv_res.primary.checkv_quality,
                                    cv_res.primary.completeness,
                                    cv_res.primary.contamination,
                                )
                            else:
                                self.logger.warning(
                                    "任务 %s CheckV 评估未产出结果 (status=%s): %s",
                                    task_id,
                                    cv_res.status,
                                    cv_res.reason or "未知原因",
                                )
                        except Exception as cv_exc:
                            self.logger.warning(f"任务 {task_id} CheckV 评估失败（不影响组装结果）: {cv_exc}")

                is_finalized = True
                duration_seconds = self._resolve_pipeline_duration(
                    time.monotonic() - pipeline_started_mono,
                    stats,
                )
                stats["duration_seconds"] = duration_seconds
                persisted_results = self._build_persisted_results(stats)
                assembly_db.finalize_task(
                    task_id,
                    "completed",
                    results=persisted_results,
                    duration_seconds=duration_seconds,
                    last_step="COMPLETED",
                )

                # 广播成功事件
                await broadcaster.broadcast("assembly_progress", {
                    "task_id": task_id,
                    "step": "组装完成",
                    "progress": 100,
                    "status": "success",
                    "stats": stats,
                    "duration_seconds": duration_seconds,
                    "fasta_path": str(asm_fasta) if asm_fasta else None
                })

                return {
                    "status": "success",
                    "task_id": task_id,
                    "stats": stats,
                    "duration_seconds": duration_seconds,
                    "fasta_path": str(asm_fasta) if asm_fasta else None
                }
            else:
                is_finalized = True
                err_msg = assembler.last_error or f"{engine_tag} 组装未产生有效产物"
                self.logger.error(f"任务 {task_id} 组装失败: {err_msg}")
                assembly_db.update_task_progress(task_id, "FAILED", 0, "failed", error=err_msg)
                
                await broadcaster.broadcast("assembly_progress", {
                    "task_id": task_id,
                    "step": f"组装失败: {err_msg}",
                    "progress": 0,
                    "status": "failed",
                    "error": err_msg
                })

                return {"status": "error", "message": err_msg, "task_id": task_id}

        except Exception as e:
            is_finalized = True
            self.logger.error(f"任务 {task_id} 执行异常: {e}", exc_info=True)
            assembly_db.update_task_progress(task_id, "ERROR", 0, "failed", error=str(e))
            return {"status": "error", "message": str(e), "task_id": task_id}

        finally:
            self.active_steps.pop(task_id, None)
