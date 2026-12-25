# -*- coding: utf-8 -*-
"""
PhageTaxonomyWorkflow - 第 0-8 步噬菌体分类鉴定与发表级建树科研流水线编排器
串联：
  Step 0-1: INPHARED Mash 初筛 -> VIRIDIC-wgANI 精算矩阵与 ICTV 阈值预判
  Step 2:   参考集策展 (ICTV代表 + 邻近属 + 外群) -> 缓存/NCBI 断点下载 -> 可选 CheckV -> dRep 去冗余 -> Treemmer 降采样
  Step 3:   标志基因 TerL 批量精准提取 (55 PHROGs HMM) 或备选全基因组蛋白质组树 (DIAMOND S_G)
  Step 4:   MAFFT (L-INS-i / E-INS-i / --auto) + ClipKIT (-m kpic) 位点修剪
  Step 5:   IQ-TREE 3/2 (-m MFP -B 1000 -bnni -alrt 1000 --seed 42) + 外群定根 + BIC 追踪
  Step 6-8: 双支持值与 ANI-树拓扑一致性质检 -> iTOL 全套模板生成 -> 交付 ZIP 归档
"""
import hashlib
import json
import logging
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..core.checkpoint import CheckpointManager, StageCache
from ..core.fasta_io import iter_fasta_records, read_fasta_records
from ..core.id_codec import IdCodec
from ..core.profiler import SequenceProfiler
from ..delivery.bundle_exporter import DeliveryBundleExporter
from ..delivery.itol_generator import ItolTemplateGenerator
from ..delivery.label_formatter import clean_phage_description, enrich_node_metadata
from ..delivery.publication_renderer import PublicationTreeRenderer
from ..delivery.qc_auditor import PhageDeliveryQcAuditor
from ..engines.ani.inphared_index import InpharedRecord
from ..engines.ani.mash_screener import MashScreener, merge_hits_round_robin
from ..engines.ani.viridic_ani import ViridicAniCalculator
from ..engines.marker.proteome_tree import ProteomeTreeEngine
from ..engines.marker.terl_extractor import TerlExtractor
from ..engines.msa.aligner import MultiSequenceAligner
from ..engines.reference.dereplicator import PhageDereplicator
from ..engines.reference.ref_curator import PhageReferenceCurator
from ..engines.reference.treemmer_pruner import TreemmerPruner
from ..engines.tree.fasttree import FastTreeEngine
from ..engines.tree.iqtree import IQTreeEngine
from ..engines.trimmer import AlignmentTrimmer
from ..models.errors import InvalidInputError, PhyloCancelledError, PhyloError
from ..models.schemas import (
    AniEngineType,
    AniScreenResult,
    DeliveryScopeConfig,
    PhyloJobConfig,
    PhyloJobRecord,
    PublicationFigureRequest,
    ReferenceCandidate,
)
from .postprocess import compute_tree_metrics, extract_leaf_names, reroot_midpoint, reroot_outgroup

logger = logging.getLogger("phylo.phage_workflow")


def _get_phagescope_index() -> Optional[Any]:
    """懒加载本地 PhageScope 2.1 SQLite 索引（无库或旧版无索引时静默返回 None）。"""
    try:
        from src.core.bio_services.phagescope_index import PhageScopeIndex
        from src.workbench.models.tool_config import ToolConfig

        ps_dir = ToolConfig.get_db_dir("phagescope")
        if not ps_dir:
            return None
        idx = PhageScopeIndex(Path(ps_dir))
        return idx if idx.has_sqlite() else None
    except Exception as exc:
        logger.debug("跳过加载 PhageScope 离线索引: %s", exc)
        return None


def _select_publication_layouts(leaf_count: int) -> Tuple[str, ...]:
    """根据真实叶节点数决定自动离线渲染的发表级布局组合。"""
    if leaf_count > 60:
        return ("composite", "circular", "rectangular")
    return ("circular", "rectangular")


def _write_query_multifasta(records: List[Tuple[str, str]], dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    dedup_ids = IdCodec.deduplicate_ids([r[0] for r in records])
    with open(dest, "w", encoding="utf-8", newline="\n") as fh:
        for qid, (_raw_id, seq) in zip(dedup_ids, records, strict=True):
            clean = seq.replace("*", "").strip().upper()
            fh.write(f">{qid}\n")
            for pos in range(0, len(clean), 80):
                fh.write(clean[pos : pos + 80] + "\n")
    return dest


def select_matrix_genomes(
    genome_paths: Dict[str, Path],
    query_ids: List[str],
    max_items: int,
) -> Dict[str, Path]:
    """
    按第 1 步精算矩阵条目数上限截取待精算基因组，保持“查询株 -> 近邻参考株”的原有顺序。
    查询株数量始终优先保留，避免多查询株任务被截断后丢失查询序列。
    """
    cap = max(int(max_items), len(query_ids))
    if len(genome_paths) <= cap:
        return genome_paths
    return {acc: genome_paths[acc] for acc in list(genome_paths)[:cap]}


def run_ani_screening(
    query_records: List[Tuple[str, str]],
    scope: DeliveryScopeConfig,
    ani_engine: AniEngineType,
    work_dir: Path,
    threads: int = 0,
    cancel_event: Optional[threading.Event] = None,
    on_log: Optional[Callable[[str], None]] = None,
    set_runner: Optional[Callable[[Any], None]] = None,
) -> AniScreenResult:
    """独立执行第 1 步 ANI 预判（Mash 全库初筛 + 下载 Top 近邻精算 VIRIDIC-wgANI/FastANI/skani）。"""
    cancel_ev = cancel_event or threading.Event()
    work_dir.mkdir(parents=True, exist_ok=True)

    dedup_ids = IdCodec.deduplicate_ids([r[0] for r in query_records])
    norm_queries = [(qid, r[1]) for qid, r in zip(dedup_ids, query_records, strict=True)]
    query_fa = _write_query_multifasta(norm_queries, work_dir / "queries.fasta")

    screener = MashScreener(cancel_event=cancel_ev, on_log=on_log)
    if set_runner:
        set_runner(screener)
    mash_hits, mash_cmd = screener.screen_against_inphared(
        query_fasta=query_fa,
        work_dir=work_dir,
        top_k=scope.mash_top_k,
        threads=threads,
    )
    raw_per_query_top = getattr(screener, "last_per_query_top", None) or {}
    if set_runner:
        set_runner(None)

    mash_map: Dict[str, Tuple[float, float, Optional[InpharedRecord]]] = {
        h.ref_accession: (round(h.distance, 4), h.mash_ani, h.meta) for h in mash_hits
    }
    for q_list in raw_per_query_top.values():
        for h in q_list:
            prev = mash_map.get(h.ref_accession)
            if prev is None or h.distance < prev[0]:
                mash_map[h.ref_accession] = (round(h.distance, 4), h.mash_ani, h.meta)

    per_query_hits_tuple: Optional[
        Dict[str, List[Tuple[str, float, float, Optional[InpharedRecord]]]]
    ] = None
    if raw_per_query_top:
        per_query_hits_tuple = {
            qid: [(h.ref_accession, round(h.distance, 4), h.mash_ani, h.meta) for h in q_list]
            for qid, q_list in raw_per_query_top.items()
        }

    # 精算矩阵条目数由第 0 步 ani_matrix_max 控制（含查询株，默认 16 = 1 查询 + 15 近邻）；
    # 多查询时按查询轮询分配近邻槽位，避免单一高丰度属垄断矩阵名额
    matrix_cap = max(2, scope.ani_matrix_max)
    neighbor_slots = max(0, matrix_cap - len(dedup_ids))
    ordered_matrix_hits = (
        merge_hits_round_robin(raw_per_query_top, top_k=neighbor_slots)
        if len(raw_per_query_top) > 1 and neighbor_slots > 0
        else mash_hits[:neighbor_slots]
    )
    curator = PhageReferenceCurator(cancel_event=cancel_ev, on_log=on_log)
    screen_cands: List[ReferenceCandidate] = []
    for qid, qseq in norm_queries:
        screen_cands.append(
            ReferenceCandidate(
                accession=qid,
                name=qid,
                role="query",
                source="workspace",
                selected=True,
                genome_length=len(qseq),
            )
        )
    # 若提供本地离线参考目录也纳入预判
    if scope.local_ref_dir and Path(scope.local_ref_dir).is_dir():
        for fp in sorted(Path(scope.local_ref_dir).iterdir())[:20]:
            if fp.is_file() and fp.suffix.lower() in (".fasta", ".fas", ".fa", ".fna"):
                recs = read_fasta_records(fp)
                for rec in recs:
                    raw_id = (rec.id or "").strip()
                    acc = raw_id if (len(recs) > 1 and raw_id) else fp.stem
                    if acc not in {c.accession for c in screen_cands}:
                        screen_cands.append(
                            ReferenceCandidate(
                                accession=acc,
                                name=acc,
                                role="neighbor",
                                source="local_dir",
                                selected=True,
                                genome_length=len(rec.seq) if rec.seq is not None else 0,
                                local_path=str(fp.resolve()),
                            )
                        )

    for h in ordered_matrix_hits:
        if h.ref_accession in {c.accession for c in screen_cands}:
            continue
        meta = h.meta
        screen_cands.append(
            ReferenceCandidate(
                accession=h.ref_accession,
                name=h.ref_accession,
                role="ictv_rep" if meta and meta.is_ictv_classified else "neighbor",
                selected=True,
                genome_length=meta.genome_length if meta else 0,
                gc_content=meta.gc_content if meta else 0.0,
                host=meta.host if meta else "",
                genus=meta.genus if meta else "",
                family=meta.family if meta else "",
                order=meta.order_name if meta else "",
                is_ictv_classified=bool(meta and meta.is_ictv_classified),
            )
        )

    genome_paths, fetch_warnings = curator.fetch_genomes(
        candidates=screen_cands,
        query_fasta_dir=work_dir / "query_fastas",
        query_records=norm_queries,
        work_dir=work_dir,
    )
    genome_paths = select_matrix_genomes(genome_paths, dedup_ids, matrix_cap)

    viridic = ViridicAniCalculator(cancel_event=cancel_ev, on_log=on_log)
    if set_runner:
        set_runner(viridic)

    if len(genome_paths) >= 2 and ani_engine != "mash":
        labels, wgani_mat, af_mat, pair_details, eng_ver, ani_cmd = viridic.compute_matrix_from_fastas(
            genome_fastas=genome_paths,
            work_dir=work_dir,
            engine=ani_engine,
            threads=threads,
        )
        cmd_preview = f"{mash_cmd} && {ani_cmd}".strip(" &")
        actual_eng = ani_engine
    else:
        labels = [
            c.accession for c in screen_cands if c.accession in genome_paths or c.role == "neighbor"
        ][:matrix_cap]
        n = len(labels)
        wgani_mat = [[0.0] * n for _ in range(n)]
        af_mat = [[0.0] * n for _ in range(n)]
        pair_details = {}
        for i in range(n):
            wgani_mat[i][i] = 100.0
            af_mat[i][i] = 100.0
            for j in range(i + 1, n):
                a, b = labels[i], labels[j]
                if a in dedup_ids and b in mash_map:
                    mani = mash_map[b][1]
                    wgani_mat[i][j] = wgani_mat[j][i] = mani
                    pair_details[(a, b)] = (mani, mani, 0.0, 0.0)
                elif b in dedup_ids and a in mash_map:
                    mani = mash_map[a][1]
                    wgani_mat[i][j] = wgani_mat[j][i] = mani
                    pair_details[(b, a)] = (mani, mani, 0.0, 0.0)
        eng_ver = "Mash-fallback"
        cmd_preview = mash_cmd
        actual_eng = "mash"

    if set_runner:
        set_runner(None)

    result = viridic.build_screen_result(
        query_ids=dedup_ids,
        mash_hits_map=mash_map,
        matrix_labels=labels,
        wgani_matrix=wgani_mat,
        af_matrix=af_mat,
        pair_details=pair_details,
        scope=scope,
        engine_used=actual_eng,
        engine_version=eng_ver,
        command_preview=cmd_preview,
        per_query_hits=per_query_hits_tuple,
    )
    if fetch_warnings:
        result.warnings.extend(fetch_warnings)
    return result


class PhageTaxonomyWorkflow:
    """在 PhyloJobExecutor 线程内执行完整 8 步噬菌体分类鉴定与交付。"""

    @staticmethod
    def _stage1_ani_screening(
        record: PhyloJobRecord,
        norm_queries: List[Tuple[str, str]],
        dedup_ids: List[str],
        scope: DeliveryScopeConfig,
        job_dir: Path,
        cancel_ev: threading.Event,
        log_fn: Callable[[str], None],
        stage_fn: Callable[..., None],
        set_runner: Callable[[Any], None],
        commands_used: List[str],
    ) -> AniScreenResult:
        """Stage 1：复用前端已算 ANI 或重新执行 Mash + VIRIDIC-wgANI 预判并落盘。"""
        cfg = record.config
        t1 = time.time()
        ani_json_path = job_dir / "ani_screen.json"
        pre = cfg.precomputed_ani_result

        if pre is not None and set(pre.query_ids) == set(dedup_ids):
            ani_result = pre
            record.ani_result = ani_result
            if ani_result.command_preview:
                commands_used.append(ani_result.command_preview)
            ani_json_path.write_text(
                json.dumps(ani_result.model_dump(), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            record.artifacts["ani_json"] = str(ani_json_path)
            log_fn("[ANI 复用] 已直接复用第 1 步预判的 Mash + VIRIDIC-wgANI 矩阵，跳过重复全库扫描。")
            stage_fn(
                "ani_screen",
                "cached",
                25,
                "已复用第 1 步 ANI 预判结果",
                cached=True,
                elapsed=time.time() - t1,
                artifact=str(ani_json_path),
            )
            return ani_result

        stage_fn("ani_screen", "running", 12, "第 1 步：执行 INPHARED Mash 初筛与 VIRIDIC-wgANI 预判...")
        ani_result = run_ani_screening(
            query_records=norm_queries,
            scope=scope,
            ani_engine=cfg.ani_engine,
            work_dir=job_dir / "step1_ani",
            threads=cfg.threads,
            cancel_event=cancel_ev,
            on_log=log_fn,
            set_runner=set_runner,
        )
        record.ani_result = ani_result
        if ani_result.command_preview:
            commands_used.append(ani_result.command_preview)
        ani_json_path.write_text(
            json.dumps(ani_result.model_dump(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        record.artifacts["ani_json"] = str(ani_json_path)
        log_fn(f"[ANI 结论] {ani_result.summary_call}")
        for w in ani_result.warnings:
            log_fn(f"[ANI 提示] {w}")
        stage_fn(
            "ani_screen",
            "completed",
            25,
            "ANI 预判完成",
            elapsed=time.time() - t1,
            artifact=str(ani_json_path),
        )
        return ani_result

    @staticmethod
    def _enrich_candidates_from_phagescope(candidates: List[ReferenceCandidate]) -> int:
        """用本地 PhageScope 2.1 SQLite 为缺失分类/宿主的候选参考噬菌体补齐 ICTV MSL41 元数据。"""
        idx = _get_phagescope_index()
        if idx is None or not candidates:
            return 0

        target_accs = {c.accession for c in candidates if c.role != "query" and c.accession}
        if not target_accs:
            return 0

        try:
            phage_map: Dict[str, Dict[str, Any]] = idx.lookup_phages(target_accs)
        except Exception as exc:
            logger.debug("PhageScope 离线分类补全查询失败: %s", exc)
            return 0

        filled = 0
        for c in candidates:
            if c.role == "query":
                continue
            meta = phage_map.get(c.accession)
            if not meta:
                continue
            changed = False
            if not c.genus and meta.get("genus"):
                c.genus = str(meta["genus"])
                changed = True
            if not c.family and meta.get("family"):
                c.family = str(meta["family"])
                changed = True
            if not c.order and meta.get("order"):
                c.order = str(meta["order"])
                changed = True
            if not c.host and meta.get("host"):
                c.host = str(meta["host"])
                changed = True
            if not c.genome_length and meta.get("length"):
                c.genome_length = int(meta["length"])
                changed = True
            if not c.is_ictv_classified and (meta.get("ictv_id") or meta.get("genus") or meta.get("family")):
                c.is_ictv_classified = True
                changed = True
            if changed:
                filled += 1
        return filled

    @staticmethod
    def _stage2_curate_and_dereplicate(
        cfg: PhyloJobConfig,
        norm_queries: List[Tuple[str, str]],
        ani_result: AniScreenResult,
        scope: DeliveryScopeConfig,
        job_dir: Path,
        cancel_ev: threading.Event,
        log_fn: Callable[[str], None],
        stage_fn: Callable[..., None],
        set_runner: Callable[[Any], None],
    ) -> Tuple[List[ReferenceCandidate], Dict[str, Path], Optional[str]]:
        """Stage 2：策展参考集、获取基因组、CheckV 过滤、dRep 去冗余与 Treemmer 降采样。"""
        t2 = time.time()
        stage_fn("curate_derep", "running", 32, "第 2 步：组装代表性参考集、去冗余与外群校准...")
        curator = PhageReferenceCurator(cancel_event=cancel_ev, on_log=log_fn)
        candidates = (
            list(cfg.selected_references)
            if cfg.selected_references
            else curator.curate_candidates(norm_queries, ani_result, scope)
        )
        outgroup_set = set(cfg.outgroup_ids)
        ani_hit_map = {h.accession: h for h in ani_result.top_hits}
        for c in candidates:
            if c.accession in outgroup_set:
                c.role = "outgroup"
                c.selected = True
            if c.accession in ani_hit_map:
                h = ani_hit_map[c.accession]
                c.wg_ani = c.wg_ani if c.wg_ani is not None else (h.wg_ani or h.mash_ani)
                c.genus = c.genus or h.genus
                c.family = c.family or h.family
                c.host = c.host or h.host
                if h.is_query_anchor:
                    c.is_query_anchor = True

        ps_filled = PhageTaxonomyWorkflow._enrich_candidates_from_phagescope(candidates)
        if ps_filled > 0:
            log_fn(f"[PhageScope] 离线补全 {ps_filled} 株候选参考的 ICTV 分类与宿主元数据")

        ref_dir = job_dir / "step2_references"
        set_runner(curator)
        genome_paths, fetch_warns = curator.fetch_genomes(
            candidates=candidates,
            query_fasta_dir=ref_dir / "queries",
            query_records=norm_queries,
            work_dir=ref_dir,
        )
        for fw in fetch_warns:
            log_fn(f"[参考获取] {fw}")

        if scope.enable_checkv:
            genome_paths, cv_warns = curator.filter_by_checkv(
                genome_paths=genome_paths,
                candidates=candidates,
                work_dir=ref_dir,
                min_completeness=scope.checkv_min_completeness,
                threads=cfg.threads,
            )
            for cw in cv_warns:
                log_fn(f"[CheckV] {cw}")
        set_runner(None)

        if len(genome_paths) < 3:
            raise InvalidInputError(
                f"有效可用基因组不足 3 条（当前仅获取 {len(genome_paths)} 条），请检查网络、本地参考目录或调整筛选条件。"
            )

        derep = PhageDereplicator(cancel_event=cancel_ev, on_log=log_fn)
        set_runner(derep)
        ani_mat_tuple = (
            (ani_result.matrix_labels, ani_result.wgani_matrix)
            if ani_result.matrix_labels and ani_result.wgani_matrix
            else None
        )
        genome_paths, derep_stats = derep.dereplicate(
            genome_paths=genome_paths,
            candidates=candidates,
            work_dir=ref_dir,
            pa_threshold=scope.derep_ani,
            min_length=scope.derep_min_len,
            threads=cfg.threads,
            ani_matrix=ani_mat_tuple,
        )
        set_runner(None)
        log_fn(f"[去冗余] {derep_stats['tool']}: {derep_stats['before']} -> {derep_stats['after']} 条")

        pruner = TreemmerPruner(cancel_event=cancel_ev, on_log=log_fn)
        set_runner(pruner)
        genome_paths, trim_ref_stats = pruner.prune_if_needed(
            genome_paths=genome_paths,
            candidates=candidates,
            work_dir=ref_dir,
            target_count=scope.treemmer_target,
            threads=cfg.threads,
        )
        set_runner(None)
        if int(trim_ref_stats.get("removed", 0)) > 0:
            log_fn(
                f"[Treemmer] {trim_ref_stats['tool']}: {trim_ref_stats['before']} -> {trim_ref_stats['after']} 条"
            )

        stage_fn(
            "curate_derep",
            "completed",
            45,
            f"参考集最终保留 {len(genome_paths)} 条基因组",
            elapsed=time.time() - t2,
        )
        active_outgroups = [
            c.accession for c in candidates if c.selected and c.role == "outgroup" and c.accession in genome_paths
        ]
        return candidates, genome_paths, (active_outgroups[0] if active_outgroups else None)

    @staticmethod
    def _compute_dataset_hash(genome_paths: Dict[str, Path]) -> str:
        ref_hasher = hashlib.sha256()
        for acc in sorted(genome_paths.keys()):
            ref_hasher.update(acc.encode("utf-8"))
            ref_hasher.update(genome_paths[acc].read_bytes()[:4096])
        return ref_hasher.hexdigest()

    @staticmethod
    def _stage3_to_5_proteome_branch(
        record: PhyloJobRecord,
        scope: DeliveryScopeConfig,
        genome_paths: Dict[str, Path],
        job_dir: Path,
        raw_nwk_path: Path,
        cancel_ev: threading.Event,
        log_fn: Callable[[str], None],
        stage_fn: Callable[..., None],
        set_runner: Callable[[Any], None],
    ) -> Dict[str, Any]:
        """备选分支：全基因组共享蛋白质组树 (DIAMOND S_G + BioNJ/UPGMA)。"""
        cfg = record.config
        t_m = time.time()
        tree_method = scope.proteome_tree_method
        dist_mode = "one_minus_sg" if tree_method == "upgma" else "log_sg"
        stage_fn(
            "marker_extract",
            "running",
            62,
            f"第 3 步 (备选)：计算全基因组共享蛋白质组矩阵 (ViPTree S_G, {tree_method.upper()})...",
        )
        prot_engine = ProteomeTreeEngine(cancel_event=cancel_ev, on_log=log_fn)
        set_runner(prot_engine)
        dist_csv = job_dir / "distance_matrix.csv"
        _, marker_report = prot_engine.build_proteome_tree(
            genome_fastas=genome_paths,
            work_dir=job_dir / "step3_proteome",
            output_nwk=raw_nwk_path,
            dist_npy=job_dir / "proteome_dist.npy",
            dist_csv=dist_csv,
            threads=cfg.threads,
            tree_method=tree_method,
            distance_mode=dist_mode,
            use_gpu=cfg.use_gpu,
        )
        set_runner(None)
        record.marker_report = marker_report
        record.artifacts["distance_csv"] = str(dist_csv)
        stage_fn(
            "marker_extract",
            "completed",
            82,
            "全基因组蛋白质组树构建完成",
            elapsed=time.time() - t_m,
            artifact=str(raw_nwk_path),
        )
        stage_fn("msa", "skipped", 84, "蛋白质组树路径已跳过单基因比对")
        stage_fn("trim", "skipped", 86, "蛋白质组树路径无需 MSA 修剪")
        stage_fn("tree", "completed", 90, f"DIAMOND S_G + {tree_method.upper()} 建树完成", artifact=str(raw_nwk_path))
        return {
            "trim_stats": None,
            "best_model": None,
            "best_model_bic": None,
            "iqtree_cmd": None,
            "treefile_path": None,
            "trimmed_msa_path": None,
        }

    @staticmethod
    def _stage3_to_5_terl_branch(
        record: PhyloJobRecord,
        genome_paths: Dict[str, Path],
        dataset_hash: str,
        primary_outgroup: Optional[str],
        job_dir: Path,
        raw_nwk_path: Path,
        cache: StageCache,
        cancel_ev: threading.Event,
        log_fn: Callable[[str], None],
        stage_fn: Callable[..., None],
        set_runner: Callable[[Any], None],
    ) -> Dict[str, Any]:
        """标准分支：TerL 提取 -> MAFFT -> ClipKIT -> IQ-TREE / FastTree。"""
        cfg = record.config
        t_m = time.time()
        stage_fn("marker_extract", "running", 54, "第 3 步：批量预测 ORF 并精确提取大末端酶亚基 (TerL)...")
        terl_dir = job_dir / "step3_terl"
        terl_faa = terl_dir / "terl_proteins.faa"
        extractor = TerlExtractor(cancel_event=cancel_ev, on_log=log_fn)
        set_runner(extractor)
        _, marker_report = extractor.extract_terl(
            genome_fastas=genome_paths,
            work_dir=terl_dir,
            output_faa=terl_faa,
            threads=cfg.threads,
        )
        set_runner(None)
        record.marker_report = marker_report
        record.artifacts["terl_fasta"] = str(terl_faa)
        if marker_report.extracted_count < 3:
            raise PhyloError(
                f"成功提取到 TerL 的基因组不足 3 条（仅 {marker_report.extracted_count}/{marker_report.total_genomes} 条），"
                "建议切换为「全基因组蛋白质组树 (DIAMOND S_G)」进行宏观定位。"
            )
        stage_fn(
            "marker_extract",
            "completed",
            62,
            f"TerL 提取完成 ({marker_report.extracted_count}/{marker_report.total_genomes})",
            elapsed=time.time() - t_m,
            artifact=str(terl_faa),
        )

        terl_records = [
            (str(rec.id).strip(), str(rec.seq).strip().upper())
            for rec in iter_fasta_records(terl_faa)
            if str(rec.id).strip() and str(rec.seq).strip()
        ]
        sanitized_terl = job_dir / "sanitized_terl.fasta"
        _, codec = SequenceProfiler.write_sanitized_fasta(terl_records, sanitized_terl, job_dir / "id_map.json")
        short_outgroup = next(
            (sid for sid, orig in codec.short_to_orig.items() if primary_outgroup and orig == primary_outgroup),
            None,
        )

        # Step 4A: MSA
        t_msa = time.time()
        msa_strategy = cfg.msa_strategy
        msa_tool = cfg.msa if cfg.msa != "none" else "mafft"
        stage_fn("msa", "running", 70, f"第 4 步：执行 {msa_tool.upper()} ({msa_strategy}) 蛋白多序列比对...")
        msa_fasta = job_dir / "terl_aligned.fasta"
        msa_key = cache.make_key(dataset_hash, f"phage_msa_{msa_tool}", {"strategy": msa_strategy, "mode": "terl"})
        if cfg.use_cache and cache.restore_files("msa", msa_key, {"terl_aligned.fasta": msa_fasta}):
            log_fn(f"[Cache Hit] 命中 TerL 比对缓存 ({msa_key})")
            stage_fn("msa", "cached", 75, "命中 TerL 比对缓存", cached=True, elapsed=time.time() - t_msa, artifact=str(msa_fasta))
        else:
            aligner = MultiSequenceAligner(cancel_event=cancel_ev, on_log=log_fn)
            set_runner(aligner)
            aligner.align(
                input_fasta=sanitized_terl,
                output_fasta=msa_fasta,
                tool=msa_tool,
                strategy=msa_strategy,  # type: ignore[arg-type]
                threads=cfg.threads,
                max_seq_len=0,
            )
            set_runner(None)
            if cfg.use_cache:
                cache.store_files("msa", msa_key, {"terl_aligned.fasta": msa_fasta})
            stage_fn("msa", "completed", 75, f"{msa_tool.upper()} ({msa_strategy}) 比对完成", elapsed=time.time() - t_msa, artifact=str(msa_fasta))
        record.artifacts["aligned_fasta"] = str(msa_fasta)

        # Step 4B: ClipKIT 修剪
        t_trim = time.time()
        trim_mode = cfg.trim_mode if cfg.trim_mode != "none" else "kpic"
        stage_fn("trim", "running", 78, f"第 4 步：执行比对后修剪 ({trim_mode})...")
        trimmed_msa_path = job_dir / "terl_trimmed.fasta"
        _, trim_stats = AlignmentTrimmer.trim_with_mode(
            input_msa=msa_fasta,
            output_msa=trimmed_msa_path,
            mode=trim_mode,  # type: ignore[arg-type]
            max_gap_ratio=cfg.trim_gap_threshold or 0.5,
            cancel_event=cancel_ev,
            on_log=log_fn,
        )
        record.artifacts["trimmed_fasta"] = str(trimmed_msa_path)
        log_fn(
            f"[Trimmer] ({trim_stats['tool']}) 保留 {trim_stats['kept_cols']}/{trim_stats['original_cols']} 列, "
            f"简约信息位点 PI={trim_stats['parsimony_informative_sites']}"
        )
        stage_fn("trim", "completed", 82, f"比对修剪完成 ({trim_stats['kept_cols']} 列)", elapsed=time.time() - t_trim, artifact=str(trimmed_msa_path))

        # Step 5: ML 建树
        t_tree = time.time()
        best_model: Optional[str] = None
        best_model_bic: Optional[float] = None
        iqtree_cmd: Optional[str] = None
        treefile_path: Optional[Path] = None

        if cfg.engine == "fasttree":
            stage_fn("tree", "running", 86, "第 5 步：运行 FastTree 近似最大似然推断...")
            ft = FastTreeEngine(cancel_event=cancel_ev, on_log=log_fn)
            set_runner(ft)
            ft.build(
                msa_fasta=trimmed_msa_path,
                output_nwk=raw_nwk_path,
                mol_type="protein",
                model=cfg.model or "lg",
                threads=cfg.threads,
            )
            set_runner(None)
        else:
            ufboot = cfg.bootstrap if cfg.bootstrap >= 1000 or cfg.bootstrap == 0 else 1000
            iq_model = cfg.model if cfg.model and cfg.model.lower() not in ("jc69", "k2p", "p-distance") else "MFP"
            model_hint = "MFP 核心蛋白快速集" if iq_model.strip().lower() in ("auto", "mfp") else iq_model
            stage_fn(
                "tree",
                "running",
                86,
                f"第 5 步：运行 IQ-TREE 最大似然推断 (-m {model_hint} -B {ufboot} -alrt {cfg.iqtree_alrt})...",
            )
            iq = IQTreeEngine(cancel_event=cancel_ev, on_log=log_fn)
            set_runner(iq)
            iq.build(
                msa_fasta=trimmed_msa_path,
                output_nwk=raw_nwk_path,
                work_dir=job_dir,
                mol_type="protein",
                model=iq_model,
                bootstrap=ufboot,
                threads=cfg.threads,
                bnni=cfg.iqtree_bnni,
                alrt=cfg.iqtree_alrt,
                seed=cfg.iqtree_seed,
                outgroup=short_outgroup,
            )
            set_runner(None)
            best_model = iq.last_best_model
            best_model_bic = iq.last_best_model_bic
            iqtree_cmd = iq.last_command
            raw_tf = job_dir / "iqtree_run" / "phylo.treefile"
            if raw_tf.is_file():
                restored_tf = IdCodec.restore_newick(
                    raw_tf.read_text(encoding="utf-8", errors="replace"),
                    codec.short_to_orig,
                )
                treefile_path = job_dir / "final.treefile"
                treefile_path.write_text(restored_tf + "\n", encoding="utf-8")
                record.artifacts["treefile"] = str(treefile_path)

        raw_restored = IdCodec.restore_newick(
            raw_nwk_path.read_text(encoding="utf-8", errors="replace").strip(),
            codec.short_to_orig,
        )
        raw_nwk_path.write_text(raw_restored + "\n", encoding="utf-8")
        stage_fn("tree", "completed", 92, "最大似然系统发育树构建完成", elapsed=time.time() - t_tree, artifact=str(raw_nwk_path))
        return {
            "trim_stats": trim_stats,
            "best_model": best_model,
            "best_model_bic": best_model_bic,
            "iqtree_cmd": iqtree_cmd,
            "treefile_path": treefile_path,
            "trimmed_msa_path": trimmed_msa_path,
        }

    @staticmethod
    def _stage6_7_reroot_and_itol(
        record: PhyloJobRecord,
        candidates: List[ReferenceCandidate],
        primary_outgroup: Optional[str],
        raw_nwk_path: Path,
        job_dir: Path,
        best_model: Optional[str],
        best_model_bic: Optional[float],
        log_fn: Callable[[str], None],
        stage_fn: Callable[..., None],
    ) -> Tuple[str, Path, Any, Dict[str, Dict[str, Any]], List[str], Path, List[str]]:
        """Stage 6-7：外群/中点定根、节点元数据增强与 iTOL 模板生成。"""
        cfg = record.config
        t_post = time.time()
        stage_fn("postprocess", "running", 94, "第 7 步：执行外群定根并生成 iTOL 注释模板套件...")
        raw_text = raw_nwk_path.read_text(encoding="utf-8", errors="replace").strip()
        final_nwk = raw_text
        if primary_outgroup and primary_outgroup in raw_text:
            try:
                final_nwk = reroot_outgroup(raw_text, primary_outgroup)
            except Exception as exc:
                log_fn(f"[定根提示] 外群重定根回退中点定根: {exc}")
                final_nwk = reroot_midpoint(raw_text) if cfg.midpoint_root else raw_text
        elif cfg.midpoint_root:
            final_nwk = reroot_midpoint(raw_text)

        final_nwk_path = job_dir / "final_tree.nwk"
        final_nwk_path.write_text(final_nwk + "\n", encoding="utf-8")
        metrics = compute_tree_metrics(final_nwk, best_model=best_model, best_model_bic=best_model_bic)

        node_meta: Dict[str, Dict[str, Any]] = {
            c.accession: {
                "role": c.role,
                "description": clean_phage_description(c.description),
                "genus": c.genus,
                "family": c.family,
                "host": c.host,
                "genome_length": c.genome_length,
                "gc_content": c.gc_content,
                "wg_ani": c.wg_ani,
            }
            for c in candidates
            if c.selected
        }
        node_meta = enrich_node_metadata(node_meta)
        record.node_metadata = node_meta

        leaf_names = extract_leaf_names(final_nwk)
        itol_dir = job_dir / "itol"
        itol_files = ItolTemplateGenerator.generate(
            candidates=candidates,
            out_dir=itol_dir,
            leaf_names=leaf_names,
        )
        record.artifacts["itol_dir"] = str(itol_dir)
        record.artifacts["itol_files"] = itol_files
        stage_fn(
            "postprocess",
            "completed",
            97,
            "定根与 iTOL 注释模板生成完成",
            elapsed=time.time() - t_post,
            artifact=str(final_nwk_path),
        )
        return final_nwk, final_nwk_path, metrics, node_meta, leaf_names, itol_dir, itol_files

    @staticmethod
    def _build_named_delivery_msa(trimmed_msa_path: Optional[Path], job_dir: Path) -> Optional[Path]:
        if not (trimmed_msa_path and trimmed_msa_path.is_file()):
            return None
        id_map_file = job_dir / "id_map.json"
        if not id_map_file.is_file():
            return trimmed_msa_path
        s2o = json.loads(id_map_file.read_text(encoding="utf-8"))
        delivery_msa_path = job_dir / "trimmed_alignment_named.fasta"
        with open(delivery_msa_path, "w", encoding="utf-8", newline="\n") as dfh:
            for r in iter_fasta_records(trimmed_msa_path):
                rid = r.id or ""
                dfh.write(f">{s2o.get(rid, rid)}\n{str(r.seq)}\n")
        return delivery_msa_path

    @staticmethod
    def _render_offline_publication_figures(
        record: PhyloJobRecord,
        final_nwk: str,
        node_meta: Dict[str, Dict[str, Any]],
        leaf_names: List[str],
        figures_dir: Path,
        best_model: Optional[str],
        best_model_bic: Optional[float],
        trim_stats: Optional[Dict[str, Any]],
        log_fn: Callable[[str], None],
    ) -> List[Dict[str, Any]]:
        subtitle_parts: List[str] = []
        if best_model:
            subtitle_parts.append(
                f"Model: {best_model}" + (f" (BIC={best_model_bic})" if best_model_bic is not None else "")
            )
        if trim_stats and trim_stats.get("kept_cols"):
            subtitle_parts.append(
                f"ClipKIT sites: {trim_stats.get('kept_cols')} (PI={trim_stats.get('parsimony_informative_sites', 0)})"
            )
        fig_subtitle = " | ".join(subtitle_parts)

        pub_items: List[Dict[str, Any]] = []
        for layout_mode in _select_publication_layouts(len(leaf_names)):
            try:
                out_paths = PublicationTreeRenderer.render(
                    newick=final_nwk,
                    node_metadata=node_meta,
                    out_dir=figures_dir,
                    request=PublicationFigureRequest(
                        layout=layout_mode,  # type: ignore[arg-type]
                        formats=["pdf", "svg", "png"],
                        dpi=300,
                        support_style="dots",
                        title=record.title,
                    ),
                    file_prefix="publication",
                    subtitle=fig_subtitle,
                )
                pub_items.extend(
                    {
                        "filename": fp.name,
                        "format": fp.suffix.lstrip(".").lower(),
                        "layout": layout_mode,
                        "size_bytes": fp.stat().st_size,
                        "download_url": f"/api/phylo/jobs/{record.job_id}/export/figure/{fp.name}",
                    }
                    for fp in out_paths
                )
            except Exception as exc:
                log_fn(f"[PublicationFigure] {layout_mode} 离线出图跳过: {exc}")
        return pub_items

    @staticmethod
    def _stage8_qc_and_delivery(
        record: PhyloJobRecord,
        candidates: List[ReferenceCandidate],
        ani_result: AniScreenResult,
        final_nwk: str,
        final_nwk_path: Path,
        metrics: Any,
        node_meta: Dict[str, Dict[str, Any]],
        leaf_names: List[str],
        itol_dir: Path,
        itol_files: List[str],
        tree_ctx: Dict[str, Any],
        commands_used: List[str],
        job_dir: Path,
        ckp: CheckpointManager,
        log_fn: Callable[[str], None],
        stage_fn: Callable[..., None],
    ) -> None:
        """Stage 8：6 项质检审计、发表级离线出图与交付 ZIP 归档。"""
        t_qc = time.time()
        stage_fn("qc_delivery", "running", 98, "第 8 步：执行交付前 6 项质检审计并打包交付归档...")
        trim_stats = tree_ctx["trim_stats"]
        best_model = tree_ctx["best_model"]
        best_model_bic = tree_ctx["best_model_bic"]

        qc_report = PhageDeliveryQcAuditor.audit(
            newick=final_nwk,
            metrics=metrics,
            candidates=candidates,
            ani_result=ani_result,
            marker_report=record.marker_report,
            trim_stats=trim_stats,
            iqtree_cmd=tree_ctx["iqtree_cmd"],
            best_model=best_model,
            best_model_bic=best_model_bic,
            itol_files=itol_files,
        )
        record.qc_report = qc_report

        delivery_msa_path = PhageTaxonomyWorkflow._build_named_delivery_msa(
            tree_ctx["trimmed_msa_path"], job_dir
        )
        figures_dir = job_dir / "figures"
        pub_items = PhageTaxonomyWorkflow._render_offline_publication_figures(
            record=record,
            final_nwk=final_nwk,
            node_meta=node_meta,
            leaf_names=leaf_names,
            figures_dir=figures_dir,
            best_model=best_model,
            best_model_bic=best_model_bic,
            trim_stats=trim_stats,
            log_fn=log_fn,
        )
        if pub_items:
            record.artifacts["figures_dir"] = str(figures_dir)
            record.artifacts["publication_figures"] = pub_items

        zip_path = DeliveryBundleExporter.write_reports_and_pack(
            job_dir=job_dir,
            job_id=record.job_id,
            title=record.title,
            newick=final_nwk,
            qc_report=qc_report,
            ani_result=ani_result,
            marker_report=record.marker_report,
            trimmed_msa_path=delivery_msa_path,
            treefile_path=tree_ctx["treefile_path"],
            itol_dir=itol_dir,
            commands_used=commands_used,
            figures_dir=figures_dir if pub_items else None,
        )
        record.artifacts["delivery_zip"] = str(zip_path)
        record.artifacts["final_nwk"] = str(final_nwk_path)
        record.newick = final_nwk
        record.metrics = metrics
        if best_model:
            record.artifacts["best_model"] = best_model
        if best_model_bic is not None:
            record.artifacts["best_model_bic"] = best_model_bic

        for tmp_sub in (job_dir / "step2_references" / "drep_run" / "inputs",):
            if tmp_sub.is_dir():
                shutil.rmtree(tmp_sub, ignore_errors=True)

        ckp.set_artifact("delivery_zip", str(zip_path))
        stage_fn(
            "qc_delivery",
            "completed",
            100,
            f"质检 ({qc_report.overall_status.upper()}) 与交付包生成完成",
            elapsed=time.time() - t_qc,
            artifact=str(zip_path),
        )

    @staticmethod
    def execute(
        record: PhyloJobRecord,
        records: List[Tuple[str, str]],
        job_dir: Path,
        ckp: CheckpointManager,
        cache: StageCache,
        cancel_ev: threading.Event,
        log_fn: Callable[[str], None],
        stage_fn: Callable[..., None],
        set_runner: Callable[[Any], None],
    ) -> None:
        cfg: PhyloJobConfig = record.config
        scope = cfg.phage_scope or DeliveryScopeConfig()
        dedup_ids = IdCodec.deduplicate_ids([r[0] for r in records])
        norm_queries = [(qid, r[1]) for qid, r in zip(dedup_ids, records, strict=True)]
        commands_used: List[str] = []

        # Stage 1: ANI 预判
        ani_result = PhageTaxonomyWorkflow._stage1_ani_screening(
            record, norm_queries, dedup_ids, scope, job_dir, cancel_ev, log_fn, stage_fn, set_runner, commands_used
        )
        if cancel_ev.is_set():
            raise PhyloCancelledError("任务在 ANI 预判后已取消")

        # Stage 2: 参考集策展、去冗余与 Treemmer 降采样
        candidates, genome_paths, primary_outgroup = PhageTaxonomyWorkflow._stage2_curate_and_dereplicate(
            cfg, norm_queries, ani_result, scope, job_dir, cancel_ev, log_fn, stage_fn, set_runner
        )
        if cancel_ev.is_set():
            raise PhyloCancelledError("任务在参考集构建后已取消")

        # Stage 3-5: 蛋白质组树 vs TerL ML 建树分流
        raw_nwk_path = job_dir / "tree_raw.nwk"
        dataset_hash = PhageTaxonomyWorkflow._compute_dataset_hash(genome_paths)
        if cfg.marker_mode == "proteome":
            tree_ctx = PhageTaxonomyWorkflow._stage3_to_5_proteome_branch(
                record, scope, genome_paths, job_dir, raw_nwk_path, cancel_ev, log_fn, stage_fn, set_runner
            )
        else:
            tree_ctx = PhageTaxonomyWorkflow._stage3_to_5_terl_branch(
                record, genome_paths, dataset_hash, primary_outgroup, job_dir, raw_nwk_path, cache, cancel_ev, log_fn, stage_fn, set_runner
            )

        # Stage 6-7: 定根、节点元数据与 iTOL 模板
        final_nwk, final_nwk_path, metrics, node_meta, leaf_names, itol_dir, itol_files = (
            PhageTaxonomyWorkflow._stage6_7_reroot_and_itol(
                record,
                candidates,
                primary_outgroup,
                raw_nwk_path,
                job_dir,
                tree_ctx["best_model"],
                tree_ctx["best_model_bic"],
                log_fn,
                stage_fn,
            )
        )

        # Stage 8: 质检、离线发表级出图与交付打包
        PhageTaxonomyWorkflow._stage8_qc_and_delivery(
            record,
            candidates,
            ani_result,
            final_nwk,
            final_nwk_path,
            metrics,
            node_meta,
            leaf_names,
            itol_dir,
            itol_files,
            tree_ctx,
            commands_used,
            job_dir,
            ckp,
            log_fn,
            stage_fn,
        )
