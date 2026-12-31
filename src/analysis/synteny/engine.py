# -*- coding: utf-8 -*-
"""
SyntenyEngine - 多基因组共线性比较分析核心编排引擎。
协同多源加载、多核并行比对、多 Contig 参考引导重排定向、链化与结构变异检测，
并复用 OrthoANICalculator 计算成对 ANI / AF 相似性矩阵。
"""
from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from ...core.resource_guard import get_safe_cpu_budget
from ..pan_genomics.ani_calculator import OrthoANICalculator
from .aligner import RawContigHit, SyntenyAligner
from .chaining import (
    chain_hits_with_diagnostics,
    compute_pair_metrics,
    detect_unaligned_islands,
    map_raw_hits_to_global,
    reorder_and_orient_genome,
    suggest_track_order,
)
from .loader import LoadedGenome, load_genome_source
from .types import (
    SyntenyAlignmentHit,
    SyntenyBlock,
    SyntenyPairMetrics,
    SyntenyResult,
    SyntenyRunRequest,
    SyntenySummary,
    SyntenyUnalignedIsland,
)

logger = logging.getLogger("analysis.synteny.engine")
MAX_PERSISTED_HITS = 8000


class SyntenyEngine:
    """基因组共线性分析管线执行器。"""

    def __init__(
        self,
        root_dir: Optional[Path] = None,
        force_fallback_aligner: bool = False,
    ) -> None:
        self.root_dir = Path(root_dir).resolve() if root_dir is not None else Path(__file__).resolve().parents[3]
        self.aligner = SyntenyAligner(force_fallback=force_fallback_aligner)

    @staticmethod
    def _check_cancel(is_cancelled: Optional[Callable[[], bool]]) -> None:
        if is_cancelled and is_cancelled():
            raise InterruptedError("共线性分析任务已取消")

    @staticmethod
    def _emit_progress(
        progress_callback: Optional[Callable[[int, str], None]],
        pct: int,
        msg: str,
    ) -> None:
        if progress_callback:
            progress_callback(max(0, min(100, int(pct))), msg)

    @staticmethod
    def _resolve_effective_mode(req: SyntenyRunRequest, genomes: List[LoadedGenome]) -> str:
        if req.align_mode != "auto":
            return req.align_mode
        if all(g.has_annotation and len(g.features) >= 3 for g in genomes):
            return "hybrid"
        return "blastn"

    @staticmethod
    def _build_comparison_pairs(n: int, ref_idx: int, scope: str) -> List[Tuple[int, int, bool]]:
        """返回 [(target_idx, query_idx, is_adjacent)] 列表。"""
        pairs: List[Tuple[int, int, bool]] = []
        seen: set[Tuple[int, int]] = set()
        if scope == "adjacent":
            for i in range(n - 1):
                pairs.append((i, i + 1, True))
        elif scope == "reference":
            for i in range(n):
                if i == ref_idx:
                    continue
                is_adj = abs(i - ref_idx) == 1
                pairs.append((ref_idx, i, is_adj))
        else:
            for i in range(n):
                for j in range(i + 1, n):
                    is_adj = (j - i) == 1
                    pairs.append((i, j, is_adj))
        dedup: List[Tuple[int, int, bool]] = []
        for a, b, adj in pairs:
            key = (min(a, b), max(a, b))
            if key not in seen:
                seen.add(key)
                dedup.append((a, b, adj))
        return dedup

    def _align_pairs_parallel(
        self,
        pair_jobs: List[Tuple[int, int, LoadedGenome, LoadedGenome]],
        *,
        align_mode: str,
        req: SyntenyRunRequest,
        task_id: str,
        transformed: bool,
        is_cancelled: Optional[Callable[[], bool]],
    ) -> Dict[Tuple[int, int], Tuple[List[RawContigHit], str]]:
        """按安全 CPU 预算切分外层成对并发与单任务 BLAST 线程数，兼顾速度与主机响应。"""
        if not pair_jobs:
            return {}
        budget = get_safe_cpu_budget(reserve_cores=2)
        outer_workers = max(1, min(len(pair_jobs), max(1, budget // 2), 6))
        threads_per_job = max(1, budget // outer_workers)

        def _worker(job: Tuple[int, int, LoadedGenome, LoadedGenome]) -> Tuple[Tuple[int, int], List[RawContigHit], str]:
            idx_t, idx_q, g_t, g_q = job
            eff_min_id = req.min_identity
            eff_min_len = req.min_alignment_length
            if align_mode in ("protein", "tblastx") and req.min_identity >= 65.0 and req.align_mode == "auto":
                eff_min_id = 35.0
            hits, engine_name = self.aligner.align_pair(
                query=g_q,
                target=g_t,
                mode=align_mode,
                min_identity=eff_min_id,
                min_align_len=eff_min_len,
                evalue=req.evalue,
                threads=threads_per_job,
                task_id=task_id,
                transformed=transformed,
                is_cancelled=is_cancelled,
            )
            return (idx_t, idx_q), hits, engine_name

        results: Dict[Tuple[int, int], Tuple[List[RawContigHit], str]] = {}
        if outer_workers > 1 and len(pair_jobs) > 1:
            with ThreadPoolExecutor(max_workers=outer_workers) as pool:
                for key, hits, eng in pool.map(_worker, pair_jobs):
                    results[key] = (hits, eng)
        else:
            for job in pair_jobs:
                key, hits, eng = _worker(job)
                results[key] = (hits, eng)
        return results

    def _supplement_hybrid_protein_hits(
        self,
        *,
        pair_specs: List[Tuple[int, int, bool]],
        genomes: List[LoadedGenome],
        all_pair_raw: Dict[Tuple[int, int], Tuple[List[RawContigHit], str]],
        used_engines: set[str],
        warnings: List[str],
        req: SyntenyRunRequest,
        task_id: str,
        progress_callback: Optional[Callable[[int, str], None]],
        is_cancelled: Optional[Callable[[], bool]],
    ) -> None:
        """hybrid 混合模式：对双方均含蛋白特征且核酸命中覆盖不足的基因组对补充蛋白同源比对。"""
        prot_jobs: List[Tuple[int, int, LoadedGenome, LoadedGenome]] = []
        for idx_t, idx_q, _is_adj in pair_specs:
            g_t = genomes[idx_t]
            g_q = genomes[idx_q]
            if not (any(f.translation for f in g_t.features) and any(f.translation for f in g_q.features)):
                continue
            nuc_hits, _eng = all_pair_raw.get((idx_t, idx_q), ([], ""))
            nuc_cov_bp = sum(h.align_length for h in nuc_hits)
            min_genome_len = max(1, min(g_t.total_length, g_q.total_length))
            if not nuc_hits or (nuc_cov_bp / min_genome_len) < 0.20:
                prot_jobs.append((idx_t, idx_q, g_t, g_q))
        if not prot_jobs:
            return
        self._check_cancel(is_cancelled)
        self._emit_progress(progress_callback, 64, f"正在为 {len(prot_jobs)} 组低核酸覆盖配对补充蛋白同源比对...")
        prot_req = req.model_copy(
            update={
                "min_identity": min(req.min_identity, 35.0),
                "min_alignment_length": min(req.min_alignment_length, 150),
            }
        )
        prot_res = self._align_pairs_parallel(
            prot_jobs,
            align_mode="protein",
            req=prot_req,
            task_id=task_id,
            transformed=True,
            is_cancelled=is_cancelled,
        )
        hybrid_protein_pairs = 0
        for key, (p_hits, p_eng) in prot_res.items():
            if p_hits:
                prev_hits, prev_eng = all_pair_raw.get(key, ([], ""))
                merged_eng = " + ".join(e for e in (prev_eng, p_eng) if e)
                all_pair_raw[key] = (prev_hits + p_hits, merged_eng)
                hybrid_protein_pairs += 1
            elif p_eng:
                used_engines.add(p_eng)
        if hybrid_protein_pairs > 0:
            warnings.append(
                f"混合模式已为 {hybrid_protein_pairs} 组核酸低覆盖/无命中配对自动补充蛋白同源共线性比对"
            )
        else:
            warnings.append(
                f"混合模式已对 {len(prot_jobs)} 组核酸低覆盖/无命中配对补充蛋白同源比对，当前阈值下未检出额外命中（远缘株系可尝试调低最小一致度）"
            )

    def run_analysis(
        self,
        req: SyntenyRunRequest,
        *,
        task_id: Optional[str] = None,
        progress_callback: Optional[Callable[[int, str], None]] = None,
        is_cancelled: Optional[Callable[[], bool]] = None,
    ) -> SyntenyResult:
        started = time.monotonic()
        resolved_task_id = task_id or f"syn_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        warnings: List[str] = []

        if len(req.genomes) < 2:
            raise ValueError("共线性分析至少需要 2 条基因组")

        self._check_cancel(is_cancelled)
        self._emit_progress(progress_callback, 8, f"正在加载 {len(req.genomes)} 条基因组序列与特征...")

        predict_orf = req.predict_orf_if_missing or req.align_mode in ("protein", "hybrid")
        genomes: List[LoadedGenome] = []
        used_ids: set[str] = set()
        for idx, spec in enumerate(req.genomes):
            self._check_cancel(is_cancelled)
            base_gid = (spec.source_id or f"g{idx + 1}").strip()
            gid = base_gid if base_gid not in used_ids else f"{base_gid}_{idx + 1}"
            used_ids.add(gid)
            loaded = load_genome_source(
                spec,
                self.root_dir,
                genome_id=gid,
                predict_orf_if_missing=predict_orf,
            )
            genomes.append(loaded)

        self._disambiguate_duplicate_labels(genomes)

        ref_idx = min(max(0, req.reference_index), len(genomes) - 1)
        genomes[ref_idx].is_reference = True
        ref_genome = genomes[ref_idx]

        eff_mode = self._resolve_effective_mode(req, genomes)
        align_engine_mode = "blastn" if eff_mode == "hybrid" else eff_mode
        if eff_mode == "protein" and any(not g.features for g in genomes):
            warnings.append("部分基因组无注释蛋白且无法原位预测 ORF，已自动回退为核苷酸 blastn 共线性比对")
            align_engine_mode = "blastn"
        if align_engine_mode == "tblastx" and (
            self.aligner.force_fallback or not self.aligner.probe_capabilities().get("tblastx")
        ):
            warnings.append("当前环境不可用 tblastx（缺失可执行文件或处于离线降级模式），已自动回退为核苷酸级共线性比对")

        # 阶段 2：若启用了参考引导重排/定向或环状对齐，先将所有非参考基因组与参考做一次快速初对齐
        reordered_total = 0
        flipped_total = 0
        circular_shifted_total = 0
        ref_pre_hits: Dict[int, Tuple[List[RawContigHit], str]] = {}
        used_engines: set[str] = set()

        if req.auto_orient_and_order or req.auto_circular_shift:
            self._check_cancel(is_cancelled)
            self._emit_progress(progress_callback, 24, "正在执行多 Contig 参考引导定向与重排预对齐...")
            pre_jobs = [(ref_idx, idx, ref_genome, g) for idx, g in enumerate(genomes) if idx != ref_idx]
            pre_res = self._align_pairs_parallel(
                pre_jobs,
                align_mode=align_engine_mode,
                req=req,
                task_id=resolved_task_id,
                transformed=False,
                is_cancelled=is_cancelled,
            )
            for idx, g in enumerate(genomes):
                if idx == ref_idx:
                    continue
                hits_raw, eng = pre_res.get((ref_idx, idx), ([], ""))
                if eng:
                    used_engines.add(eng)
                reord_cnt, flip_cnt, circ_cnt = reorder_and_orient_genome(
                    g,
                    ref_genome,
                    hits_raw,
                    auto_orient_and_order=req.auto_orient_and_order,
                    auto_circular_shift=req.auto_circular_shift,
                )
                reordered_total += reord_cnt
                flipped_total += flip_cnt
                circular_shifted_total += circ_cnt
                # 若未翻转且未环状旋转，直接复用本次预对齐结果避免重复计算
                no_seq_change = not any(c.flipped or c.circular_shift_bp > 0 for c in g.contigs)
                if no_seq_change:
                    ref_pre_hits[idx] = (hits_raw, eng)

        # 阶段 3：构建正式比对任务对（按 transformed=True 在统一坐标系下精算）
        self._check_cancel(is_cancelled)
        pair_specs = self._build_comparison_pairs(len(genomes), ref_idx, req.comparison_scope)
        self._emit_progress(progress_callback, 48, f"正在并行执行 {len(pair_specs)} 组基因组共线性比对...")

        jobs_to_run: List[Tuple[int, int, LoadedGenome, LoadedGenome]] = []
        cached_pair_hits: Dict[Tuple[int, int], Tuple[List[RawContigHit], str]] = {}
        for idx_t, idx_q, _is_adj in pair_specs:
            if idx_t == ref_idx and idx_q in ref_pre_hits:
                cached_pair_hits[(idx_t, idx_q)] = ref_pre_hits[idx_q]
            else:
                jobs_to_run.append((idx_t, idx_q, genomes[idx_t], genomes[idx_q]))

        computed_hits = self._align_pairs_parallel(
            jobs_to_run,
            align_mode=align_engine_mode,
            req=req,
            task_id=resolved_task_id,
            transformed=True,
            is_cancelled=is_cancelled,
        )
        all_pair_raw: Dict[Tuple[int, int], Tuple[List[RawContigHit], str]] = {
            **cached_pair_hits,
            **computed_hits,
        }

        # hybrid 混合模式：对双方均含蛋白特征且核酸命中覆盖不足的基因组对，自动补充蛋白同源比对
        if eff_mode == "hybrid":
            self._supplement_hybrid_protein_hits(
                pair_specs=pair_specs,
                genomes=genomes,
                all_pair_raw=all_pair_raw,
                used_engines=used_engines,
                warnings=warnings,
                req=req,
                task_id=resolved_task_id,
                progress_callback=progress_callback,
                is_cancelled=is_cancelled,
            )

        # 阶段 4：构建标准化 Track、链化共线性区块、识别结构变异与特异岛
        self._check_cancel(is_cancelled)
        self._emit_progress(progress_callback, 72, "正在链化共线性区块、识别倒位/易位与特异岛...")
        tracks = [g.to_track() for g in genomes]
        transformed_seqs = {g.genome_id: g.concat_sequence(transformed=True) for g in genomes}

        all_blocks: List[SyntenyBlock] = []
        all_hits: List[SyntenyAlignmentHit] = []
        all_islands: List[SyntenyUnalignedIsland] = []
        pair_metrics_list: List[SyntenyPairMetrics] = []
        filtered_repeat_total = 0

        # 阶段 5：可选复用 OrthoANICalculator 计算全两两 ANI & AF 矩阵
        ani_matrix: Dict[str, Dict[str, Optional[float]]] = {}
        af_matrix: Dict[str, Dict[str, float]] = {}
        taxonomy_matrix: Dict[str, Dict[str, str]] = {}
        if req.include_ani_matrix:
            self._check_cancel(is_cancelled)
            self._emit_progress(progress_callback, 82, "正在计算成对全基因组 ANI 与对齐覆盖度矩阵...")
            try:
                ani_calc = OrthoANICalculator()
                if self.aligner.force_fallback:
                    ani_calc.blastn_path = None
                ani_res = ani_calc.compute_matrix(
                    sample_ids=[g.genome_id for g in genomes],
                    dna_sequences=transformed_seqs,
                )
                ani_matrix = ani_res.get("ani_matrix") or {}
                af_matrix = ani_res.get("af_matrix") or {}
                taxonomy_matrix = ani_res.get("taxonomy_matrix") or {}
            except Exception as exc:
                logger.warning("计算共线性辅助 ANI 矩阵失败（已跳过）: %s", exc)
                warnings.append(f"辅助 ANI 矩阵计算跳过: {exc}")

        for p_idx, (idx_t, idx_q, is_adj) in enumerate(pair_specs, start=1):
            g_t = genomes[idx_t]
            g_q = genomes[idx_q]
            t_t = tracks[idx_t]
            t_q = tracks[idx_q]
            raw_list, eng = all_pair_raw.get((idx_t, idx_q), ([], ""))
            if eng:
                used_engines.add(eng)

            prefix = f"p{p_idx}"
            mapped_hits = map_raw_hits_to_global(raw_list, query=g_q, target=g_t, pair_prefix=prefix)
            chain_diag = chain_hits_with_diagnostics(
                mapped_hits,
                query_len=g_q.total_length,
                target_len=g_t.total_length,
                min_block_length=req.min_block_length,
                max_gap_bp=req.max_gap_bp,
                is_adjacent_pair=is_adj,
                pair_prefix=prefix,
                primary_only=req.primary_only,
            )
            blocks = chain_diag.blocks
            filtered_repeat_total += chain_diag.filtered_repeat_count
            all_blocks.extend(blocks)
            all_hits.extend(chain_diag.kept_hits)

            # 对相邻对或对参考对检测特异插入/缺失岛；使用未过滤重复前的全部有效匹配区块，避免塌缩重复误报特异岛
            if is_adj or idx_t == ref_idx:
                islands = detect_unaligned_islands(
                    t_t,
                    t_q,
                    transformed_seqs[t_t.genome_id],
                    transformed_seqs[t_q.genome_id],
                    chain_diag.all_candidate_blocks,
                    min_island_length=req.min_island_length,
                    pair_prefix=prefix,
                )
                all_islands.extend(islands)

            ani_val = (ani_matrix.get(t_t.genome_id) or {}).get(t_q.genome_id)
            af_val = (af_matrix.get(t_t.genome_id) or {}).get(t_q.genome_id)
            tax_call = (taxonomy_matrix.get(t_t.genome_id) or {}).get(t_q.genome_id, "")
            pair_metrics_list.append(
                compute_pair_metrics(
                    t_t,
                    t_q,
                    blocks,
                    is_adjacent=is_adj,
                    ani=ani_val,
                    af=af_val,
                    taxonomy_call=tax_call,
                )
            )

        # 截断超大原始命中列表以控制磁盘与前端传输体积（按长度/得分保留主命中）
        if len(all_hits) > MAX_PERSISTED_HITS:
            all_hits.sort(key=lambda h: (h.align_length, h.bitscore), reverse=True)
            all_hits = all_hits[:MAX_PERSISTED_HITS]
            warnings.append(f"底层局部比对片段超过 {MAX_PERSISTED_HITS} 条，已按长度保留前 {MAX_PERSISTED_HITS} 条；宏观区块不受影响")

        col_blocks = sum(1 for b in all_blocks if b.event_type == "collinear")
        inv_blocks = sum(1 for b in all_blocks if b.event_type == "inversion")
        tra_blocks = sum(1 for b in all_blocks if b.event_type == "translocation")
        mean_cov = (
            round(
                sum((pm.coverage_a_pct + pm.coverage_b_pct) * 0.5 for pm in pair_metrics_list)
                / len(pair_metrics_list),
                2,
            )
            if pair_metrics_list
            else 0.0
        )
        valid_ids = [pm.mean_identity for pm in pair_metrics_list if pm.mean_identity > 0]
        mean_id = round(sum(valid_ids) / len(valid_ids), 2) if valid_ids else 0.0
        duration = round(max(0.01, time.monotonic() - started), 2)

        if not all_blocks and eff_mode == "blastn":
            warnings.append("核酸级比对未检出满足阈值的共线性区块，若待比较基因组进化距离较远（如异属噬菌体），建议切换为「六框翻译 (tblastx)」或调低最小一致度")

        suggested = suggest_track_order(
            [t.genome_id for t in tracks],
            ref_genome.genome_id,
            ani_matrix,
            pair_metrics_list,
        )

        task_name = (req.task_name or "").strip() or self._default_name(tracks)
        summary = SyntenySummary(
            genome_count=len(tracks),
            pair_count=len(pair_metrics_list),
            align_mode_used=eff_mode,
            engine_used=", ".join(sorted(used_engines)) or align_engine_mode,
            total_blocks=len(all_blocks),
            collinear_blocks=col_blocks,
            inversion_blocks=inv_blocks,
            translocation_blocks=tra_blocks,
            island_count=len(all_islands),
            mean_coverage_pct=mean_cov,
            mean_identity=mean_id,
            reordered_contigs_count=reordered_total,
            flipped_contigs_count=flipped_total,
            circular_shifted_contigs_count=circular_shifted_total,
            primary_only=req.primary_only,
            filtered_repeat_blocks_count=filtered_repeat_total,
            duration_seconds=duration,
        )
        self._emit_progress(progress_callback, 96, "正在汇总并写入共线性分析结果...")
        return SyntenyResult(
            task_id=resolved_task_id,
            task_name=task_name,
            created_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            reference_genome_id=ref_genome.genome_id,
            align_mode=req.align_mode,
            comparison_scope=req.comparison_scope,
            summary=summary,
            genomes=tracks,
            pair_metrics=pair_metrics_list,
            blocks=all_blocks,
            hits=all_hits,
            islands=all_islands,
            ani_matrix=ani_matrix,
            af_matrix=af_matrix,
            suggested_order=suggested,
            warnings=warnings,
            metadata={"capabilities": self.aligner.probe_capabilities()},
        )

    @staticmethod
    def _disambiguate_duplicate_labels(genomes: List[LoadedGenome]) -> None:
        """当多条输入基因组重名（如多次拼接同一菌株）时，自动附加类型/序号后缀便于图件区分。"""
        counts: Dict[str, int] = {}
        for g in genomes:
            counts[g.label] = counts.get(g.label, 0) + 1
        seen_by_label: Dict[str, int] = {}
        for g in genomes:
            if counts.get(g.label, 0) <= 1:
                continue
            seq_idx = seen_by_label.get(g.label, 0) + 1
            seen_by_label[g.label] = seq_idx
            suffix_parts: List[str] = []
            if g.sample_type:
                suffix_parts.append(str(g.sample_type))
            suffix_parts.append(f"#{seq_idx}")
            g.label = f"{g.label} ({'·'.join(suffix_parts)})"

    @staticmethod
    def _default_name(tracks: List[Any]) -> str:
        names = [str(t.label)[:20] for t in tracks[:2]]
        if len(tracks) == 2 and len(names) == 2:
            return f"{names[0]} vs {names[1]}"
        if len(tracks) >= 3 and len(names) >= 2:
            return f"{names[0]}、{names[1]} 等 {len(tracks)} 株共线性"
        return f"基因组共线性_{len(tracks)}株"
