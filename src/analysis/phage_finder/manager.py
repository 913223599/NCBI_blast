# -*- coding: utf-8 -*-
"""
前噬菌体与噬菌体智能发现工作台管理器

负责任务提交、输入验证与持久化、异步调度执行、V4.2 模型与蛋白门控调度、
显存生命周期控制、扫描结果与区域微基因组 GBK 检索以及安全删除。
"""
from __future__ import annotations

import asyncio
import json
import logging
import secrets
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from starlette.concurrency import run_in_threadpool

from ...core.bio_runtime.gpu_lease import acquire_gpu_owner, register_gpu_owner, release_gpu_owner
from ...core.bio_services.checkv_service import run_checkv_quality
from ...core.broadcaster import broadcaster
from ...phage_discovery.inference.protein_gate import evaluate_regions_with_protein_gate
from .db import phage_discovery_db
from .exporter import (
    attach_checkv_to_export,
    build_contig_overlay_gbk,
    export_scan_artifacts,
    filter_selected_contigs,
    inspect_sequences,
    load_sequences_with_annotations,
    load_sequences_with_meta,
    scan_directory_genome_files,
)
from .model_registry import (
    PROJECT_ROOT,
    _resolve_user_path,
    detect_compute_environment,
    discover_available_models,
    get_safe_workers,
    resolve_model_dir,
    resolve_protein_gate_resources,
    save_phage_discovery_config,
)
from .queue import phage_discovery_queue, release_gpu_memory
from .types import PhageScanBatchRunRequest, PhageScanRunRequest

# 为测试 monkeypatch 预留模块级占位符；实际运行按需懒加载，避免 FastAPI 启动时强依赖 PyTorch
GenomeScanner: Any = None
load_judge_ensemble_bundle: Any = None
ScanResult: Any = None
UnifiedPhageModel: Any = None

logger = logging.getLogger("PhageDiscoveryManager")


STREAMING_BP_THRESHOLD: int = 10_000_000


def should_use_streaming_scan(total_bp: int, has_source_fasta: bool) -> bool:
    """大体积输入（>10 Mbp）且具备源 FASTA 时自动启用分片落盘与断点续跑模式，防内存 OOM。"""
    return bool(has_source_fasta and total_bp > STREAMING_BP_THRESHOLD)


def _write_streaming_target_fasta(target_seqs: Dict[str, str], target_path: Path) -> Path:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    with open(target_path, "w", encoding="utf-8") as fh:
        for cid, seq in target_seqs.items():
            fh.write(f">{cid}\n")
            for idx in range(0, len(seq), 80):
                fh.write(seq[idx : idx + 80] + "\n")
    return target_path


class PhageDiscoveryManager:
    """单例管理前噬菌体发现工作台全生命周期。"""

    def __init__(self, project_root: Path = PROJECT_ROOT):
        self.project_root = Path(project_root)
        self.results_root = self.project_root / "results" / "phage_discovery"
        self.results_root.mkdir(parents=True, exist_ok=True)
        self.db = phage_discovery_db
        self.queue = phage_discovery_queue
        self.queue.set_executor(self.execute_pipeline_task)
        self._model_cache_lock = threading.RLock()
        self._cached_model_key: Optional[Tuple[Any, ...]] = None
        self._cached_scanner: Any = None
        self._cached_judge_bundle: Optional[Dict[str, Any]] = None
        register_gpu_owner("phage_discovery", self.release_cached_models)

    def release_cached_models(self) -> None:
        """卸载队列保活缓存的 DNA 底座与 UnifiedJudge 模型并释放显存。"""
        with self._model_cache_lock:
            had_cache = (
                self._cached_scanner is not None
                or self._cached_judge_bundle is not None
                or self._cached_model_key is not None
            )
            self._cached_scanner = None
            self._cached_judge_bundle = None
            self._cached_model_key = None
        if had_cache:
            logger.info("已卸载前噬菌体扫描常驻模型权重并回收 GPU 显存")
            release_gpu_memory()

    def _has_queued_followup(self) -> bool:
        try:
            if getattr(self.queue, "is_paused", False):
                return False
            snap = self.queue.get_queue_snapshot()
            return int(snap.get("queued_count") or 0) > 0
        except Exception:
            return False

    def _acquire_runtime_models(
        self,
        *,
        model_info: Dict[str, Any],
        resolved_dev: str,
        workers: int,
        blast_db_path: Optional[Path],
        blastp_bin: str,
        seed_thr: float,
        ext_thr: float,
        sub_thr: float,
        merge_gap: int,
        min_len: int,
        plateau_min_w: int,
        plateau_sec_thr: Optional[float],
    ) -> Tuple[Any, Optional[Dict[str, Any]], bool]:
        """按队列保活策略加载或复用显存中的 DNA 底座与 UnifiedJudge 权重。"""
        if resolved_dev == "cuda":
            acquire_gpu_owner("phage_discovery")

        use_unified = bool(model_info.get("has_unified_judge"))
        uni_root_raw = str(model_info.get("unified_models_root") or "").strip()
        uni_root = (
            Path(uni_root_raw)
            if uni_root_raw
            else (Path(str(model_info["unified_judge_dir"])).parent if use_unified else None)
        )
        # 仅在真实模型类未被单测 monkeypatch 时启用常驻缓存，避免干扰隔离单测
        can_cache = GenomeScanner is None and load_judge_ensemble_bundle is None
        cache_key = (
            str(model_info["path"]),
            str(uni_root) if uni_root is not None else "",
            resolved_dev,
            str(blast_db_path) if blast_db_path is not None else "",
            blastp_bin,
        )

        if can_cache:
            with self._model_cache_lock:
                if (
                    self._cached_model_key == cache_key
                    and self._cached_scanner is not None
                    and (not use_unified or self._cached_judge_bundle is not None)
                ):
                    scanner = self._cached_scanner
                    # 刷新本次任务解码阈值与并发参数
                    for attr, val in (
                        ("workers", workers),
                        ("seed_threshold", seed_thr),
                        ("extend_threshold", ext_thr),
                        ("sub_threshold", sub_thr),
                        ("merge_gap_bp", merge_gap),
                        ("min_region_bp", min_len),
                        ("plateau_min_windows", plateau_min_w),
                        ("plateau_second_threshold", plateau_sec_thr),
                    ):
                        if hasattr(scanner, attr):
                            setattr(scanner, attr, val)
                    return scanner, self._cached_judge_bundle, True

        scanner_cls = GenomeScanner
        if scanner_cls is None:
            from ...phage_discovery.inference.scanner import GenomeScanner as _RealGenomeScanner

            scanner_cls = _RealGenomeScanner

        scanner = scanner_cls.from_model_dir(
            Path(str(model_info["path"])),
            blast_db=blast_db_path,
            blastp_bin=blastp_bin,
            workers=workers,
            device=resolved_dev,
            seed_threshold=seed_thr,
            extend_threshold=ext_thr,
            sub_threshold=sub_thr,
            merge_gap_bp=merge_gap,
            min_region_bp=min_len,
            plateau_min_windows=plateau_min_w,
            plateau_second_threshold=plateau_sec_thr,
        )

        judge_bundle: Optional[Dict[str, Any]] = None
        if use_unified and uni_root is not None:
            load_bundle_fn = load_judge_ensemble_bundle
            if load_bundle_fn is None:
                from ...phage_discovery.inference.judge_region_refiner import (
                    load_judge_ensemble_bundle as _real_load_judge_ensemble_bundle,
                )

                load_bundle_fn = _real_load_judge_ensemble_bundle
            judge_bundle = load_bundle_fn(
                uni_root,
                device=resolved_dev,
                prefer_unified=True,
            )

        if can_cache:
            with self._model_cache_lock:
                self._cached_model_key = cache_key
                self._cached_scanner = scanner
                self._cached_judge_bundle = judge_bundle
        return scanner, judge_bundle, False

    async def initialize_queue_worker(self) -> None:
        await self.queue.start()

    def get_capabilities(self) -> Dict[str, Any]:
        """返回当前环境可用的 V4.2 模型、计算设备及可选蛋白门控库配置状态。"""
        models = discover_available_models(self.project_root)
        env = detect_compute_environment()
        gate = resolve_protein_gate_resources(project_root=self.project_root)
        return {
            "models": models,
            "compute": env,
            "protein_gate": gate,
            "has_model": len(models) > 0,
        }

    def update_config(
        self,
        *,
        models_root: Optional[str] = None,
        default_model_dir: Optional[str] = None,
        blast_db: Optional[str] = None,
    ) -> Dict[str, Any]:
        updated = save_phage_discovery_config(
            models_root=models_root,
            default_model_dir=default_model_dir,
            blast_db=blast_db,
            project_root=self.project_root,
        )
        return {
            "config": updated,
            "capabilities": self.get_capabilities(),
        }

    def inspect_input(
        self,
        fasta_path: Optional[str] = None,
        fasta_content: Optional[str] = None,
    ) -> Dict[str, Any]:
        return inspect_sequences(
            fasta_path=fasta_path,
            fasta_content=fasta_content,
            project_root=self.project_root,
        )

    def scan_directory(
        self,
        directory_path: str,
        *,
        recursive: bool = True,
        max_files: int = 500,
    ) -> Dict[str, Any]:
        return scan_directory_genome_files(
            directory_path=directory_path,
            recursive=recursive,
            max_files=max_files,
            project_root=self.project_root,
        )

    async def submit_batch_tasks(self, req: PhageScanBatchRunRequest) -> Dict[str, Any]:
        """将目录扫描得到的多个基因组文件依次提交至异步扫描队列。"""
        if not req.files:
            raise ValueError("批量提交的文件清单不能为空")

        # 提前一次性校验模型与蛋白门控依赖，避免逐条重复失败
        resolve_model_dir(
            model_id=req.model_id,
            custom_model_dir=req.custom_model_dir,
            project_root=self.project_root,
        )
        if req.apply_protein_gate:
            gate_resources = resolve_protein_gate_resources(
                custom_blast_db=req.blast_db,
                project_root=self.project_root,
            )
            if not gate_resources.get("ready"):
                raise ValueError(
                    "已勾选 BLASTp 标志蛋白门控，但未检测到可用的 blastp 可执行文件或噬菌体蛋白参考库。"
                    "请配置蛋白库路径或关闭蛋白门控后重跑。"
                )

        prefix = str(req.task_name_prefix or "").strip()
        seen_paths: set[str] = set()
        submitted_tasks: List[Dict[str, Any]] = []
        errors: List[Dict[str, str]] = []

        for item in req.files:
            raw_path = str(item.fasta_path or "").strip()
            if not raw_path:
                continue
            resolved = _resolve_user_path(raw_path, self.project_root)
            dedup_key = str(resolved).lower() if resolved is not None else raw_path.lower()
            if dedup_key in seen_paths:
                continue
            seen_paths.add(dedup_key)

            if resolved is None or not resolved.is_file():
                errors.append({"fasta_path": raw_path, "error": f"文件不存在: {raw_path}"})
                continue

            base_name = str(item.task_name or "").strip() or f"{resolved.stem}_PhageScan"
            task_name = f"{prefix}_{base_name}" if prefix else base_name
            single_req = PhageScanRunRequest(
                task_name=task_name,
                fasta_path=str(resolved),
                model_id=req.model_id,
                custom_model_dir=req.custom_model_dir,
                device=req.device,
                workers=req.workers,
                apply_protein_gate=req.apply_protein_gate,
                blast_db=req.blast_db,
                enable_checkv=req.enable_checkv,
                seed_threshold=req.seed_threshold,
                extend_threshold=req.extend_threshold,
                sub_threshold=req.sub_threshold,
                plateau_min_windows=req.plateau_min_windows,
                plateau_second_threshold=req.plateau_second_threshold,
                merge_gap_bp=req.merge_gap_bp,
                min_region_bp=req.min_region_bp,
                metadata={**dict(req.metadata), "batch_source": True},
            )
            try:
                res = await self.submit_task(single_req)
                submitted_tasks.append({**res, "task_name": task_name, "fasta_path": str(resolved)})
            except Exception as exc:
                logger.warning("批量提交文件失败 (%s): %s", resolved, exc)
                errors.append({"fasta_path": str(resolved), "error": str(exc)})

        if not submitted_tasks and errors:
            raise ValueError(f"所有文件均提交失败: {errors[0]['error']}")

        return {
            "submitted_count": len(submitted_tasks),
            "failed_count": len(errors),
            "tasks": submitted_tasks,
            "errors": errors,
            "message": f"已批量加入扫描队列 ({len(submitted_tasks)} 个任务)",
        }

    async def submit_task(self, req: PhageScanRunRequest) -> Dict[str, Any]:
        if not req.fasta_path and not (req.fasta_content and req.fasta_content.strip()):
            raise ValueError("必须提供基因组文件路径或粘贴的 FASTA/GenBank 序列文本")

        # 提前解析确认存在可用的 V4.2 模型
        model_info = resolve_model_dir(
            model_id=req.model_id,
            custom_model_dir=req.custom_model_dir,
            project_root=self.project_root,
        )

        # 提前校检蛋白门控依赖（仅当用户开启时要求）
        gate_resources: Dict[str, Any] = {}
        if req.apply_protein_gate:
            gate_resources = resolve_protein_gate_resources(
                custom_blast_db=req.blast_db,
                project_root=self.project_root,
            )
            if not gate_resources.get("ready"):
                raise ValueError(
                    "已勾选 BLASTp 标志蛋白门控，但未检测到可用的 blastp 可执行文件或噬菌体蛋白参考库。"
                    "请配置蛋白库路径或关闭蛋白门控后重跑。"
                )

        env = detect_compute_environment()
        requested_dev = (req.device or "auto").lower()
        if requested_dev == "auto":
            resolved_dev = env["default_device"]
        elif requested_dev == "cuda" and not env["cuda_available"]:
            resolved_dev = "cpu"
        elif requested_dev in {"cuda", "cpu"}:
            resolved_dev = requested_dev
        else:
            resolved_dev = env["default_device"]

        ts_id = datetime.now().strftime("%Y%m%d_%H%M%S")
        task_id = f"phage_{ts_id}_{secrets.token_hex(3)}"
        out_dir = self.results_root / task_id
        out_dir.mkdir(parents=True, exist_ok=True)

        # 若为内联文本输入，即刻写入磁盘快照，严禁长期滞留大字符串于内存或数据库
        staged_fasta_path: Optional[str] = req.fasta_path
        if req.fasta_content and req.fasta_content.strip():
            raw_text = req.fasta_content.strip()
            ext = ".gbk" if raw_text.startswith("LOCUS") else ".fasta"
            staged_file = out_dir / f"input_sequences{ext}"
            staged_file.write_text(raw_text + "\n", encoding="utf-8")
            staged_fasta_path = str(staged_file)

        self.db.create_task(
            task_id=task_id,
            task_name=req.task_name or "PhageDiscovery_Task",
            model_id=str(model_info["model_id"]),
            model_version=str(model_info.get("version") or "Stage 1.2"),
            device=resolved_dev,
            apply_protein_gate=req.apply_protein_gate,
            status="queued",
        )

        context = {
            "task_dir": str(out_dir),
            "staged_fasta_path": staged_fasta_path,
            "model_info": model_info,
            "resolved_device": resolved_dev,
            "workers": get_safe_workers(req.workers),
            "gate_resources": gate_resources,
            "device_fallback": requested_dev == "cuda" and not env["cuda_available"],
        }
        enqueue_info = await self.queue.enqueue(task_id, req, context)
        is_busy_now = bool(enqueue_info.get("is_busy", False)) or self.queue.is_paused

        return {
            "task_id": task_id,
            "status": "queued",
            "queue_position": enqueue_info.get("queue_position", 1),
            "is_busy": is_busy_now,
            "is_paused": self.queue.is_paused,
            "running_count": int(enqueue_info.get("running_count", 0)),
            "queued_count": int(enqueue_info.get("queued_count", 1)),
            "model": model_info,
            "device": resolved_dev,
            "message": "前噬菌体扫描任务已加入调度队列",
        }

    def _emit_sync(
        self,
        loop: asyncio.AbstractEventLoop,
        event: str,
        payload: Dict[str, Any],
    ) -> None:
        try:
            asyncio.run_coroutine_threadsafe(broadcaster.broadcast(event, payload), loop)
        except Exception as _exc:
            logger.debug("前噬菌体扫描线程同步事件广播失败: %s", _exc)

    def _run_checkv_for_export(
        self,
        out_dir: Path,
        req: PhageScanRunRequest,
        exported: Dict[str, Any],
        workers: int,
        emit_progress: Any,
    ) -> None:
        if not req.enable_checkv or int(exported["summary"].get("region_count") or 0) <= 0:
            return
        fasta_rel = str(exported["files"].get("fasta") or "").strip()
        fasta_abs = _resolve_user_path(fasta_rel, self.project_root) if fasta_rel else None
        if fasta_abs is None or not fasta_abs.is_file() or fasta_abs.stat().st_size == 0:
            return
        emit_progress(
            90,
            "正在调用 CheckV 评估前噬菌体区段完整度与宿主污染...",
            "[STEP 4.5/5] 启动 CheckV 区段质量评估",
        )
        try:
            cv_res = run_checkv_quality(fasta_abs, out_dir / "checkv_res", threads=workers)
            attach_checkv_to_export(exported, cv_res, project_root=self.project_root)
        except Exception as cv_exc:
            logger.warning("前噬菌体区段 CheckV 评估失败（不影响扫描结果）: %s", cv_exc)

    async def execute_pipeline_task(
        self,
        task_id: str,
        req: PhageScanRunRequest,
        context: Dict[str, Any],
    ) -> None:
        loop = asyncio.get_running_loop()

        def emit_progress(pct: int, msg: str, log_line: Optional[str] = None, level: str = "info") -> None:
            self.db.update_progress(task_id, pct, msg, status="running")
            self._emit_sync(
                loop,
                "phage_discovery_progress",
                {"task_id": task_id, "progress": pct, "message": msg, "status": "running"},
            )
            if log_line:
                self._emit_sync(
                    loop,
                    "phage_discovery_log",
                    {"task_id": task_id, "line": log_line, "level": level},
                )

        def run_blocking() -> Dict[str, Any]:
            t0 = time.perf_counter()
            out_dir = Path(context["task_dir"])
            model_info: Dict[str, Any] = context["model_info"]
            resolved_dev: str = context["resolved_device"]
            workers: int = int(context["workers"])
            gate_res: Dict[str, Any] = context.get("gate_resources") or {}

            if context.get("device_fallback"):
                emit_progress(
                    5,
                    "未检测到 CUDA，已安全切换至 CPU 模式执行",
                    "[WARN] 宿主未检测到可用 CUDA GPU，已自动回落为 CPU 推理",
                    level="warning",
                )

            if self.queue.is_cancelled(task_id):
                raise InterruptedError("任务在启动前被用户取消")

            emit_progress(
                8,
                "正在解析输入基因组并抽取目标 Contig...",
                f"[STEP 1/5] 加载输入序列 (workers={workers}, device={resolved_dev})",
            )
            all_seqs, _, base_features_by_contig, source_format = load_sequences_with_annotations(
                fasta_path=context.get("staged_fasta_path"),
                fasta_content=None,
                project_root=self.project_root,
            )
            target_seqs = filter_selected_contigs(all_seqs, req.selected_contigs)
            target_base_features = {
                cid: list(base_features_by_contig.get(cid, []))
                for cid in target_seqs
            }
            total_bp = sum(len(s) for s in target_seqs.values())
            emit_progress(
                15,
                f"输入解析完成 ({source_format.upper()}): {len(target_seqs)} 条 Contig ({total_bp:,} bp)",
                f"[INFO] 格式={source_format}, 纳入扫描 Contig 数={len(target_seqs)}, 总碱基={total_bp:,} bp",
            )

            if self.queue.is_cancelled(task_id):
                raise InterruptedError("任务已被用户中止")

            dec = model_info.get("decoder_defaults") or {}
            seed_thr = float(req.seed_threshold if req.seed_threshold is not None else dec.get("seed_threshold", 0.95))
            ext_thr = float(req.extend_threshold if req.extend_threshold is not None else dec.get("extend_threshold", 0.30))
            sub_thr = float(req.sub_threshold if req.sub_threshold is not None else dec.get("sub_threshold", 0.45))
            plateau_min_w = int(
                req.plateau_min_windows
                if req.plateau_min_windows is not None
                else (dec.get("plateau_min_windows") or 0)
            )
            plateau_sec_raw = (
                req.plateau_second_threshold
                if req.plateau_second_threshold is not None
                else dec.get("plateau_second_threshold")
            )
            plateau_sec_thr: Optional[float] = (
                float(plateau_sec_raw)
                if (plateau_min_w > 0 and plateau_sec_raw is not None)
                else None
            )
            merge_gap = req.merge_gap_bp
            min_len = req.min_region_bp

            blast_db_path: Optional[Path] = None
            blastp_bin = "blastp"
            if req.apply_protein_gate and gate_res.get("ready"):
                blast_db_path = Path(str(gate_res["blast_db"]))
                blastp_bin = str(gate_res.get("blastp_bin") or "blastp")

            model_disp = str(model_info.get("label") or model_info.get("version") or "Stage 1.2")
            emit_progress(
                22,
                f"正在加载 {model_disp} 与 SubBinRefiner 边界精修权重...",
                f"[STEP 2/5] 加载模型目录: {model_info['path']} ({model_disp}, SubBinRefiner={model_info['has_subbin_refiner']})",
            )

            scanner: Any = None
            judge_bundle: Optional[Dict[str, Any]] = None
            upm: Any = None
            try:
                scanner, judge_bundle, reused_cached = self._acquire_runtime_models(
                    model_info=model_info,
                    resolved_dev=resolved_dev,
                    workers=workers,
                    blast_db_path=blast_db_path,
                    blastp_bin=blastp_bin,
                    seed_thr=seed_thr,
                    ext_thr=ext_thr,
                    sub_thr=sub_thr,
                    merge_gap=merge_gap,
                    min_len=min_len,
                    plateau_min_w=plateau_min_w,
                    plateau_sec_thr=plateau_sec_thr,
                )
                if reused_cached:
                    emit_progress(
                        28,
                        f"已复用显存常驻 {model_disp} 权重，直接启动扫描...",
                        f"[INFO] 队列保活命中：跳过模型冷加载 ({model_disp})",
                    )

                if self.queue.is_cancelled(task_id):
                    raise InterruptedError("任务已被用户中止")

                use_unified = bool(model_info.get("has_unified_judge"))
                unified_suppressed: List[Dict[str, Any]] = []
                unified_routing_stats: Optional[Dict[str, Any]] = None

                if use_unified:
                    scan_result_cls = ScanResult
                    if scan_result_cls is None:
                        from ...phage_discovery.inference.scanner import ScanResult as _RealScanResult

                        scan_result_cls = _RealScanResult

                    unified_model_cls = UnifiedPhageModel
                    if unified_model_cls is None:
                        from ...phage_discovery.inference.unified_model import (
                            UnifiedPhageModel as _RealUnifiedPhageModel,
                        )

                        unified_model_cls = _RealUnifiedPhageModel

                    upm = unified_model_cls(dna_scanner=scanner, judge_bundle=judge_bundle)
                    staged_fa_raw = context.get("staged_fasta_path")
                    staged_fa = Path(str(staged_fa_raw)) if staged_fa_raw else None
                    use_streaming = should_use_streaming_scan(
                        total_bp,
                        has_source_fasta=bool(staged_fa and staged_fa.is_file() and hasattr(upm, "scan_fasta_streaming")),
                    )
                    if use_streaming:
                        stream_fa = (
                            staged_fa
                            if (staged_fa is not None and not req.selected_contigs and source_format == "fasta")
                            else _write_streaming_target_fasta(target_seqs, out_dir / "streaming_input.fasta")
                        )
                        emit_progress(
                            38,
                            f"检测到超大基因组 ({total_bp:,} bp)，启用流式分片与断点保护扫描...",
                            f"[STEP 3/5] 路由至 scan_fasta_streaming (chunk={STREAMING_BP_THRESHOLD:,} bp, resume=True)",
                        )
                        unified_res = upm.scan_fasta_streaming(
                            stream_fa,
                            out_dir=out_dir / "streaming_ckpt",
                            chunk_max_bp=STREAMING_BP_THRESHOLD,
                            resume=True,
                            export_outputs=False,
                        )
                    else:
                        emit_progress(
                            38,
                            f"正在执行 Unified 分化按需扫描与 200bp 精细边界切割 ({total_bp:,} bp)...",
                            (
                                f"[STEP 3/5] 启动 {model_disp} 扫描解码 (seed={seed_thr:.2f}, extend={ext_thr:.2f}, "
                                f"sub={sub_thr:.2f}, plateau=({plateau_min_w}, {plateau_sec_thr}))"
                            ),
                        )
                        unified_res = upm.scan_sequences(
                            target_seqs,
                            collect_profiles=True,
                            profile_flank_bp=2000,
                            collect_score_tracks=True,
                        )
                    unified_suppressed = list(unified_res.suppressed_candidates)
                    unified_routing_stats = dict(unified_res.routing_stats)

                    func_mods_map: Dict[str, Dict[str, Any]] = {}
                    for reg in unified_res.regions:
                        k = f"{reg.contig_id}:{reg.start_bp}-{reg.end_bp}"
                        ann = unified_res.region_annotations.get(k) or {}
                        mods = list(ann.get("active_modules") or [])
                        entry: Dict[str, Any] = {
                            "active_modules": mods,
                            "has_structural_core": bool({"head_packaging", "connector", "tail"} & set(mods)),
                            "has_lysis_module": "lysis" in mods,
                            "structural_completeness_hint": str(ann.get("completeness_class") or "cryptic_or_incomplete"),
                            "orf_count": int(ann.get("n_orfs") or 0),
                            "unified_mean_phage_prob": float(ann.get("mean_phage_prob") or 0.0),
                            "unified_core_sum": float(ann.get("r2_core_completeness_sum") or 0.0),
                            "unified_core_active_count": int(ann.get("r2_core_active_count") or 0),
                            "unified_max_p9": float(ann.get("max_p9_defense_prob") or 0.0),
                        }
                        att_info = ann.get("att_site")
                        if isinstance(att_info, dict):
                            entry["att_site"] = dict(att_info)
                        func_mods_map[k] = entry

                    verified_regions = list(unified_res.regions)
                    gate_details = []
                    if req.apply_protein_gate and blast_db_path is not None:
                        verified_regions, gate_details = evaluate_regions_with_protein_gate(
                            target_seqs,
                            unified_res.regions,
                            blast_db=blast_db_path,
                            blastp_bin=blastp_bin,
                            threads=workers,
                        )

                    scan_result = scan_result_cls(
                        contigs_bp=unified_res.contigs_bp,
                        total_bp=unified_res.total_bp,
                        total_windows=unified_res.total_windows,
                        raw_regions=list(unified_res.regions),
                        verified_regions=verified_regions,
                        gate_details=gate_details,
                        timings_sec=unified_res.timings_sec,
                        region_profiles=unified_res.region_profiles,
                        contig_score_tracks=unified_res.contig_score_tracks,
                        region_functional_modules=func_mods_map,
                    )
                else:
                    emit_progress(
                        38,
                        f"正在执行滑动窗口与 200bp SubBin 精细边界分割 ({total_bp:,} bp)...",
                        (
                            f"[STEP 3/5] 启动 {model_disp} 扫描解码 (seed={seed_thr:.2f}, extend={ext_thr:.2f}, "
                            f"sub={sub_thr:.2f}, plateau=({plateau_min_w}, {plateau_sec_thr}))"
                        ),
                    )
                    collect_func = int(model_info.get("func_dim") or 0) > 0
                    scan_result = scanner.scan_sequences(
                        target_seqs,
                        apply_protein_gate=req.apply_protein_gate,
                        collect_profiles=True,
                        profile_flank_bp=2000,
                        collect_functional_partitions=collect_func,
                    )

                if self.queue.is_cancelled(task_id):
                    raise InterruptedError("任务已被用户中止")

                hit_regions = scan_result.verified_regions if req.apply_protein_gate else scan_result.raw_regions
                extra_msg = (
                    f", 蛋白跳过率={unified_routing_stats.get('protein_skip_ratio', 0.0):.1%}, 拦截={len(unified_suppressed)}"
                    if unified_routing_stats
                    else ""
                )
                emit_progress(
                    78,
                    f"扫描完成，发现 {len(hit_regions)} 个候选区，正在导出 GFF3/GBK/FASTA...",
                    f"[STEP 4/5] 窗口数={scan_result.total_windows}, 命中={len(hit_regions)}, 耗时={scan_result.timings_sec.get('total_sec', 0):.2f}s{extra_msg}",
                )

                exported = export_scan_artifacts(
                    task_id=task_id,
                    task_name=req.task_name or "PhageDiscovery_Task",
                    model_info=model_info,
                    device_used=resolved_dev,
                    apply_protein_gate=req.apply_protein_gate,
                    sequences=target_seqs,
                    scan_result=scan_result,
                    out_dir=out_dir,
                    flank_bp=3000,
                    base_features_by_contig=target_base_features,
                    source_format=source_format,
                    input_source_path=context.get("staged_fasta_path"),
                    project_root=self.project_root,
                    unified_suppressed=unified_suppressed,
                    routing_stats=unified_routing_stats,
                )

                self._run_checkv_for_export(out_dir, req, exported, workers, emit_progress)

                elapsed = round(time.perf_counter() - t0, 2)
                keep_warm = self._has_queued_followup()
                emit_progress(
                    96,
                    (
                        "结果文件已全部落盘，队列仍有待测任务，保留显存权重加速下一项..."
                        if keep_warm
                        else "结果文件已全部落盘，正在释放显存并刷新工作台视图..."
                    ),
                    f"[STEP 5/5] 全部产物已保存至 {exported['files'].get('folder', '')} (总耗时 {elapsed}s)",
                )
                return exported
            finally:
                if upm is not None:
                    del upm
                if self._has_queued_followup():
                    # 队列仍有排队任务：仅清 PyTorch 中间缓存，保留权重加速下一个文件
                    release_gpu_memory()
                else:
                    if judge_bundle is not None:
                        del judge_bundle
                    if scanner is not None:
                        del scanner
                    release_gpu_owner("phage_discovery")
                    release_gpu_memory()

        try:
            exported = await run_in_threadpool(run_blocking)
            model_info_done = context.get("model_info") or {}
            self.db.mark_completed(
                task_id=task_id,
                summary=exported["summary"],
                files=exported["files"],
                result_path=exported["result_path"],
                model_version=str(model_info_done.get("version") or "Stage 1.2"),
                device_used=context["resolved_device"],
            )
            await broadcaster.broadcast(
                "phage_discovery_progress",
                {"task_id": task_id, "progress": 100, "message": "前噬菌体扫描已完成", "status": "completed"},
            )
            await broadcaster.broadcast(
                "phage_discovery_done",
                {"task_id": task_id, "summary": exported["summary"]},
            )
        except InterruptedError as cancel_exc:
            self.db.mark_cancelled(task_id)
            await broadcaster.broadcast(
                "phage_discovery_error",
                {"task_id": task_id, "error": str(cancel_exc), "status": "cancelled"},
            )
        except Exception as exc:
            logger.exception("前噬菌体扫描任务失败 (%s): %s", task_id, exc)
            self.db.mark_failed(task_id, str(exc))
            await broadcaster.broadcast(
                "phage_discovery_error",
                {"task_id": task_id, "error": str(exc), "status": "failed"},
            )

    def list_history(self, limit: int = 200) -> List[Dict[str, Any]]:
        return self.db.list_tasks(limit=limit)

    def get_task_result(self, task_id: str) -> Dict[str, Any]:
        task = self.db.get_task(task_id)
        if not task:
            raise FileNotFoundError(f"未找到前噬菌体扫描任务: {task_id}")
        result_rel = str(task.get("result_path") or "").strip()
        payload: Dict[str, Any] = {}
        if result_rel:
            resolved = _resolve_user_path(result_rel, self.project_root)
            if resolved is not None and resolved.exists():
                payload = json.loads(resolved.read_text(encoding="utf-8"))
        return {
            "task": task,
            "result": payload,
        }

    def get_region_gbk(self, task_id: str, region_index: int) -> Dict[str, Any]:
        data = self.get_task_result(task_id)
        regions = (data.get("result") or {}).get("regions") or []
        target = None
        for r in regions:
            if int(r.get("index", 0)) == region_index:
                target = r
                break
        if target is None:
            raise FileNotFoundError(f"任务 {task_id} 中不存在区域序号 {region_index}")
        gbk_rel = str(target.get("gbk_file") or "").strip()
        gbk_path = _resolve_user_path(gbk_rel, self.project_root) if gbk_rel else None
        if gbk_path is None or not gbk_path.exists():
            raise FileNotFoundError(f"区域 GenBank 文件缺失: {gbk_rel}")
        return {
            "region": target,
            "gbk_text": gbk_path.read_text(encoding="utf-8"),
        }

    def get_contig_overlay(self, task_id: str, contig_id: Optional[str] = None) -> Dict[str, Any]:
        """按需读取指定 Contig 的底图特征、连续评分曲线与前噬菌体叠图分片数据。"""
        data = self.get_task_result(task_id)
        result_payload = data.get("result") or {}
        contigs = result_payload.get("contigs") or []
        if not contigs:
            raise FileNotFoundError(f"任务 {task_id} 不包含 Contig 叠图元数据")

        target_meta: Optional[Dict[str, Any]] = None
        if contig_id:
            for item in contigs:
                if item.get("id") == contig_id:
                    target_meta = item
                    break
        else:
            for item in contigs:
                if (item.get("hit_count") or 0) > 0:
                    target_meta = item
                    break
            if target_meta is None:
                target_meta = contigs[0]

        if target_meta is None:
            raise FileNotFoundError(f"任务 {task_id} 中不存在目标 Contig: {contig_id}")

        overlay_rel = str(target_meta.get("overlay_file") or "").strip()
        overlay_path = _resolve_user_path(overlay_rel, self.project_root) if overlay_rel else None
        if overlay_path is None or not overlay_path.exists():
            raise FileNotFoundError(f"Contig 叠图分片文件不存在: {overlay_rel}")

        overlay_data = json.loads(overlay_path.read_text(encoding="utf-8"))
        overlay_data["contigs"] = contigs
        return overlay_data

    def get_contig_overlay_gbk(self, task_id: str, contig_id: Optional[str] = None) -> Dict[str, Any]:
        """组装完整目标 Contig 底图 + 前噬菌体高亮叠图的 GenBank 文本，供 GenomeViewer 展示。"""
        data = self.get_task_result(task_id)
        result_payload = data.get("result") or {}
        overlay = self.get_contig_overlay(task_id, contig_id=contig_id)
        target_cid = str(overlay.get("contig_id") or "")

        files_map = result_payload.get("files") or (data.get("task") or {}).get("files") or {}
        input_source_rel = str(files_map.get("input_source") or "").strip()
        if not input_source_rel:
            raise FileNotFoundError(f"任务 {task_id} 未记录输入源序列路径，无法重建完整 Contig 叠图 GenBank")

        all_seqs, _ = load_sequences_with_meta(
            fasta_path=input_source_rel,
            fasta_content=None,
            project_root=self.project_root,
        )
        contig_seq = all_seqs.get(target_cid)
        if not contig_seq:
            raise FileNotFoundError(f"源序列文件中未找到 Contig '{target_cid}': {input_source_rel}")

        gbk_text = build_contig_overlay_gbk(
            contig_id=target_cid,
            contig_seq=contig_seq,
            base_features=list(overlay.get("base_features") or []),
            regions=list(overlay.get("regions") or []),
            source_format=str(overlay.get("source_format") or "fasta"),
        )
        return {
            "contig_id": target_cid,
            "length_bp": len(contig_seq),
            "source_format": overlay.get("source_format", "fasta"),
            "region_count": len(overlay.get("regions") or []),
            "base_feature_count": len(overlay.get("base_features") or []),
            "gbk_text": gbk_text,
        }

    def resolve_task_file(self, task_id: str, file_type: str) -> Path:
        task = self.db.get_task(task_id)
        if not task:
            raise FileNotFoundError(f"任务不存在: {task_id}")
        files = task.get("files") or {}
        if file_type not in files:
            raise FileNotFoundError(f"任务 {task_id} 不包含产物类型: {file_type}")
        resolved = _resolve_user_path(str(files[file_type]), self.project_root)
        if resolved is None or not resolved.exists():
            raise FileNotFoundError(f"磁盘产物文件不存在: {files[file_type]}")
        return resolved

    async def cancel_task(self, task_id: str) -> Dict[str, Any]:
        return await self.queue.cancel_task(task_id)

    def delete_task(self, task_id: str) -> None:
        self.queue.remove_from_waiting(task_id)
        task = self.db.get_task(task_id)
        if not task:
            return
        task_dir = self.results_root / task_id
        if task_dir.exists() and task_dir.is_dir():
            shutil.rmtree(task_dir, ignore_errors=True)
        self.db.delete_task(task_id)


_manager_instance: Optional[PhageDiscoveryManager] = None


def get_phage_discovery_manager() -> PhageDiscoveryManager:
    global _manager_instance
    if _manager_instance is None:
        _manager_instance = PhageDiscoveryManager()
    return _manager_instance
