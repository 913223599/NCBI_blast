# -*- coding: utf-8 -*-
"""
功能注释流水线 (AnnotationPipeline)
支持多引擎流式级联与互补补全 (Multi-Engine Streaming Waterfall Pipeline)
按流水线顺序流式处理各引擎，逐层漏斗式补充前序引擎未能注释的部分。
"""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Type

from Bio import SeqIO

from ...core.bio_runtime.process_control import CancellationToken, TaskCancelledError
from ...core.bio_services import checkv_service as _checkv_service_mod
from ...core.bio_services import orf_predictor as _orf_predictor_mod
from ...core.bio_services.checkv_service import run_checkv_quality
from ...core.bio_services.orf_predictor import select_optimal_genetic_code
from ...core.broadcaster import broadcaster
from ...core.resource_guard import get_safe_cpu_budget
from .. import lifestyle_classifier as _lifestyle_classifier_mod
from ..lifestyle_classifier import classify_phage_lifestyle
from .builtin_annotator import BuiltinAnnotator
from .db import annotation_db
from .engines import (
    BuiltinEngine,
    HomologyEngine,
    PharokkaEngine,
    PholdEngine,
    ProdigalEngine,
    ProkkaEngine,
)
from .fuser import AnnotationFuser
from .types import AnnotationRunRequest, FeatureItem

logger = logging.getLogger("analysis.annotation.pipeline")
_ORIG_SELECT_GC = select_optimal_genetic_code
_ORIG_RUN_CHECKV = run_checkv_quality
_ORIG_CLASSIFY_LIFESTYLE = classify_phage_lifestyle

_HOMOLOGY_DB_LABELS: Tuple[Tuple[str, str], ...] = (
    ("phagescope", "PhageScope"),
    ("swissprot", "Swiss-Prot"),
    ("cdd_pfam", "CDD/Pfam"),
    ("vfdb", "VFDB"),
    ("card", "CARD"),
)


class AnnotationPipeline:
    """功能注释执行管线"""

    def __init__(self, task_id: str, work_dir: Path) -> None:
        self.task_id = task_id
        self.work_dir = Path(work_dir)
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self._cancel_token = CancellationToken()
        self.cancel_event = self._cancel_token.event
        self._is_cancelled = False
        self._cancelled_notified = False
        self._current_max_progress = 0
        # 逐阶段诊断：记录每个引擎/数据库是"已执行 / 被跳过 / 执行异常"，避免静默降级
        self.diagnostics: List[Dict[str, Any]] = []
        self.degradation_reasons: List[str] = []
        self._actual_primary_engine: str = "builtin"
        self._closest_phages: List[Dict[str, Any]] = []

    def cancel(self) -> None:
        """立即置位取消令牌并触发所有底层活跃子进程/WSL 进程组/常驻 GPU Worker 的强杀回调。"""
        self._is_cancelled = True
        self._cancel_token.cancel()

    def _bind_engine_cancel(self, engine: Any) -> None:
        bind_fn = getattr(engine, "bind_cancellation", None)
        if callable(bind_fn):
            bind_fn(self._cancel_token)

    def _raise_if_cancelled(self, msg: str = "任务已被用户取消") -> None:
        if self._is_cancelled or self._cancel_token.is_set():
            self._is_cancelled = True
            raise TaskCancelledError(msg)

    def _handle_cancelled(self, broadcast_msg: Optional[str] = None) -> Dict[str, Any]:
        """统一幂等落地取消终态与事件广播（严禁覆写为 failed/completed）。"""
        self._is_cancelled = True
        self._cancel_token.event.set()
        annotation_db.mark_cancelled(self.task_id)
        if not self._cancelled_notified:
            self._cancelled_notified = True
            broadcaster.broadcast_sync(
                "annotation_cancelled",
                {
                    "task_id": self.task_id,
                    "status": "cancelled",
                    "message": broadcast_msg or "任务已被用户取消",
                },
            )
        return {"status": "cancelled"}

    def _broadcast_progress(self, progress: int, step_desc: str, log_line: Optional[str] = None) -> None:
        """实时广播任务进度与控制台日志 (单调递增保护，已取消任务不再覆写状态)"""
        if self._is_cancelled:
            return
        p = max(self._current_max_progress, min(100, progress))
        self._current_max_progress = p
        data = {
            "task_id": self.task_id,
            "progress": p,
            "current_step": step_desc,
            "log": log_line,
        }
        broadcaster.broadcast_sync("annotation_progress", data)
        annotation_db.update_progress(self.task_id, p, step_desc)

    def _make_stage_progress(
        self, start_pct: int, end_pct: int, stage_prefix: str = ""
    ) -> Callable[[int, str, Optional[str]], None]:
        """为子引擎创建专用的动态相对进度映射器 (将子任务 0%~100% 线性映射至全局 [start_pct, end_pct])"""

        def on_sub_progress(sub_pct: int, msg: str, log: Optional[str] = None) -> None:
            clamped_sub = max(0, min(100, sub_pct))
            mapped = int(start_pct + (clamped_sub / 100.0) * (end_pct - start_pct))
            full_msg = f"{stage_prefix} {msg}".strip() if stage_prefix else msg
            self._broadcast_progress(mapped, full_msg, log)

        return on_sub_progress

    def _record_stage(self, stage: str, status: str, detail: str, **extra: Any) -> Dict[str, Any]:
        """记录阶段诊断，并把"跳过/失败"原因同步到控制台日志，便于用户定位连接问题"""
        entry: Dict[str, Any] = {"stage": stage, "status": status, "detail": detail}
        entry.update(extra)
        self.diagnostics.append(entry)
        icon = {"ok": "[OK]", "skipped": "[SKIP]", "no-hit": "[INFO]", "failed": "[FAIL]", "degraded": "[WARN]"}.get(
            status, "-"
        )
        message = f"{icon} {stage}: {detail}"
        logger.info("[流程诊断] %s", message)
        try:
            self._broadcast_progress(self._current_max_progress, message, message)
        except Exception as _exc:
            logger.debug("注释阶段诊断进度广播回调失败: %s", _exc)
        return entry

    @staticmethod
    def _count_unannotated_cds(features: List[FeatureItem]) -> int:
        return sum(
            1 for f in features if f.feature_type == "CDS" and AnnotationFuser.is_unannotated(f.product)
        )

    @staticmethod
    def _resolve_primary_engine_plan(
        choice: str, sample_type: str
    ) -> List[Tuple[str, str, Type[Any]]]:
        """根据用户选择的引擎和样本类型，生成有序的主引擎降级候选链。"""
        explicit_map: Dict[str, Tuple[str, str, Type[Any]]] = {
            "pharokka": ("pharokka", "Pharokka", PharokkaEngine),
            "prokka": ("prokka", "Prokka", ProkkaEngine),
            "prodigal": ("prodigal", "Prodigal", ProdigalEngine),
        }
        if choice in explicit_map:
            return [explicit_map[choice]]
        if choice == "auto":
            plan: List[Tuple[str, str, Type[Any]]] = []
            if sample_type.upper() in ("PHAGE", "VIRUS"):
                plan.append(("pharokka", "Pharokka", PharokkaEngine))
            plan.append(("prodigal", "Prodigal", ProdigalEngine))
            return plan
        return []

    async def _run_stage1_primary(
        self,
        *,
        req: AnnotationRunRequest,
        input_fasta: Path,
        allocated_threads: int,
        prefix: str,
        primary_engine_choice: str,
    ) -> Tuple[List[FeatureItem], Dict[str, str], str]:
        """阶段 1：按策略链执行主结构特征预测，失败或不可用时平滑降级至 BuiltinEngine。"""
        stage1_progress = self._make_stage_progress(10, 38, "【阶段 1/5】")
        self._broadcast_progress(10, "【阶段 1/5】正在生成基础特征与 CDS 预测模型...")

        features: List[FeatureItem] = []
        files: Dict[str, str] = {}
        actual_engine = "builtin"
        primary_success = False
        stage1_skip_reasons: List[str] = []

        for engine_key, engine_label, engine_cls in self._resolve_primary_engine_plan(
            primary_engine_choice, req.sample_type
        ):
            self._raise_if_cancelled("阶段 1 主引擎启动前任务已取消")
            engine = engine_cls()
            self._bind_engine_cancel(engine)
            if not await engine.is_available():
                self._raise_if_cancelled("阶段 1 引擎检查期间任务已取消")
                reason_detail = engine.unavailable_reason or f"{engine_label} 引擎不可用"
                stage1_skip_reasons.append(f"{engine_label}: {reason_detail}")
                self._record_stage(
                    f"阶段1 主引擎 {engine_label}",
                    "skipped",
                    reason_detail,
                )
                continue
            try:
                features, files = await engine.run(
                    input_fasta=input_fasta,
                    work_dir=self.work_dir,
                    req=req,
                    threads=allocated_threads,
                    prefix=prefix,
                    on_progress=stage1_progress,
                )
                self._raise_if_cancelled("阶段 1 主引擎执行期间任务已取消")
                primary_success = True
                actual_engine = engine_key
                break
            except (TaskCancelledError, asyncio.CancelledError):
                raise
            except Exception as exc:
                self._raise_if_cancelled("阶段 1 主引擎执行期间任务已取消")
                logger.warning("%s 运行异常，准备自动降级: %s", engine_label, exc)
                stage1_skip_reasons.append(f"{engine_label}: 运行异常 ({exc})")
                self._record_stage(f"阶段1 主引擎 {engine_label}", "failed", f"运行异常，已降级: {exc}")

        self._raise_if_cancelled("阶段 1 降级前任务已取消")
        if not primary_success or not features:
            if primary_engine_choice != "builtin":
                degrade_reason = (
                    "主注释引擎未执行（已自动降级为内置 Builtin 引擎）："
                    f"{'；'.join(stage1_skip_reasons) or '候选外部引擎未产出有效特征'}"
                )
                self.degradation_reasons.append(degrade_reason)
                self._record_stage("阶段1 降级告警", "degraded", degrade_reason)
            builtin_eng = BuiltinEngine()
            self._bind_engine_cancel(builtin_eng)
            features, files = await builtin_eng.run(
                input_fasta=input_fasta,
                work_dir=self.work_dir,
                req=req,
                threads=allocated_threads,
                prefix=prefix,
                on_progress=stage1_progress,
            )
            self._raise_if_cancelled("阶段 1 内置引擎执行期间任务已取消")
            actual_engine = "builtin"

        self._actual_primary_engine = actual_engine
        return features, files, actual_engine

    @staticmethod
    def _format_homology_db_summary(db_diag: Dict[str, Any]) -> str:
        summary_bits: List[str] = []
        for db_key, label in _HOMOLOGY_DB_LABELS:
            info = db_diag.get(db_key) or {}
            if not info:
                continue
            if not info.get("ready"):
                summary_bits.append(f"{label} 未就绪({info.get('path')})")
            elif info.get("added") or info.get("assigned"):
                summary_bits.append(f"{label} 命中{info.get('assigned') or info.get('added')}")
            elif info.get("hits"):
                summary_bits.append(f"{label} 命中{info.get('hits')}")
            else:
                summary_bits.append(f"{label} 已连接")
        return "；".join(summary_bits) or "数据库诊断缺失"

    def _run_stage2_homology(
        self,
        *,
        req: AnnotationRunRequest,
        records: List[Any],
        features: List[FeatureItem],
        files: Dict[str, str],
        annotator_helper: BuiltinAnnotator,
        allocated_threads: int,
        unanno_cds: int,
    ) -> Tuple[List[FeatureItem], Dict[str, str]]:
        """阶段 2：权威数据库多核同源打捞 (40% ~ 58%)。"""
        faa_path = files.get("faa")
        if not req.enable_homology:
            self._record_stage("阶段2 同源打捞", "skipped", "参数 enable_homology=false，用户关闭了同源打捞")
            return features, files
        if not (faa_path and Path(faa_path).exists() and Path(faa_path).stat().st_size > 0):
            self._record_stage("阶段2 同源打捞", "skipped", f"缺少有效的蛋白 FASTA 输入 (faa={faa_path})")
            return features, files
        if unanno_cds <= 0:
            self._record_stage("阶段2 同源打捞", "skipped", "所有 CDS 均已有明确功能，无需同源打捞")
            return features, files

        stage2_progress = self._make_stage_progress(40, 58, "【阶段 2/5: 同源打捞】")
        self._broadcast_progress(40, "【阶段 2/5】流经 PhageScope 权威蛋白库进行同源打捞...")
        self._raise_if_cancelled("阶段 2 同源打捞前任务已取消")
        homo_eng = HomologyEngine()
        self._bind_engine_cancel(homo_eng)
        try:
            updated_cnt = homo_eng.complement_features(
                features=features,
                query_faa=Path(faa_path),
                work_dir=self.work_dir,
                threads=allocated_threads,
                on_progress=stage2_progress,
            )
            self._raise_if_cancelled("阶段 2 同源打捞期间任务已取消")
            db_diag = homo_eng.diagnostics or {}
            if homo_eng.closest_phages:
                self._closest_phages = list(homo_eng.closest_phages)
            db_summary = self._format_homology_db_summary(db_diag)
            rbp_tagged = int(db_diag.get("rbp_tagged") or 0)
            rbp_msg = f"，标注 {rbp_tagged} 个候选 RBP" if rbp_tagged > 0 else ""
            if updated_cnt > 0 or rbp_tagged > 0:
                _, features, files = annotator_helper.export_features_to_files(
                    records=records, all_features=features, output_dir=self.work_dir
                )
                self._record_stage(
                    "阶段2 同源打捞",
                    "ok",
                    f"新增补全 {updated_cnt} 个未注释基因功能{rbp_msg}（同源库命中明细：{db_summary}）",
                    databases=db_diag,
                )
            else:
                self._record_stage(
                    "阶段2 同源打捞",
                    "no-hit",
                    f"已连接数据库但未获得可用同源注释（{db_summary}）",
                    databases=db_diag,
                )
        except TaskCancelledError:
            raise
        except Exception as exc:
            self._raise_if_cancelled("阶段 2 同源打捞期间任务已取消")
            logger.warning("同源打捞阶段异常: %s", exc)
            self._record_stage("阶段2 同源打捞", "failed", f"执行异常: {exc}")
        return features, files

    async def _run_stage3_pharokka_cascade(
        self,
        *,
        req: AnnotationRunRequest,
        input_fasta: Path,
        records: List[Any],
        features: List[FeatureItem],
        files: Dict[str, str],
        annotator_helper: BuiltinAnnotator,
        allocated_threads: int,
        prefix: str,
        actual_primary_engine: str,
        unanno_cds: int,
    ) -> Tuple[List[FeatureItem], Dict[str, str]]:
        """阶段 3：专业领域 Pharokka 级联互补 (60% ~ 72%)。"""
        if req.sample_type.upper() not in ("PHAGE", "VIRUS"):
            self._record_stage(
                "阶段3 Pharokka 级联",
                "skipped",
                f"样本类型为 {req.sample_type}，Pharokka 级联仅用于噬菌体/病毒样本",
            )
            return features, files
        if actual_primary_engine == "pharokka":
            self._record_stage("阶段3 Pharokka 级联", "skipped", "主引擎已使用 Pharokka，无需重复级联")
            return features, files
        if unanno_cds <= 0:
            self._record_stage("阶段3 Pharokka 级联", "skipped", "已无未注释基因")
            return features, files

        self._raise_if_cancelled("阶段 3 Pharokka 级联前任务已取消")
        pharokka_eng = PharokkaEngine()
        self._bind_engine_cancel(pharokka_eng)
        if not await pharokka_eng.is_available():
            self._raise_if_cancelled("阶段 3 Pharokka 检查期间任务已取消")
            self._record_stage(
                "阶段3 Pharokka 级联",
                "skipped",
                pharokka_eng.unavailable_reason or "Pharokka 引擎不可用",
            )
            return features, files

        stage3_progress = self._make_stage_progress(60, 72, "【阶段 3/5: 级联互补】")
        self._broadcast_progress(60, "【阶段 3/5】流经 Pharokka 噬菌体专用模型库执行 PHROGs 互补...")
        try:
            pharokka_feats, _ = await pharokka_eng.run(
                input_fasta=input_fasta,
                work_dir=self.work_dir / "pharokka_cascade",
                req=req,
                threads=allocated_threads,
                prefix=prefix,
                on_progress=stage3_progress,
            )
            self._raise_if_cancelled("阶段 3 Pharokka 级联期间任务已取消")
            if pharokka_feats:
                features, p_upd = AnnotationFuser.merge_by_coordinates(
                    base_features=features,
                    incoming_features=pharokka_feats,
                    engine_name="Pharokka",
                    overlap_threshold=0.75,
                )
                if p_upd > 0:
                    self._broadcast_progress(72, f"Pharokka 成功补充并修正 {p_upd} 个基因特征与 PHROGs 分类...")
                    _, features, files = annotator_helper.export_features_to_files(
                        records=records, all_features=features, output_dir=self.work_dir
                    )
                self._record_stage("阶段3 Pharokka 级联", "ok", f"Pharokka 补充/修正 {p_upd} 个特征")
            else:
                self._record_stage("阶段3 Pharokka 级联", "no-hit", "Pharokka 未返回可用特征")
        except (TaskCancelledError, asyncio.CancelledError):
            raise
        except Exception as exc:
            self._raise_if_cancelled("阶段 3 Pharokka 级联期间任务已取消")
            logger.warning("Pharokka 级联补充异常: %s", exc)
            self._record_stage("阶段3 Pharokka 级联", "failed", f"执行异常: {exc}")
        return features, files

    async def _run_stage4_phold_3d(
        self,
        *,
        req: AnnotationRunRequest,
        primary_engine_choice: str,
        records: List[Any],
        features: List[FeatureItem],
        files: Dict[str, str],
        annotator_helper: BuiltinAnnotator,
        allocated_threads: int,
        unanno_cds: int,
    ) -> Tuple[List[FeatureItem], Dict[str, str]]:
        """阶段 4：Phold AI 蛋白质三维结构感知增强 (74% ~ 88%)。"""
        if not (req.enable_phold or primary_engine_choice == "phold"):
            self._record_stage("阶段4 Phold 3D", "skipped", "参数 enable_phold=false，用户关闭了 3D 结构增强")
            return features, files
        gbk_path = files.get("gbk")
        if not (gbk_path and Path(gbk_path).exists()):
            self._record_stage("阶段4 Phold 3D", "skipped", f"缺少 GenBank 中间文件 (gbk={gbk_path})")
            return features, files
        if unanno_cds <= 0:
            self._record_stage("阶段4 Phold 3D", "skipped", "已无未注释基因")
            return features, files

        self._raise_if_cancelled("阶段 4 Phold 3D 前任务已取消")
        phold_eng = PholdEngine()
        self._bind_engine_cancel(phold_eng)
        if not await phold_eng.is_available():
            self._raise_if_cancelled("阶段 4 Phold 检查期间任务已取消")
            phold_reason = phold_eng.unavailable_reason or "Phold 引擎不可用"
            if any(kw in phold_reason for kw in ("WSL", "LxssManager", "超时", "异常", "挂起")):
                self.degradation_reasons.append(f"Phold 3D 增强未执行：{phold_reason}")
            self._record_stage("阶段4 Phold 3D", "skipped", phold_reason)
            return features, files

        stage4_progress = self._make_stage_progress(74, 88, "【阶段 4/5: 3D构象感知】")
        self._broadcast_progress(74, "【阶段 4/5】流经 Phold AI 进行 3D 空间结构感知与 Foldseek 补漏...")
        try:
            phold_upd = await phold_eng.complement_from_gbk(
                features=features,
                input_gbk=Path(gbk_path),
                work_dir=self.work_dir,
                threads=allocated_threads,
                on_progress=stage4_progress,
            )
            self._raise_if_cancelled("阶段 4 Phold 3D 期间任务已取消")
            if phold_upd > 0:
                _, features, files = annotator_helper.export_features_to_files(
                    records=records, all_features=features, output_dir=self.work_dir
                )
            self._record_stage(
                "阶段4 Phold 3D",
                "ok" if phold_upd > 0 else "no-hit",
                f"Phold 补全 {phold_upd} 个假定蛋白",
            )
        except (TaskCancelledError, asyncio.CancelledError):
            raise
        except Exception as exc:
            self._raise_if_cancelled("阶段 4 Phold 3D 期间任务已取消")
            logger.warning("Phold 3D 空间结构增强阶段异常: %s", exc)
            self.degradation_reasons.append(f"Phold 3D 增强执行异常：{exc}")
            self._record_stage("阶段4 Phold 3D", "failed", f"执行异常: {exc}")
        return features, files

    def _run_stage6_safety_audit(
        self,
        *,
        req: AnnotationRunRequest,
        features: List[FeatureItem],
        files: Dict[str, str],
        allocated_threads: int,
        dna_length_bp: int = 0,
    ) -> Optional[Dict[str, Any]]:
        """阶段 6：深度生物安全性、抗防御系统审计与噬菌体生活史评估 (90% ~ 93%)。"""
        if not req.enable_safety_audit:
            self._record_stage("阶段6 生物安全审计", "skipped", "参数 enable_safety_audit=false，用户关闭了安全审计")
            return None
        faa_path = files.get("faa")
        if not (faa_path and Path(faa_path).exists()):
            self._record_stage("阶段6 生物安全审计", "skipped", "缺少蛋白 FASTA 输入")
            return None

        self._raise_if_cancelled("阶段 6 生物安全审计前任务已取消")
        self._broadcast_progress(91, "正在执行生物安全性审计 (CARD耐药基因/VFDB毒力因子/Anti-CRISPR/抗防御扫描)...")
        try:
            from .deep_audit import DeepSafetyAuditor

            auditor = DeepSafetyAuditor()
            safety_audit_res = auditor.run_safety_audit(
                query_faa=Path(faa_path),
                work_dir=self.work_dir,
                threads=allocated_threads,
                enable_defense_scan=req.enable_defense_scan,
                cancel_event=self.cancel_event,
            )
            self._raise_if_cancelled("阶段 6 生物安全审计期间任务已取消")

            fused_acr_cnt = AnnotationFuser.integrate_safety_audit(features, safety_audit_res)
            if fused_acr_cnt > 0:
                logger.info("Successfully integrated %d Anti-CRISPR/Safety annotations into features", fused_acr_cnt)

            if req.sample_type.upper() in ("PHAGE", "VIRUS"):
                classify_fn = (
                    _lifestyle_classifier_mod.classify_phage_lifestyle
                    if classify_phage_lifestyle is _ORIG_CLASSIFY_LIFESTYLE
                    else classify_phage_lifestyle
                )
                assessment = classify_fn(
                    [feat.model_dump() for feat in features],
                    dna_length_bp=dna_length_bp,
                    amr_genes=safety_audit_res.get("amr_genes"),
                    vf_genes=safety_audit_res.get("virulent_factors"),
                )
                safety_audit_res["lifestyle_assessment"] = asdict(assessment)

            audit_file = self.work_dir / "safety_audit.json"
            with open(audit_file, "w", encoding="utf-8") as f:
                json.dump(safety_audit_res, f, ensure_ascii=False, indent=2)
            files["safety_audit_json"] = str(audit_file.resolve())

            lifestyle_note = ""
            if isinstance(safety_audit_res.get("lifestyle_assessment"), dict):
                la = safety_audit_res["lifestyle_assessment"]
                lifestyle_note = f"，生活史: {la.get('lifestyle')} (治疗安全={la.get('is_safe_for_therapy')})"
            self._record_stage(
                "阶段6 生物安全审计",
                "ok",
                f"CARD 耐药 {len(safety_audit_res.get('amr_genes', []))} 个，"
                f"VFDB 毒力 {len(safety_audit_res.get('virulent_factors', []))} 个，"
                f"抗防御 {len(safety_audit_res.get('anti_defense_systems', []))} 个，"
                f"Anti-CRISPR: {safety_audit_res.get('anti_crispr_status')}{lifestyle_note}",
                databases=getattr(auditor, "diagnostics", {}),
            )
            return safety_audit_res
        except TaskCancelledError:
            raise
        except Exception as exc:
            self._raise_if_cancelled("阶段 6 生物安全审计期间任务已取消")
            logger.warning("生物安全审计阶段异常: %s", exc)
            self._record_stage("阶段6 生物安全审计", "failed", f"执行异常: {exc}")
            return None

    def _run_stage65_checkv(
        self,
        *,
        req: AnnotationRunRequest,
        input_fasta: Path,
        files: Dict[str, str],
        allocated_threads: int,
    ) -> Optional[Dict[str, Any]]:
        """阶段 6.5：噬菌体/病毒基因组 CheckV 完整度与宿主污染评估 (94% ~ 95%)。"""
        if req.sample_type.upper() not in ("PHAGE", "VIRUS"):
            return None
        if not req.enable_checkv:
            self._record_stage("阶段6.5 CheckV 质量评估", "skipped", "参数 enable_checkv=false，已跳过 CheckV 评估")
            return None

        self._raise_if_cancelled("阶段 6.5 CheckV 评估前任务已取消")
        self._broadcast_progress(94, "正在执行 CheckV 噬菌体基因组完整度与宿主污染评估...")
        checkv_fn = (
            _checkv_service_mod.run_checkv_quality
            if run_checkv_quality is _ORIG_RUN_CHECKV
            else run_checkv_quality
        )
        try:
            if checkv_fn is _ORIG_RUN_CHECKV or checkv_fn is _checkv_service_mod.run_checkv_quality:
                raw_res = checkv_fn(
                    input_fasta,
                    self.work_dir / "checkv_res",
                    threads=allocated_threads,
                    cancel_event=self.cancel_event,
                )
            else:
                raw_res = checkv_fn(
                    input_fasta,
                    self.work_dir / "checkv_res",
                    threads=allocated_threads,
                )
            self._raise_if_cancelled("阶段 6.5 CheckV 评估期间任务已取消")
            checkv_dict: Dict[str, Any] = (
                dict(raw_res) if isinstance(raw_res, dict) else raw_res.to_dict()
            )
            checkv_file = self.work_dir / "checkv_result.json"
            with open(checkv_file, "w", encoding="utf-8") as f:
                json.dump(checkv_dict, f, ensure_ascii=False, indent=2)
            files["checkv_json"] = str(checkv_file.resolve())

            status_val = str(checkv_dict.get("status") or "unavailable")
            primary = checkv_dict.get("primary")
            if checkv_dict.get("available") and isinstance(primary, dict):
                self._record_stage(
                    "阶段6.5 CheckV 质量评估",
                    "ok",
                    f"质量={primary.get('checkv_quality')}，完整度={primary.get('completeness')}%，"
                    f"污染度={primary.get('contamination')}%",
                )
            elif status_val == "unavailable":
                self._record_stage(
                    "阶段6.5 CheckV 质量评估",
                    "skipped",
                    str(checkv_dict.get("reason") or "CheckV 环境或数据库不可用"),
                )
            else:
                self._record_stage(
                    "阶段6.5 CheckV 质量评估",
                    "failed",
                    str(checkv_dict.get("reason") or "CheckV 未返回有效结果"),
                )
            return checkv_dict
        except TaskCancelledError:
            raise
        except Exception as exc:
            self._raise_if_cancelled("阶段 6.5 CheckV 评估期间任务已取消")
            logger.warning("CheckV 质量评估阶段异常: %s", exc)
            self._record_stage("阶段6.5 CheckV 质量评估", "failed", f"执行异常: {exc}")
            return None

    def _finalize_and_persist(
        self,
        *,
        records: List[Any],
        records_len_dict: Dict[str, int],
        full_seq: str,
        features: List[FeatureItem],
        annotator_helper: BuiltinAnnotator,
        safety_audit_res: Optional[Dict[str, Any]],
        existing_files: Optional[Dict[str, str]] = None,
        checkv_res_dict: Optional[Dict[str, Any]] = None,
        genetic_code_used: int = 11,
        genetic_code_auto_selected: bool = False,
    ) -> Dict[str, Any]:
        """阶段 7：生成最终标准成果、落盘 JSON、更新数据库并广播完成事件 (96% ~ 100%)。"""
        self._broadcast_progress(96, "正在汇总多引擎级联结果并生成标准 GenBank/GFF3 成果...")
        _, features, exported_files = annotator_helper.export_features_to_files(
            records=records, all_features=features, output_dir=self.work_dir
        )
        files: Dict[str, str] = dict(existing_files or {})
        files.update(exported_files)

        comprehensive_summary = AnnotationFuser.generate_summary(
            records_len_dict=records_len_dict, full_seq=full_seq, features=features
        )
        summary_dict = comprehensive_summary.model_dump()
        is_degraded = bool(self.degradation_reasons)
        summary_dict["actual_primary_engine"] = self._actual_primary_engine
        summary_dict["genetic_code_used"] = genetic_code_used
        summary_dict["genetic_code_auto_selected"] = genetic_code_auto_selected

        if isinstance(safety_audit_res, dict) and isinstance(
            safety_audit_res.get("lifestyle_assessment"), dict
        ):
            la = safety_audit_res["lifestyle_assessment"]
            summary_dict["lifestyle"] = la.get("lifestyle")
            summary_dict["lifestyle_confidence"] = la.get("confidence")
            summary_dict["is_safe_for_therapy"] = la.get("is_safe_for_therapy")
            summary_dict["safety_status"] = la.get("safety_status")

        if isinstance(checkv_res_dict, dict) and isinstance(checkv_res_dict.get("primary"), dict):
            primary_cv = checkv_res_dict["primary"]
            summary_dict["checkv_quality"] = primary_cv.get("checkv_quality")
            summary_dict["checkv_completeness"] = primary_cv.get("completeness")
            summary_dict["checkv_contamination"] = primary_cv.get("contamination")

        summary_dict["closest_phages"] = list(getattr(self, "_closest_phages", []) or [])
        summary_dict["degraded"] = is_degraded
        summary_dict["degradation_reasons"] = list(self.degradation_reasons)
        summary_dict["pipeline_diagnostics"] = self.diagnostics
        summary_file = self.work_dir / "summary.json"
        with open(summary_file, "w", encoding="utf-8") as f:
            json.dump(summary_dict, f, ensure_ascii=False, indent=2)
        files["summary_json"] = str(summary_file.resolve())

        features_file = self.work_dir / "features.json"
        with open(features_file, "w", encoding="utf-8") as f:
            json.dump([feat.model_dump() for feat in features], f, ensure_ascii=False)
        files["features_json"] = str(features_file.resolve())

        degraded_suffix = " [已降级运行，请检查 WSL/引擎状态]" if is_degraded else ""
        self._raise_if_cancelled("注释收尾落库前任务已取消")
        # 严格先原子落库 completed + 完整 summary，再广播 progress=100，彻底避免轮询抢写空摘要
        annotation_db.mark_completed(
            task_id=self.task_id,
            summary=summary_dict,
            files=files,
            safety_audit=safety_audit_res,
            checkv=checkv_res_dict,
        )
        self._broadcast_progress(
            100,
            f"注释全部完成 (总特征数: {len(features)}, 已知功能: {comprehensive_summary.annotated_count}, "
            f"未知: {comprehensive_summary.hypothetical_count}){degraded_suffix}",
        )
        final_res = {
            "task_id": self.task_id,
            "summary": summary_dict,
            "feature_count": len(features),
            "features_sample": [feat.model_dump() for feat in features[:100]],
            "files": files,
            "safety_audit": safety_audit_res,
            "checkv": checkv_res_dict,
        }
        broadcaster.broadcast_sync("annotation_completed", final_res)
        return final_res

    def _check_cancelled(self, broadcast_msg: Optional[str] = None) -> Optional[Dict[str, Any]]:
        if not (self._is_cancelled or self._cancel_token.is_set()):
            return None
        return self._handle_cancelled(broadcast_msg)

    async def execute(self, req: AnnotationRunRequest) -> Dict[str, Any]:
        """执行全套多引擎流式级联互补注释流程"""
        try:
            self._current_max_progress = 0
            self._broadcast_progress(5, "正在初始化注释工作区与输入序列...")

            input_fasta = self._prepare_input_fasta(req)
            allocated_threads = get_safe_cpu_budget(requested=req.threads or 0, reserve_cores=2)
            prefix = req.prefix or "ANNO"
            primary_engine_choice = (req.engine or "auto").lower()

            with open(input_fasta, "r", encoding="utf-8", errors="ignore") as f:
                records = list(SeqIO.parse(f, "fasta"))
            records_len_dict = {r.id: len(r.seq) for r in records}
            full_seq = "".join(str(r.seq) for r in records)

            if cancelled := self._check_cancelled("任务已被用户取消"):
                return cancelled

            effective_code = req.genetic_code
            genetic_code_auto_selected = False
            if req.auto_select_genetic_code and req.sample_type.upper() in ("PHAGE", "VIRUS"):
                select_gc_fn = (
                    _orf_predictor_mod.select_optimal_genetic_code
                    if select_optimal_genetic_code is _ORIG_SELECT_GC
                    else select_optimal_genetic_code
                )
                try:
                    selected_code, auto_switched, gc_stats = await asyncio.to_thread(
                        select_gc_fn, full_seq, default_code=req.genetic_code
                    )
                    effective_code = int(selected_code)
                    genetic_code_auto_selected = bool(auto_switched)
                    self._record_stage(
                        "阶段0 遗传密码自动评估",
                        "ok",
                        f"选用遗传密码表 {effective_code}"
                        + ("（自动切换）" if genetic_code_auto_selected else "（保持默认）"),
                        genetic_code=effective_code,
                        auto_switched=genetic_code_auto_selected,
                        stats=gc_stats,
                    )
                except Exception as exc:
                    logger.warning("遗传密码自动选择失败，回退默认密码表 %s: %s", req.genetic_code, exc)
            effective_req = req.model_copy(update={"genetic_code": effective_code})

            if cancelled := self._check_cancelled("任务已被用户取消"):
                return cancelled

            annotator_helper = BuiltinAnnotator(
                genetic_code=effective_req.genetic_code,
                min_orf_len_bp=effective_req.min_contig_len,
                prefix=prefix,
            )

            # 阶段 1: 基础特征预测
            features, files, actual_primary_engine = await self._run_stage1_primary(
                req=effective_req,
                input_fasta=input_fasta,
                allocated_threads=allocated_threads,
                prefix=prefix,
                primary_engine_choice=primary_engine_choice,
            )
            if cancelled := self._check_cancelled("任务已被用户取消"):
                return cancelled

            _, features, files = annotator_helper.export_features_to_files(
                records=records, all_features=features, output_dir=self.work_dir
            )
            total_cds = sum(1 for feat in features if feat.feature_type == "CDS")
            unanno_cds = self._count_unannotated_cds(features)
            self._record_stage(
                "阶段1 基础特征预测",
                "ok",
                f"实际主引擎: {actual_primary_engine}；特征 {len(features)} 个，其中 CDS {total_cds} 个（待打捞 {unanno_cds} 个）",
                engine=actual_primary_engine,
            )
            self._broadcast_progress(
                38,
                f"【阶段 1 完成】已构建 {len(features)} 个基础特征 (CDS: {total_cds} 个，待打捞功能: {unanno_cds} 个)",
            )

            # 阶段 2: 权威数据库多核同源打捞（卸载至工作线程防止阻塞事件循环）
            features, files = await asyncio.to_thread(
                self._run_stage2_homology,
                req=effective_req,
                records=records,
                features=features,
                files=files,
                annotator_helper=annotator_helper,
                allocated_threads=allocated_threads,
                unanno_cds=unanno_cds,
            )
            if cancelled := self._check_cancelled("任务已被用户取消"):
                return cancelled

            # 阶段 3: Pharokka 领域级联互补
            features, files = await self._run_stage3_pharokka_cascade(
                req=effective_req,
                input_fasta=input_fasta,
                records=records,
                features=features,
                files=files,
                annotator_helper=annotator_helper,
                allocated_threads=allocated_threads,
                prefix=prefix,
                actual_primary_engine=actual_primary_engine,
                unanno_cds=self._count_unannotated_cds(features),
            )
            if cancelled := self._check_cancelled("任务已被用户取消"):
                return cancelled

            # 阶段 4: Phold 3D 构象感知增强
            features, files = await self._run_stage4_phold_3d(
                req=effective_req,
                primary_engine_choice=primary_engine_choice,
                records=records,
                features=features,
                files=files,
                annotator_helper=annotator_helper,
                allocated_threads=allocated_threads,
                unanno_cds=self._count_unannotated_cds(features),
            )
            if cancelled := self._check_cancelled("任务已被用户取消"):
                return cancelled

            # 阶段 5: 全量重算功能分类大类，并对全量 CDS 复核统一 RBP 判别（覆盖 Phold 阶段新注释结果）
            self._broadcast_progress(89, "【阶段 5/5】正在重新梳理并归纳基因功能大类与 RBP 受体蛋白标记...")
            from ...core.bio_services.rbp_classifier import classify_rbp_candidate

            for feat in features:
                if feat.feature_type == "CDS" or not feat.category:
                    feat.category = AnnotationFuser.infer_category(feat.product, feat.notes)
                if feat.feature_type == "CDS":
                    existing_rbp = feat.rbp_info if isinstance(feat.rbp_info, dict) and feat.rbp_info.get("target_id") else None
                    feat_len_aa = int(feat.protein_length_aa or len(feat.translation or "") or (feat.length_bp // 3))
                    rbp_cls = classify_rbp_candidate(feat.product, length_aa=feat_len_aa, pharbp_hit=existing_rbp)
                    if rbp_cls.is_rbp:
                        feat.is_rbp = True
                        payload = dict(existing_rbp) if existing_rbp else {}
                        payload.update(
                            {
                                "confidence_tier": rbp_cls.confidence_tier,
                                "role": rbp_cls.role,
                                "role_weight": rbp_cls.role_weight,
                                "evidence_source": rbp_cls.evidence_source,
                            }
                        )
                        feat.rbp_info = payload
                    else:
                        feat.is_rbp = False
                        feat.rbp_info = None

            if cancelled := self._check_cancelled("任务已被用户取消"):
                return cancelled

            # 阶段 6: 生物安全性审计与生活史评估（卸载至工作线程）
            safety_audit_res = await asyncio.to_thread(
                self._run_stage6_safety_audit,
                req=effective_req,
                features=features,
                files=files,
                allocated_threads=allocated_threads,
                dna_length_bp=len(full_seq),
            )
            if cancelled := self._check_cancelled("任务已被用户取消"):
                return cancelled

            # 阶段 6.5: CheckV 完整性与宿主污染评估（卸载至工作线程）
            checkv_res_dict = await asyncio.to_thread(
                self._run_stage65_checkv,
                req=effective_req,
                input_fasta=input_fasta,
                files=files,
                allocated_threads=allocated_threads,
            )
            if cancelled := self._check_cancelled("任务已被用户取消"):
                return cancelled

            # 阶段 7: 落盘与持久化
            return await asyncio.to_thread(
                self._finalize_and_persist,
                records=records,
                records_len_dict=records_len_dict,
                full_seq=full_seq,
                features=features,
                annotator_helper=annotator_helper,
                safety_audit_res=safety_audit_res,
                existing_files=files,
                checkv_res_dict=checkv_res_dict,
                genetic_code_used=effective_code,
                genetic_code_auto_selected=genetic_code_auto_selected,
            )

        except (TaskCancelledError, asyncio.CancelledError):
            logger.info("功能注释流水线已响应取消指令并立即退出: %s", self.task_id)
            return self._handle_cancelled("任务已被用户取消")
        except Exception as exc:
            if self._is_cancelled or self._cancel_token.is_set():
                logger.info("功能注释流水线取消后捕获伴随异常并按已取消收口 (%s): %s", self.task_id, exc)
                return self._handle_cancelled("任务已被用户取消")
            logger.error("功能注释流水线执行失败: %s", exc, exc_info=True)
            err_msg = str(exc)
            annotation_db.mark_failed(self.task_id, err_msg)
            self._broadcast_progress(0, f"注释失败: {err_msg}", err_msg)
            broadcaster.broadcast_sync(
                "annotation_error",
                {"task_id": self.task_id, "error": err_msg, "status": "failed"},
            )
            raise

    def _prepare_input_fasta(self, req: AnnotationRunRequest) -> Path:
        """规范化并生成合法的输入 FASTA 文件"""
        target_fasta = self.work_dir / "input_sequence.fasta"

        if req.fasta_content and req.fasta_content.strip():
            raw_content = req.fasta_content.strip()
            if not raw_content.startswith(">"):
                raw_content = f">Sequence_1\n{raw_content}"
            with open(target_fasta, "w", encoding="utf-8") as f:
                f.write(raw_content)
                f.write("\n")
        elif req.fasta_path and Path(req.fasta_path).exists():
            src_path = Path(req.fasta_path)
            with (
                open(src_path, "r", encoding="utf-8", errors="ignore") as fin,
                open(target_fasta, "w", encoding="utf-8") as fout,
            ):
                for line in fin:
                    if line.startswith(">"):
                        fout.write(f"{line.split()[0]}\n")
                    else:
                        fout.write(line)
        else:
            raise ValueError("未提供有效的 FASTA 序列文本或文件路径")

        with open(target_fasta, "r", encoding="utf-8", errors="ignore") as f:
            records = list(SeqIO.parse(f, "fasta"))
        if not records:
            raise ValueError("解析 FASTA 失败，未检测到有效序列")

        if req.selected_contigs:
            selected_set = set(req.selected_contigs)
            records = [r for r in records if r.id in selected_set]
            if not records:
                raise ValueError("未匹配到任何用户勾选的 Contig 序列")

        filtered = [r for r in records if len(r.seq) >= req.min_contig_len]
        if not filtered:
            filtered = [max(records, key=lambda x: len(x.seq))]

        with open(target_fasta, "w", encoding="utf-8") as f:
            SeqIO.write(filtered, f, "fasta")

        return target_fasta
