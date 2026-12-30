# -*- coding: utf-8 -*-
"""
权威同源数据库多核打捞引擎 (HomologyEngine)
利用 PhageScope 权威参考蛋白库执行 BLASTP 深度同源推断与功能赋予
"""
import logging
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple, Callable

from .base import BaseAnnotationEngine
from ..types import FeatureItem, AnnotationRunRequest
from ..functional_assigner import FunctionalAssigner
from ..fuser import AnnotationFuser
from ....core.bio_services.rbp_classifier import classify_rbp_candidate

logger = logging.getLogger("analysis.annotation.engines.homology")


class HomologyEngine(BaseAnnotationEngine):
    """PhageScope 权威同源打捞引擎"""

    def __init__(self):
        super().__init__(name="PhageScope Homology")
        self.diagnostics: Dict[str, Any] = {}
        self.closest_phages: List[Dict[str, Any]] = []
        self.unavailable_reason: Optional[str] = None

    async def is_available(self) -> bool:
        assigner = FunctionalAssigner()
        ready = assigner.phagescope_dir.exists() and any(assigner.phagescope_dir.glob("phagescope_proteins.p*"))
        if not ready:
            self.unavailable_reason = f"PhageScope 索引不可用: {assigner.phagescope_dir}"
        return ready

    async def run(
        self,
        input_fasta: Path,
        work_dir: Path,
        req: AnnotationRunRequest,
        threads: int,
        prefix: str,
        on_progress: Optional[Callable[[int, str, Optional[str]], None]] = None
    ) -> Tuple[List[FeatureItem], Dict[str, str]]:
        """同源引擎主要作为互补阶段调用，但亦可实现通用接口"""
        return [], {}

    def complement_features(
        self,
        features: List[FeatureItem],
        query_faa: Path,
        work_dir: Path,
        threads: int,
        on_progress: Optional[Callable[[int, str, Optional[str]], None]] = None
    ) -> int:
        """
        对已有的 features 进行针对性同源打捞与属性补全
        返回补全更新的基因数量
        """
        self._raise_if_cancelled("同源打捞前任务已取消")
        if not query_faa.exists() or query_faa.stat().st_size == 0:
            return 0

        # 筛选需要打捞的特征（优先打捞未注释的，或者全量增强）
        unannotated_count = sum(1 for f in features if f.feature_type == "CDS" and AnnotationFuser.is_unannotated(f.product))
        if unannotated_count == 0:
            logger.info("所有 CDS 均已具有明确生物学功能，跳过基础同源打捞")
            return 0

        if on_progress:
            on_progress(10, f"正在比对权威同源数据库 (PhageScope 参考蛋白库，待打捞 {unannotated_count} 个基因)...", None)

        assigner = FunctionalAssigner()
        hits_map = assigner.run_blastp_annotation(
            query_faa=query_faa,
            work_dir=work_dir,
            threads=threads,
            on_progress=on_progress,
            cancel_event=self.cancel_event,
        )
        self._raise_if_cancelled("同源打捞期间任务已取消")

        # 保存各数据库连接/命中诊断与近缘参考噬菌体 (ICTV MSL41 + vOTU)
        self.diagnostics = dict(assigner.diagnostics)
        self.diagnostics["hits_map"] = len(hits_map)
        total_cds = sum(1 for f in features if f.feature_type == "CDS")
        self.closest_phages = []
        for cp in assigner.last_closest_phages:
            item = dict(cp)
            if total_cds > 0:
                item["total_cds"] = total_cds
                new_shared_pct = round(min(100.0, (int(item.get("shared_cds") or 0) / total_cds) * 100.0), 1)
                item["shared_pct"] = new_shared_pct
                if int(item.get("ref_annotated_cds") or 0) <= 0:
                    item["ref_shared_pct"] = new_shared_pct
                    mean_id = float(item.get("mean_identity") or 0.0)
                    item["match_tier"] = "close" if (mean_id >= 60.0 and new_shared_pct >= 25.0) else "distant"
            self.closest_phages.append(item)

        if not hits_map:
            return 0

        updated_count = 0
        rbp_tagged_count = 0
        for feat in features:
            if feat.feature_type != "CDS":
                continue

            hit = (
                hits_map.get(feat.id)
                or hits_map.get(feat.locus_tag)
                or (hits_map.get(feat.protein_id) if feat.protein_id else None)
            )
            feat_len_aa = int(feat.protein_length_aa or len(feat.translation or "") or (feat.length_bp // 3))
            rbp_match = hit.get("rbp_match") if isinstance(hit, dict) else None
            rbp_cls = classify_rbp_candidate(
                feat.product,
                length_aa=feat_len_aa,
                pharbp_hit=rbp_match if isinstance(rbp_match, dict) else None,
            )

            # 1. 先执行常规功能补全（若原本未注释且通过 RBP 门控，也允许用 PhaRBP 描述救活）
            if isinstance(hit, dict):
                cand_product = hit.get("product")
                if cand_product == "Putative receptor-binding protein (PhaRBP)" and not rbp_cls.is_rbp:
                    cand_product = None
                if cand_product:
                    source_name = hit.get("source_db") or "PhageScope"
                    method_desc = "RPS-BLAST" if "CDD" in source_name or "Pfam" in source_name else "BLASTP"
                    cand_data = {
                        "product": cand_product,
                        "gene_name": hit.get("gene_name"),
                        "evidence": f"{method_desc} to {hit.get('target_id', 'Reference')} (Identity: {hit.get('identity', 100)}%, E-value: {hit.get('evalue', '1e-5')})",
                    }
                    if AnnotationFuser.complement_single_feature(feat, cand_data, engine_name=source_name):
                        updated_count += 1
                        # 功能名称更新后重新过一遍统一 RBP 判别门控（如救活成 endolysin 则自动拦截）
                        rbp_cls = classify_rbp_candidate(
                            feat.product,
                            length_aa=feat_len_aa,
                            pharbp_hit=rbp_match if isinstance(rbp_match, dict) else None,
                        )

            # 2. 按精修双源门控挂载 RBP 标签（排除内溶素/标尺/颈部假阳性，补齐 baseplate spike 等强证据）
            if rbp_cls.is_rbp:
                feat.is_rbp = True
                info_payload: Dict[str, Any] = dict(rbp_match) if isinstance(rbp_match, dict) else {}
                info_payload.update(
                    {
                        "confidence_tier": rbp_cls.confidence_tier,
                        "role": rbp_cls.role,
                        "role_weight": rbp_cls.role_weight,
                        "evidence_source": rbp_cls.evidence_source,
                    }
                )
                feat.rbp_info = info_payload
                if isinstance(rbp_match, dict) and "PhaRBP" not in feat.evidence_sources:
                    feat.evidence_sources.append("PhaRBP")
                    rbp_note = (
                        f"[PhaRBP] 同源命中参考 RBP {rbp_match.get('target_id', '')} "
                        f"(相似度 {rbp_match.get('identity', 0)}%, E={rbp_match.get('evalue', '')}, "
                        f"编号 {rbp_match.get('asset_id', '')}, pLDDT={rbp_match.get('plddt_mean', 0):.1f})"
                    )
                    if not feat.notes:
                        feat.notes = rbp_note
                    elif "[PhaRBP]" not in feat.notes:
                        feat.notes = f"{feat.notes}; {rbp_note}"
                rbp_tagged_count += 1
            else:
                feat.is_rbp = False
                feat.rbp_info = None

        self.diagnostics["rbp_tagged"] = rbp_tagged_count
        if on_progress:
            rbp_suffix = f"，检出 {rbp_tagged_count} 个候选 PhaRBP" if rbp_tagged_count > 0 else ""
            on_progress(100, f"权威同源库成功赋予并更新 {updated_count} 个基因的生物学功能{rbp_suffix}...", None)

        return updated_count
