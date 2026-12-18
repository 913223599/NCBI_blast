# -*- coding: utf-8 -*-
"""
泛基因组与比较基因组分析引擎 (PanGenomicsEngine)
负责执行正交基因家族聚类 (Core / Accessory / Unique)、
生活史分型、尾部受体识别比对、裂解系统评估、抗防御基因与 AMG/tRNA 分析。
支持两阶段任务调度、倒排索引聚类、整型 K-mer 过滤与检查点落盘。
"""
import re
import json
import math
import uuid
import random
import logging
from ...core.resource_guard import get_safe_cpu_budget
from pathlib import Path
from datetime import datetime
from typing import Callable, Dict, List, Any, Optional, Tuple, Set

from Bio import SeqIO
import concurrent.futures

from .types import (
    SampleInputItem,
    PanGenomicsRunRequest,
    PanGenomicsResult,
    PanGenomicsSummary,
    OrthologGroup,
    LifestyleItem,
    TailProteinItem,
    LysisProteinItem
)
from ..annotation.manager import get_annotation_manager
from ..annotation.fuser import AnnotationFuser
from ..lifestyle_classifier import classify_phage_lifestyle
from .fast_matcher import fast_seq_identity, get_kmers
from .clusterer import ParallelOrthologClusterer
from .clustering_tree import upgma_hierarchical_clustering, analyze_receptor_orthology
from .ani_calculator import OrthoANICalculator

logger = logging.getLogger("analysis.pan_genomics.engine")


class PanGenomicsEngine:
    """多样本泛基因组比较分析引擎 (支持两阶段调度与检查点落盘)"""

    def __init__(self, root_dir: Optional[Path] = None):
        self.root_dir = Path(root_dir).resolve() if root_dir else Path(__file__).resolve().parents[3]
        self.anno_manager = get_annotation_manager()
        self.results_dir = self.root_dir / "results" / "pan_genomics"
        self.results_dir.mkdir(parents=True, exist_ok=True)

    def _get_max_workers(self, user_threads: Optional[int] = None) -> int:
        """动态计算安全并发线程数 (保留 2 个核心防止卡死，上限 30 核心)"""
        return get_safe_cpu_budget(requested=user_threads or 0, reserve_cores=2, max_cap=30)

    def _save_checkpoint(self, task_id: str, step_name: str, payload: Dict[str, Any]) -> None:
        """分片落盘与断点保护 (Checkpoint)，防止内存长期囤积与 OOM"""
        try:
            task_dir = self.results_dir / task_id
            task_dir.mkdir(parents=True, exist_ok=True)
            chk_file = task_dir / "checkpoint.json"
            meta = {
                "task_id": task_id,
                "step": step_name,
                "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            }
            with open(chk_file, "w", encoding="utf-8") as f:
                json.dump({"meta": meta, "data": payload}, f, ensure_ascii=False)
        except Exception as e:
            logger.warning(f"保存 Checkpoint 失败 (非阻塞): {e}")

    def run_analysis(
        self,
        req: PanGenomicsRunRequest,
        *,
        task_id: Optional[str] = None,
        progress_callback: Optional[Callable[[int, str], None]] = None,
        is_cancelled: Optional[Callable[[], bool]] = None,
    ) -> PanGenomicsResult:
        """
        执行泛基因组与多样本比较分析
        采用两阶段调度流程：
        Stage 1: 并发载入特征并执行轻量特征统计 (生活史/抗防御基因/AMG/分类分布)
        Stage 2: 并发执行矩阵计算与序列比对 (ANI 矩阵/同源聚类/受体比对/裂解盒)
        """
        if len(req.samples) < 2:
            raise ValueError("泛基因组分析至少需要选择 2 个样本")

        def _check_cancel() -> None:
            if is_cancelled is not None and is_cancelled():
                raise InterruptedError("泛基因组分析任务已被用户取消")

        def _report(pct: int, msg: str) -> None:
            if progress_callback is not None:
                try:
                    progress_callback(pct, msg)
                except Exception as exc:
                    logger.debug("泛基因组进度回调异常（非阻塞）: %s", exc)

        _check_cancel()
        resolved_task_id = task_id or f"pan_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        created_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        max_workers = self._get_max_workers(req.threads)

        _report(5, "正在载入样本基因组特征与安全审计数据...")

        # 1. 并发载入各样本预测特征与安全审计数据
        sample_data: Dict[str, Dict[str, Any]] = {}
        sample_names: Dict[str, str] = {}
        total_sample_count = len(req.samples)

        with concurrent.futures.ThreadPoolExecutor(max_workers=min(total_sample_count, max_workers)) as pool:
            future_to_sample = {pool.submit(self._load_sample_features, s): s for s in req.samples}
            for fut in concurrent.futures.as_completed(future_to_sample):
                s_item = future_to_sample[fut]
                loaded = fut.result()
                sample_data[s_item.sample_id] = loaded
                sample_names[s_item.sample_id] = s_item.sample_name

        sample_id_list = list(sample_data.keys())

        # 分片落盘 Stage 0
        self._save_checkpoint(resolved_task_id, "samples_loaded", {"sample_count": total_sample_count})
        _check_cancel()
        _report(25, "正在执行正交同源基因家族聚类...")

        # 2. Stage 1: 优先执行正交同源聚类 (Ortholog Clustering) 并完成全群体同源共识赋权
        clusters = self._cluster_orthologs(
            sample_data=sample_data,
            ident_thresh=req.identity_threshold,
            cov_thresh=req.coverage_threshold,
            max_workers=max_workers
        )

        _check_cancel()
        _report(45, "正在分析生活史安全性、抗防御基因与 AMG 代谢通路...")

        # 3. Stage 2: 并发执行基于统一共识特征的生物学决策分析与矩阵流水线
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as stage2_pool:
            fut_lifestyles = stage2_pool.submit(self._analyze_lifestyles_and_defense, sample_data)
            fut_amg_trna = stage2_pool.submit(self._analyze_amg_and_trna, sample_data)
            fut_cats = stage2_pool.submit(self._calculate_category_distributions, sample_data)

            lifestyles, arms_race_matrix = fut_lifestyles.result()
            amg_genes, trna_profiles, amg_pathway_dist = fut_amg_trna.result()
            cat_distributions = fut_cats.result()

        _check_cancel()
        _report(60, "正在计算全基因组 OrthoANI / OrthoAAI 矩阵...")

        # 3.1 国际标准全基因组 OrthoANI / OrthoAAI 矩阵流水线
        ani_calc_res = self._calculate_ani_matrix(sample_data, max_workers=max_workers)
        ani_matrix = ani_calc_res.get("ani_matrix", {})
        af_matrix = ani_calc_res.get("af_matrix", {})
        ani_taxonomy_matrix = ani_calc_res.get("taxonomy_matrix", {})
        ani_metric_type = ani_calc_res.get("metric_type", "OrthoANI (DNA 1020bp RBH)")

        _check_cancel()
        _report(75, "正在比对尾部受体识别与裂解盒基因...")

        # 3.2 尾部受体识别结构域 (Tail/Spike/RBP) 比对
        tail_proteins, tail_identity_matrix = self._analyze_tail_operons(sample_data, max_workers=max_workers)

        # 3.3 裂解盒操纵子 (Endolysin/Holin/Spanin) 构型分析
        lysis_proteins, lysis_identity_matrix = self._analyze_lysis_cassette(sample_data, max_workers=max_workers)

        # 分片落盘 Stage 2 完成
        self._save_checkpoint(resolved_task_id, "heavy_pipeline_done", {"cluster_count": len(clusters)})
        _check_cancel()
        _report(85, "正在执行 UPGMA 层次聚类与 Heaps' Law 置换拟合...")

        # 4. 生信标准 UPGMA 层次聚类重排
        _, ani_clustering = upgma_hierarchical_clustering(ani_matrix, sample_id_list)
        _, tail_clustering = upgma_hierarchical_clustering(tail_identity_matrix, sample_id_list)
        _, lysis_clustering = upgma_hierarchical_clustering(lysis_identity_matrix, sample_id_list)

        # 5. 统计宏观指标与 Heaps' Law 稀释曲线拟合
        core_clusters = [c for c in clusters if c.cluster_type == "Core"]
        acc_clusters = [c for c in clusters if c.cluster_type == "Accessory"]
        uniq_clusters = [c for c in clusters if c.cluster_type == "Unique"]

        core_genes_cnt = sum(c.total_genes for c in core_clusters)
        acc_genes_cnt = sum(c.total_genes for c in acc_clusters)
        uniq_genes_cnt = sum(c.total_genes for c in uniq_clusters)
        total_genes_cnt = core_genes_cnt + acc_genes_cnt + uniq_genes_cnt

        heaps_law_data = self._calculate_heaps_law_and_dilution_curve(clusters, sample_id_list)

        summary = PanGenomicsSummary(
            total_samples=total_sample_count,
            total_genes=total_genes_cnt,
            total_clusters=len(clusters),
            core_clusters_count=len(core_clusters),
            accessory_clusters_count=len(acc_clusters),
            unique_clusters_count=len(uniq_clusters),
            core_genes_count=core_genes_cnt,
            accessory_genes_count=acc_genes_cnt,
            unique_genes_count=uniq_genes_cnt,
            heaps_law=heaps_law_data
        )

        # 6. 受体靶点两两同源度与正交分类分析
        receptor_analysis = analyze_receptor_orthology(
            tail_matrix=tail_identity_matrix,
            ani_matrix=ani_matrix,
            sample_names=sample_names
        )

        _report(95, "正在生成分析摘要并保存结果...")

        # 7. 生成科研综合综述报告
        scientific_report = self._generate_scientific_synthesis_report(
            summary=summary,
            ani_matrix=ani_matrix,
            lifestyles=lifestyles,
            host_range_prediction=receptor_analysis,
            arms_race_matrix=arms_race_matrix,
            lysis_matrix=lysis_identity_matrix,
            sample_names=sample_names
        )

        result = PanGenomicsResult(
            task_id=resolved_task_id,
            created_at=created_at,
            summary=summary,
            sample_names=sample_names,
            ani_matrix=ani_matrix,
            af_matrix=af_matrix,
            ani_taxonomy_matrix=ani_taxonomy_matrix,
            ani_metric_type=ani_metric_type,
            ani_clustering=ani_clustering,
            clusters=clusters,
            heaps_law=heaps_law_data,
            tail_proteins=tail_proteins,
            tail_identity_matrix=tail_identity_matrix,
            tail_clustering=tail_clustering,
            host_range_prediction=receptor_analysis,
            lifestyles=lifestyles,
            arms_race_matrix=arms_race_matrix,
            lysis_proteins=lysis_proteins,
            lysis_identity_matrix=lysis_identity_matrix,
            lysis_clustering=lysis_clustering,
            amg_genes=amg_genes,
            trna_profiles=trna_profiles,
            amg_pathway_distributions=amg_pathway_dist,
            category_distributions=cat_distributions,
            scientific_synthesis_report=scientific_report
        )

        # 最终结果落盘持久化
        final_file = self.results_dir / resolved_task_id / "result.json"
        try:
            final_file.parent.mkdir(parents=True, exist_ok=True)
            with open(final_file, "w", encoding="utf-8") as f:
                json.dump(result.model_dump(), f, ensure_ascii=False)
        except Exception as e:
            logger.warning(f"保存最终分析结果异常: {e}")

        return result

    def _load_sample_features(self, s: SampleInputItem) -> Dict[str, Any]:
        """载入单个样本的特征列表、安全审计、tRNA 与全长 DNA 序列"""
        features: List[Dict[str, Any]] = []
        safety_audit: Optional[Dict[str, Any]] = None
        dna_seq = ""

        if s.source_type == "task" and s.task_id:
            res = self.anno_manager.get_task_result(s.task_id)
            if res:
                features = res.get("features", [])
                safety_audit = res.get("safety_audit")
                # 尝试从任务工作目录载入原始全长 DNA FASTA
                task_dir = Path(res.get("work_dir", ""))
                fasta_path = task_dir / "input_sequence.fasta"
                if fasta_path.exists():
                    try:
                        with open(fasta_path, "r", encoding="utf-8", errors="ignore") as fa_f:
                            dna_seq = "".join(str(rec.seq) for rec in SeqIO.parse(fa_f, "fasta"))
                    except Exception as _exc:
                        logger.warning("解析泛基因组样本 FASTA 序列失败: %s", _exc)
                if not dna_seq:
                    gbk_files = list(task_dir.glob("*.gbk"))
                    if gbk_files:
                        try:
                            with open(gbk_files[0], "r", encoding="utf-8", errors="ignore") as gb_f:
                                dna_seq = "".join(str(rec.seq) for rec in SeqIO.parse(gb_f, "genbank") if rec.seq)
                        except Exception as _exc:
                            logger.warning("解析泛基因组样本 GenBank 序列失败: %s", _exc)
        elif s.file_path and Path(s.file_path).exists():
            f_path = Path(s.file_path)
            if s.file_type == "gbk" or f_path.suffix.lower() in [".gbk", ".gb"]:
                features, dna_seq = self._parse_gbk_file(f_path)
            elif s.file_type == "faa" or f_path.suffix.lower() in [".faa", ".fasta", ".fa"]:
                features = self._parse_faa_file(f_path)

        standard_features = []
        for idx, f in enumerate(features):
            gene_id = f.get("id") or f.get("locus_tag") or f"GENE_{idx+1:04d}"
            locus = f.get("locus_tag") or gene_id
            prod = f.get("product") or "hypothetical protein"
            cat = AnnotationFuser.infer_category(prod, f.get("notes"))
            seq = f.get("translation") or ""
            start = int(f.get("start", 0))
            end = int(f.get("end", 0))
            strand = f.get("strand") or "+"
            engine = f.get("source_engine") or "Pharokka"

            standard_features.append({
                "id": gene_id,
                "locus_tag": locus,
                "feature_type": f.get("feature_type", "CDS"),
                "product": prod,
                "function": str(f.get("function") or ""),
                "phrog": str(f.get("phrog") or ""),
                "category": cat,
                "translation": seq,
                "length_aa": len(seq) if seq else max(1, (end - start + 1) // 3),
                "start": start,
                "end": end,
                "strand": strand,
                "source_engine": engine,
                # 注释字段可能为 None，统一归一化为空串，避免下游 .lower() 崩溃
                "notes": f.get("notes") or "",
                "evidence": f.get("evidence") or "",
                "evidence_sources": f.get("evidence_sources", []),
                "is_rbp": bool(f.get("is_rbp", False)),
                "rbp_info": f.get("rbp_info"),
            })

        return {
            "sample_id": s.sample_id,
            "sample_name": s.sample_name,
            "features": standard_features,
            "dna_sequence": dna_seq,
            "safety_audit": safety_audit
        }

    def _parse_gbk_file(self, gbk_path: Path) -> Tuple[List[Dict[str, Any]], str]:
        """从外部 GenBank 文件解析特征与全长 DNA"""
        items = []
        dna_parts = []
        try:
            with open(gbk_path, "r", encoding="utf-8", errors="ignore") as f:
                for rec in SeqIO.parse(f, "genbank"):
                    if rec.seq:
                        dna_parts.append(str(rec.seq))
                    for feat in rec.features:
                        if feat.type in ["source", "gene"]:
                            continue
                        q = feat.qualifiers
                        lt = q.get("locus_tag", [feat.id])[0]
                        prod = q.get("product", [q.get("function", ["hypothetical protein"])[0]])[0]
                        trans = q.get("translation", [""])[0]
                        note = q.get("note", [""])[0]
                        start = int(feat.location.start) + 1
                        end = int(feat.location.end)
                        strand = "+" if feat.location.strand >= 0 else "-"

                        items.append({
                            "id": lt,
                            "locus_tag": lt,
                            "feature_type": feat.type,
                            "product": prod,
                            "category": AnnotationFuser.infer_category(prod, note),
                            "translation": trans,
                            "start": start,
                            "end": end,
                            "strand": strand,
                            "source_engine": "External GBK",
                            "notes": note
                        })
        except Exception as e:
            logger.warning(f"Error parsing external GBK {gbk_path}: {e}")
        return items, "".join(dna_parts)

    def _parse_faa_file(self, faa_path: Path) -> List[Dict[str, Any]]:
        """从外部 FASTA 氨基酸文件解析特征"""
        items = []
        try:
            with open(faa_path, "r", encoding="utf-8", errors="ignore") as f:
                for idx, rec in enumerate(SeqIO.parse(f, "fasta")):
                    seq_str = str(rec.seq)
                    desc = rec.description
                    prod = desc.replace(rec.id, "").strip() if desc else "hypothetical protein"
                    if not prod:
                        prod = "hypothetical protein"
                    items.append({
                        "id": rec.id,
                        "locus_tag": rec.id,
                        "feature_type": "CDS",
                        "product": prod,
                        "category": AnnotationFuser.infer_category(prod),
                        "translation": seq_str,
                        "length_aa": len(seq_str),
                        "start": (idx * 300) + 1,
                        "end": (idx + 1) * 300,
                        "strand": "+",
                        "source_engine": "External FAA"
                    })
        except Exception as e:
            logger.warning(f"Error parsing external FAA {faa_path}: {e}")
        return items

    def _cluster_orthologs(
        self,
        sample_data: Dict[str, Dict[str, Any]],
        ident_thresh: float = 0.5,
        cov_thresh: float = 0.5,
        max_workers: Optional[int] = None
    ) -> List[OrthologGroup]:
        """正交同源聚类 (基于倒排索引与多核并行)"""
        workers = max_workers or self._get_max_workers()
        clusterer = ParallelOrthologClusterer(max_workers=workers)
        return clusterer.cluster(
            sample_data=sample_data,
            ident_thresh=ident_thresh,
            cov_thresh=cov_thresh
        )

    def _analyze_tail_operons(
        self,
        sample_data: Dict[str, Dict[str, Any]],
        max_workers: Optional[int] = None
    ) -> Tuple[List[TailProteinItem], Dict[str, Dict[str, Optional[float]]]]:
        """
        提取并对比尾部受体识别模块 (Tail fiber / Tail spike / RBP)。

        算法升级：
        1. 统一接入 `core.bio_services.rbp_classifier` 判别器与注释 `is_rbp` 标签，
           使被 PhaRBP 识别的泛称 `tail protein` 纳入受体比对，同时拦截内溶素/标尺/颈部假阳性；
        2. 采用对称双向最佳匹配均值 (Symmetrical Best-Hit Mean) 计算受体相似度，避免多尾丝中单一保守蛋白掩盖分化；
        3. 若任一样本未检出任何有效受体蛋白，返回 None 而非伪造 0.0%（避免误报正交鸡尾酒）。
        """
        from ...core.bio_services.rbp_classifier import classify_rbp_candidate

        tail_list: List[TailProteinItem] = []
        structural_tail_keywords = [
            ("Major Tail", [r"\b(?:major|minor|distal)\s+tail\b", r"\btail\s+tube\b", r"\btail\s+sheath\b", r"\btail\s+protein\b"]),
            ("Tape Measure", [r"\btape\s+measure\b", r"\btail\s+length\b"]),
        ]

        for sid, sinfo in sample_data.items():
            sname = sinfo["sample_name"]
            for f in sinfo["features"]:
                if f.get("feature_type", "CDS") != "CDS":
                    continue
                prod = str(f.get("product") or "")
                seq = str(f.get("translation") or "")
                len_aa = int(f.get("length_aa") or len(seq))

                # 优先采用统一 RBP 判别器（综合注释 is_rbp/rbp_info 与强 RBP 文本，并受非 RBP 黑名单保护）
                rbp_info = f.get("rbp_info") if isinstance(f.get("rbp_info"), dict) else None
                pharbp_hit = rbp_info if (rbp_info and rbp_info.get("target_id")) else None
                rbp_cls = classify_rbp_candidate(prod, length_aa=len_aa, pharbp_hit=pharbp_hit)

                matched_type: Optional[str] = None
                if rbp_cls.is_rbp:
                    matched_type = rbp_cls.role
                elif f.get("is_rbp") and not rbp_cls.reason.startswith("命中非 RBP"):
                    matched_type = "RBP"
                else:
                    low_prod = prod.lower()
                    for t_name, pats in structural_tail_keywords:
                        if any(re.search(p, low_prod) for p in pats):
                            matched_type = t_name
                            break

                if matched_type:
                    tail_list.append(TailProteinItem(
                        sample_id=sid,
                        sample_name=sname,
                        gene_id=f.get("id") or f.get("locus_tag") or "GENE",
                        locus_tag=f.get("locus_tag") or f.get("id") or "GENE",
                        product=prod or "Tail Protein",
                        tail_type=matched_type,
                        length_aa=len_aa,
                        sequence=seq,
                    ))

        tail_kmers: Dict[int, Set[int]] = {id(t): get_kmers(t.sequence, 3) for t in tail_list}

        sample_ids = list(sample_data.keys())
        identity_matrix: Dict[str, Dict[str, Optional[float]]] = {s1: {s2: None for s2 in sample_ids} for s1 in sample_ids}
        for s in sample_ids:
            identity_matrix[s][s] = 100.0

        pairs = [(sample_ids[i], sample_ids[j]) for i in range(len(sample_ids)) for j in range(i + 1, len(sample_ids))]

        def _best_match_avg(src_list: List[TailProteinItem], dst_list: List[TailProteinItem]) -> float:
            scores: List[float] = []
            for p1 in src_list:
                if not p1.sequence:
                    continue
                km1 = tail_kmers.get(id(p1))
                best = 0.0
                for p2 in dst_list:
                    if not p2.sequence:
                        continue
                    km2 = tail_kmers.get(id(p2))
                    val = fast_seq_identity(
                        p1.sequence, p2.sequence,
                        ident_thresh=max(0.0, best / 100.0),
                        cov_thresh=0.3,
                        kmers1=km1,
                        kmers2=km2,
                    ) * 100.0
                    if val > best:
                        best = val
                    if best >= 99.9:
                        break
                scores.append(best)
            return sum(scores) / len(scores) if scores else 0.0

        def compute_pair_tail(s1: str, s2: str) -> Tuple[str, str, Optional[float]]:
            t_s1 = [t for t in tail_list if t.sample_id == s1 and t.tail_type in ("Tail Fiber", "Tail Spike", "RBP") and t.sequence]
            t_s2 = [t for t in tail_list if t.sample_id == s2 and t.tail_type in ("Tail Fiber", "Tail Spike", "RBP") and t.sequence]
            if not t_s1 or not t_s2:
                return s1, s2, None

            # 对称双向最佳匹配均值：兼顾双侧多条受体蛋白，避免单一保守尾丝掩盖主受体分化
            sim_12 = _best_match_avg(t_s1, t_s2)
            sim_21 = _best_match_avg(t_s2, t_s1)
            return s1, s2, round((sim_12 + sim_21) / 2.0, 2)

        workers = max_workers or self._get_max_workers()
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(compute_pair_tail, p[0], p[1]) for p in pairs]
            for fut in concurrent.futures.as_completed(futures):
                s1, s2, val = fut.result()
                identity_matrix[s1][s2] = val
                identity_matrix[s2][s1] = val

        return tail_list, identity_matrix

    def _analyze_lifestyles_and_defense(self, sample_data: Dict[str, Dict[str, Any]]) -> Tuple[List[LifestyleItem], Dict[str, Dict[str, Any]]]:
        """生活史四态评估、生物安全门控与抗防御基因统计"""
        lifestyles: List[LifestyleItem] = []
        arms_race_matrix: Dict[str, Dict[str, Any]] = {}

        for sid, sinfo in sample_data.items():
            sname = sinfo["sample_name"]
            features = sinfo["features"]
            safety = sinfo.get("safety_audit") or {}

            acr_genes = list(safety.get("anti_crispr_genes") or [])
            amr_genes = list(safety.get("amr_genes") or [])
            vf_genes = list(safety.get("virulent_factors") or [])

            if not acr_genes:
                for f in features:
                    product_text = str(f.get("product") or "").lower()
                    notes_text = str(f.get("notes") or "").lower()
                    if "anti-crispr" in product_text or "anti-crispr" in notes_text:
                        acr_genes.append({
                            "cds_id": f["locus_tag"],
                            "source": f["product"],
                            "identity": 90.0
                        })

            dna_seq = str(sinfo.get("dna_sequence") or "")
            assessment = classify_phage_lifestyle(
                features,
                dna_length_bp=len(dna_seq),
                amr_genes=amr_genes,
                vf_genes=vf_genes,
            )

            lifestyles.append(LifestyleItem(
                sample_id=sid,
                sample_name=sname,
                lifestyle=assessment.lifestyle,
                confidence=assessment.confidence,
                is_safe_for_therapy=assessment.is_safe_for_therapy,
                integrase_count=assessment.integrase_count,
                repressor_count=assessment.repressor_count,
                transposase_count=assessment.transposase_count,
                plasmid_marker_count=assessment.plasmid_marker_count,
                amr_count=assessment.amr_count,
                vf_count=assessment.vf_count,
                safety_status=assessment.safety_status,
                risk_reasons=assessment.risk_reasons,
                markers=[dict(m) for m in assessment.markers],
                explanation=assessment.explanation,
            ))

            arms_race_matrix[sid] = {
                "sample_name": sname,
                "acr_count": len(acr_genes),
                "amr_count": len(amr_genes),
                "vf_count": len(vf_genes),
                "acr_list": acr_genes,
                "amr_list": amr_genes,
                "vf_list": vf_genes
            }

        return lifestyles, arms_race_matrix

    def _analyze_lysis_cassette(
        self,
        sample_data: Dict[str, Dict[str, Any]],
        max_workers: Optional[int] = None
    ) -> Tuple[List[LysisProteinItem], Dict[str, Dict[str, Optional[float]]]]:
        """提取并对比裂解盒 (Endolysin / Holin / Spanin)"""
        lysis_list: List[LysisProteinItem] = []
        lysis_keywords = [
            ("Antiholin", [r"\banti-?holin\b"]),
            ("Holin", [r"\bholin\b", r"\bclass\s+i+\s+holin\b", r"\bpinholin\b"]),
            ("Spanin", [r"\b(?:[io]-)?spanin\b", r"\b(?:outer|inner)\s+membrane\s+spanin\b", r"\brz(?:-like|1)?\b"]),
            ("Endolysin", [r"\bendolysin\b", r"\blysin\b", r"\blysozyme\b", r"\b[a-z0-9'-]*muramidase\b", r"\b[a-z0-9'-]*amidase\b", r"\bmurein\s+hydrolase\b", r"\bpeptidoglycan\s+hydrolase\b", r"\blytic\s+transglycosylase\b"])
        ]

        for sid, sinfo in sample_data.items():
            sname = sinfo["sample_name"]
            for f in sinfo["features"]:
                prod = f["product"].lower().replace("_", " ")
                cat = AnnotationFuser.infer_category(f["product"], f.get("notes"))
                if cat != "Lysis":
                    continue
                matched_role = None
                for role, pats in lysis_keywords:
                    if any(re.search(p, prod) for p in pats):
                        matched_role = role
                        break

                if matched_role:
                    lysis_list.append(LysisProteinItem(
                        sample_id=sid,
                        sample_name=sname,
                        gene_id=f.get("id") or f.get("locus_tag") or "GENE",
                        locus_tag=f.get("locus_tag") or f.get("id") or "GENE",
                        product=f.get("product", "Lysis Protein"),
                        lysis_role=matched_role,
                        length_aa=f.get("length_aa") or len(f.get("translation", "")),
                        start=int(f.get("start", 0)),
                        end=int(f.get("end", 0)),
                        strand=f.get("strand", "+"),
                        sequence=f.get("translation", "")
                    ))

        # 预先提取裂解蛋白整型 K-mer
        lysis_kmers: Dict[int, Set[int]] = {id(ly): get_kmers(ly.sequence, 3) for ly in lysis_list}

        sample_ids = list(sample_data.keys())
        identity_matrix: Dict[str, Dict[str, Optional[float]]] = {s1: {s2: None for s2 in sample_ids} for s1 in sample_ids}
        for s in sample_ids:
            identity_matrix[s][s] = 100.0

        pairs = [(sample_ids[i], sample_ids[j]) for i in range(len(sample_ids)) for j in range(i + 1, len(sample_ids))]

        def compute_pair_lysis(s1: str, s2: str) -> Tuple[str, str, Optional[float]]:
            ly_s1 = [ly for ly in lysis_list if ly.sample_id == s1 and ly.lysis_role == "Endolysin" and ly.sequence]
            ly_s2 = [ly for ly in lysis_list if ly.sample_id == s2 and ly.lysis_role == "Endolysin" and ly.sequence]
            if not ly_s1 or not ly_s2:
                # 缺失 Endolysin 时回退全裂解盒蛋白（Holin/Spanin），仍无则返回 None 而非伪造 0%
                ly_s1 = [ly for ly in lysis_list if ly.sample_id == s1 and ly.sequence]
                ly_s2 = [ly for ly in lysis_list if ly.sample_id == s2 and ly.sequence]
            if not ly_s1 or not ly_s2:
                return s1, s2, None

            best_ident = 0.0
            for p1 in ly_s1:
                km1 = lysis_kmers.get(id(p1))
                for p2 in ly_s2:
                    current_cutoff = best_ident / 100.0
                    km2 = lysis_kmers.get(id(p2))
                    id_val = fast_seq_identity(p1.sequence, p2.sequence, ident_thresh=current_cutoff, cov_thresh=0.3, kmers1=km1, kmers2=km2) * 100.0
                    if id_val > best_ident:
                        best_ident = id_val
                    if best_ident >= 99.9:
                        break
                if best_ident >= 99.9:
                    break
            return s1, s2, round(best_ident, 2)

        workers = max_workers or self._get_max_workers()
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(compute_pair_lysis, p[0], p[1]) for p in pairs]
            for fut in concurrent.futures.as_completed(futures):
                s1, s2, val = fut.result()
                identity_matrix[s1][s2] = val
                identity_matrix[s2][s1] = val

        return lysis_list, identity_matrix

    def _analyze_amg_and_trna(self, sample_data: Dict[str, Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], Dict[str, List[Dict[str, Any]]], Dict[str, Dict[str, int]]]:
        """提取辅助代谢基因 (AMG) 与 tRNA 谱，并按生化通路细分归类"""
        amg_list: List[Dict[str, Any]] = []
        trna_profiles: Dict[str, List[Dict[str, Any]]] = {}
        amg_pathway_dist: Dict[str, Dict[str, int]] = {}

        pathway_keywords = [
            ("核苷酸合成与代谢 (Nucleotide Pool)", [r"kinase", r"reductase", r"phoh", r"nrda", r"nrdb", r"thya", r"dutpase", r"thymidylate", r"nucleotidyltransferase"]),
            ("翻译修饰与表观干预 (Translation/Epigenetic)", [r"acetyltransferase", r"gnat", r"methyltransferase", r"queuosine", r"tgt", r"ribosyltransferase"]),
            ("碳源糖基水解与能量 (Carbon & Energy)", [r"hydrolase", r"glycosyl", r"esterase", r"transaldolase", r"psba", r"psbd", r"zwf", r"phosphogluconate"]),
            ("铁摄取与抗逆应激 (Stress & Cofactor)", [r"chaperone", r"ferritin", r"iron", r"glutaredoxin", r"thioredoxin", r"iscs", r"suf"])
        ]

        for sid, sinfo in sample_data.items():
            sname = sinfo["sample_name"]
            trna_items = []
            p_counts = {p[0]: 0 for p in pathway_keywords}
            p_counts["其他代谢 (Other AMG)"] = 0

            for f in sinfo["features"]:
                ftype = f.get("feature_type", "")
                prod = f["product"].lower()
                cat = AnnotationFuser.infer_category(f["product"], f.get("notes"))

                if ftype == "CDS" and cat == "Metabolism & AMG":
                    matched_pathway = None
                    for pname, pats in pathway_keywords:
                        if any(re.search(p, prod) for p in pats):
                            matched_pathway = pname
                            break
                    actual_pathway = matched_pathway or "其他代谢 (Other AMG)"
                    p_counts[actual_pathway] += 1

                    amg_list.append({
                        "sample_id": sid,
                        "sample_name": sname,
                        "locus_tag": f.get("locus_tag") or f.get("id") or "GENE",
                        "product": f["product"],
                        "pathway": actual_pathway,
                        "length_aa": f.get("length_aa") or len(f.get("translation", "")),
                        "start": int(f.get("start", 0)),
                        "end": int(f.get("end", 0))
                    })

                if ftype in ["tRNA", "tmRNA"]:
                    trna_items.append({
                        "locus_tag": f.get("locus_tag") or f.get("id") or "tRNA",
                        "type": ftype,
                        "product": f["product"],
                        "start": int(f.get("start", 0)),
                        "end": int(f.get("end", 0)),
                        "strand": f.get("strand", "+")
                    })

            trna_profiles[sid] = trna_items
            amg_pathway_dist[sid] = p_counts

        return amg_list, trna_profiles, amg_pathway_dist

    def _calculate_category_distributions(self, sample_data: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, int]]:
        """统计各样本在 10 大标准功能分类中的基因数量"""
        all_cats = [
            "Head & Packaging",
            "Tail & Host Interaction",
            "Replication & Repair",
            "Lysis",
            "Transcription & Regulation",
            "Defense & Host Interaction",
            "Metabolism & AMG",
            "Integration & Excision",
            "Other Functional",
            "Hypothetical"
        ]
        distributions: Dict[str, Dict[str, int]] = {}

        for sid, sinfo in sample_data.items():
            dist = {c: 0 for c in all_cats}
            for f in sinfo["features"]:
                if f["feature_type"] == "CDS":
                    cat = AnnotationFuser.infer_category(f["product"], f.get("notes"))
                    if cat not in dist:
                        dist[cat] = 0
                    dist[cat] += 1
            distributions[sid] = dist

        return distributions

    def _calculate_ani_matrix(
        self,
        sample_data: Dict[str, Dict[str, Any]],
        max_workers: Optional[int] = None
    ) -> Dict[str, Any]:
        """
        计算样本两两之间的全基因组 OrthoANI (DNA 核酸水平) 或全蛋白质组 OrthoAAI
        严格遵循 ICTV 噬菌体分类标准与 OrthoANIu 正交双向最佳切片比对体系：
        1. 针对 DNA 序列执行 1020 bp 标准切片正交双向最佳对齐 (RBH)
        2. 若缺失 DNA 全长序列则切换为全蛋白质组双向 BBH (OrthoAAI)
        3. 序列一致性 (ANI) 与基因组覆盖度 (AF) 解耦计算，远缘无显著同源输出 None
        """
        sample_ids = list(sample_data.keys())
        dna_dict = {sid: sample_data[sid].get("dna_sequence", "") for sid in sample_ids}

        # 提取各样本全量有效 CDS 蛋白序列与其整型 3-mer (用于缺失 DNA 时的 OrthoAAI 降级)
        sample_prot_seqs: Dict[str, List[Tuple[str, Any]]] = {}
        for sid in sample_ids:
            raw_seqs = [
                f.get("translation", "") 
                for f in sample_data[sid]["features"] 
                if f.get("feature_type") == "CDS" and f.get("translation") and len(f.get("translation", "")) >= 15
            ]
            sample_prot_seqs[sid] = [(sq, get_kmers(sq, 3)) for sq in raw_seqs]

        calc = OrthoANICalculator()
        return calc.compute_matrix(
            sample_ids=sample_ids,
            dna_sequences=dna_dict,
            sample_prot_seqs=sample_prot_seqs,
            max_workers=max_workers
        )

    def _generate_scientific_synthesis_report(
        self,
        summary: PanGenomicsSummary,
        ani_matrix: Dict[str, Dict[str, float]],
        lifestyles: List[LifestyleItem],
        host_range_prediction: Dict[str, Any],
        arms_race_matrix: Dict[str, Dict[str, Any]],
        lysis_matrix: Dict[str, Dict[str, Optional[float]]],
        sample_names: Dict[str, str]
    ) -> Dict[str, Any]:
        """多样本比较基因组学规则评估报告"""
        lytic_cnt = sum(1 for item in lifestyles if item.lifestyle == "Lytic")
        safe_lytic_cnt = sum(1 for item in lifestyles if item.is_safe_for_therapy)
        temp_cnt = sum(1 for item in lifestyles if item.lifestyle == "Temperate")
        uncertain_cnt = sum(1 for item in lifestyles if item.lifestyle == "Uncertain")
        unknown_cnt = sum(1 for item in lifestyles if item.lifestyle == "Unknown")
        amr_vf_risk_cnt = sum(1 for item in lifestyles if item.amr_count > 0 or item.vf_count > 0)
        total_acr = sum(v.get("acr_count", 0) for v in arms_race_matrix.values())

        report_summary = (
            f"本次比较分析共包含 {summary.total_samples} 个噬菌体基因组，累计 {summary.total_genes} 个预测 CDS 编码区。"
            f"正交聚类共得到 {summary.total_clusters} 个同源家族，其中核心基因 (Core) {summary.core_clusters_count} 个，"
            f"附属基因 (Accessory) {summary.accessory_clusters_count} 个，特异基因 (Unique) {summary.unique_clusters_count} 个。"
        )

        safety_parts = [
            f"检出 {lytic_cnt} 株烈性噬菌体（其中 {safe_lytic_cnt} 株符合治疗安全标准，AMR=0 且 VF=0）",
            f"{temp_cnt} 株温和型噬菌体",
        ]
        if uncertain_cnt > 0:
            safety_parts.append(f"{uncertain_cnt} 株存在转座/阻遏或截短可疑信号（待核查）")
        if unknown_cnt > 0:
            safety_parts.append(f"{unknown_cnt} 株因序列不完整标记为未知")
        if amr_vf_risk_cnt > 0:
            safety_parts.append(f"{amr_vf_risk_cnt} 株携带耐药或毒力基因需拦截")

        complementary_pairs = (
            host_range_prediction.get("orthogonal_pairs")
            or host_range_prediction.get("synergy_pairs")
            or []
        )
        insights = [
            {
                "title": "泛基因组核心基因构成",
                "content": f"核心基因 (Core) 占总基因家族的 {round(summary.core_clusters_count / max(1, summary.total_clusters) * 100, 1)}%，主要集中于主衣壳蛋白、终末酶大亚基及 DNA 聚合酶等结构与复制必需模块。"
            },
            {
                "title": "生活史安全性与合规评估",
                "content": "；".join(safety_parts) + "。温和型、疑似溶原及携带 AMR/VF 风险株已标记拦截。"
            },
            {
                "title": "宿主识别与鸡尾酒配对建议",
                "content": f"受体识别模块比对共发现 {len(complementary_pairs)} 对优势互补配对组合，可优先选择尾丝 C 端差异较大的菌株进行组合。"
            },
            {
                "title": "Anti-CRISPR (Acr) 抗防御基因",
                "content": f"共检出 {total_acr} 个 Anti-CRISPR (Acr) 候选基因，提示相关菌株可能具有拮抗宿主 CRISPR-Cas 系统的潜能。"
            }
        ]

        return {
            "report_title": f"{summary.total_samples} 株噬菌体比较基因组学分析报告",
            "report_summary": report_summary,
            "insights": insights,
            "lytic_count": lytic_cnt,
            "safe_lytic_count": safe_lytic_cnt,
            "temperate_count": temp_cnt,
            "uncertain_count": uncertain_cnt,
            "unknown_count": unknown_cnt,
            "amr_vf_risk_count": amr_vf_risk_cnt,
            "total_acr_count": total_acr
        }

    def _calculate_heaps_law_and_dilution_curve(
        self,
        clusters: List[OrthologGroup],
        sample_ids: List[str]
    ) -> Dict[str, Any]:
        """计算泛基因组稀释曲线（100 次固定种子随机排列置换）与 Heaps' Law 拟合"""
        total_n = len(sample_ids)
        if total_n < 2:
            return {}

        n_permutations = 100
        rng = random.Random(42)

        sample_cluster_indices: Dict[str, Set[int]] = {sid: set() for sid in sample_ids}
        for c_idx, c in enumerate(clusters):
            for sid in c.samples_present:
                if sid in sample_cluster_indices:
                    sample_cluster_indices[sid].add(c_idx)

        pan_by_k: List[List[int]] = [[] for _ in range(total_n)]
        core_by_k: List[List[int]] = [[] for _ in range(total_n)]
        gamma_samples: List[float] = []

        x_vals = [math.log(k) for k in range(1, total_n + 1)]
        x_mean = sum(x_vals) / len(x_vals)
        denominator = sum((x - x_mean) ** 2 for x in x_vals)

        for _ in range(n_permutations):
            perm = list(sample_ids)
            rng.shuffle(perm)

            pan_set: Set[int] = set()
            core_set: Optional[Set[int]] = None
            perm_pan_counts: List[int] = []

            for k_idx, sid in enumerate(perm):
                cset = sample_cluster_indices[sid]
                pan_set |= cset
                if core_set is None:
                    core_set = set(cset)
                else:
                    core_set &= cset

                pan_cnt = len(pan_set)
                core_cnt = len(core_set)
                pan_by_k[k_idx].append(pan_cnt)
                core_by_k[k_idx].append(core_cnt)
                perm_pan_counts.append(pan_cnt)

            if len(x_vals) >= 2 and denominator > 0 and max(perm_pan_counts) > 0:
                y_vals = [math.log(max(1, cnt)) for cnt in perm_pan_counts]
                y_mean = sum(y_vals) / len(y_vals)
                numerator = sum((x - x_mean) * (y - y_mean) for x, y in zip(x_vals, y_vals))
                gamma_samples.append(numerator / denominator)

        if gamma_samples:
            gamma = sum(gamma_samples) / len(gamma_samples)
        else:
            logger.debug(
                "Heaps' Law 拟合采样点不足或样本同源簇为空（samples=%s, clusters=%s），显式使用默认 gamma=0.3",
                total_n,
                len(clusters),
            )
            gamma = 0.3

        curve_points: List[Dict[str, Any]] = []
        for k_idx in range(total_n):
            p_vals = pan_by_k[k_idx]
            c_vals = core_by_k[k_idx]
            p_mean = sum(p_vals) / n_permutations
            p_std = math.sqrt(sum((v - p_mean) ** 2 for v in p_vals) / n_permutations)
            c_mean = sum(c_vals) / n_permutations
            c_std = math.sqrt(sum((v - c_mean) ** 2 for v in c_vals) / n_permutations)
            curve_points.append({
                "n": k_idx + 1,
                "pan_count": round(p_mean, 2),
                "core_count": round(c_mean, 2),
                "mean": round(p_mean, 2),
                "std": round(p_std, 3),
                "core_mean": round(c_mean, 2),
                "core_std": round(c_std, 3),
            })

        gamma_rounded = round(gamma, 3)
        alpha = round(1.0 - gamma, 3)
        is_open = alpha < 1.0

        return {
            "alpha": alpha,
            "gamma": gamma_rounded,
            "is_open": is_open,
            "n_permutations": n_permutations,
            "type_label": "开放型泛基因组 (Open Pan-Genome)" if is_open else "闭合型泛基因组 (Closed Pan-Genome)",
            "explanation": (
                f"Heaps' Law 拟合参数 alpha = {alpha} (< 1.0)，泛基因组尚未饱和，新增基因组仍持续引入新基因家族。"
            ) if is_open else (
                f"Heaps' Law 拟合参数 alpha = {alpha} (>= 1.0)，泛基因组趋于饱和闭合，新增基因组引入新基因的速率明显下降。"
            ),
            "dilution_curve": curve_points
        }
