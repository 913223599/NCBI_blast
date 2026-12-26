# -*- coding: utf-8 -*-
import gc
import gzip
import json
import os
import random
import sys
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Sequence, Tuple, cast

import numpy as np

from src.assembly.ngcs.consensus.hierarchical_polisher import HierarchicalPolisher
from src.assembly.ngcs.consensus.post_processor import AssemblyPostProcessor
from src.assembly.ngcs.graph.bidirected import BidirectedOverlapGraph, DirectedStringGraphAssembler
from src.assembly.ngcs.graph.filter import clean_read_sequence
from src.assembly.ngcs.qc.ont_adapter_qc import ONTAdapterTrimmer
from src.assembly.ngcs.spectral.backbone import build_manifold_backbones
from src.assembly.ngcs.spectral.circular_trimmer import trim_circular_wrap
from src.assembly.ngcs.spectral.deduplicator import HaplotypeDeduplicator
from src.assembly.ngcs.spectral.gauge import solve_spectral_harmonic_gauge
from src.assembly.ngcs.spectral.scaffolder import SpectralScaffolder
from src.assembly.ngcs.storage import ReadStore
from src.core.resource_guard import get_safe_cpu_budget


def _parse_fastq_chunk_worker(args):
    chunk_bytes, min_len = args
    lines = chunk_bytes.split(b"\n")
    recs = []
    lens = {}
    gcs = {}
    filt = 0
    for i in range(0, len(lines) - 3, 4):
        h = lines[i].strip()
        if not h or not h.startswith(b"@"):
            continue
        parts = h[1:].split()
        if not parts:
            continue
        r_id = parts[0].decode("ascii", errors="ignore")
        s = lines[i + 1].strip().decode("ascii", errors="ignore").upper()
        cleaned = clean_read_sequence(s, min_len=min_len)
        if cleaned:
            recs.append((r_id, cleaned))
            lens[r_id] = len(cleaned)
            gcs[r_id] = (cleaned.count("G") + cleaned.count("C")) / len(cleaned)
        else:
            filt += 1
    return recs, lens, gcs, filt


def _trim_and_clean_batch(args):
    """并行接头修剪与低质量/低熵清洗批次 worker（线程安全，释放 GIL）。"""
    batch, min_read_len, max_error_rate = args
    trimmer = ONTAdapterTrimmer(max_error_rate=max_error_rate)
    cleaned_recs: List[Tuple[str, str, str]] = []
    trimmed_cnt = 0
    filtered_cnt = 0
    for r_id, raw_seq, raw_qual in batch:
        trim_res = trimmer.trim_read(raw_seq, min_len=min_read_len)
        if not trim_res:
            filtered_cnt += 1
            continue
        trimmed_seq, was_trimmed = trim_res
        if was_trimmed:
            trimmed_cnt += 1
        cleaned = clean_read_sequence(trimmed_seq, min_len=min_read_len)
        if not cleaned:
            filtered_cnt += 1
            continue
        if len(raw_qual) == len(cleaned):
            qual = raw_qual
        elif was_trimmed and len(raw_qual) == len(raw_seq):
            # 若发生修剪且原质量串等长，按匹配偏移安全对齐（找不到时回退 Q30）
            pos = raw_seq.find(cleaned)
            if pos >= 0 and pos + len(cleaned) <= len(raw_qual):
                qual = raw_qual[pos:pos + len(cleaned)]
            else:
                qual = "?" * len(cleaned)
        else:
            qual = "?" * len(cleaned)
        cleaned_recs.append((r_id, cleaned, qual))
    return cleaned_recs, trimmed_cnt, filtered_cnt


class _DictReadStore:
    def __init__(self, data_dict: Dict[str, str]):
        self.d = data_dict

    def get(self, r: str) -> str:
        return self.d.get(r, "")

    def get_many(self, ids: List[str]) -> Dict[str, str]:
        return {r: self.d[r] for r in ids if r in self.d}

    def keys(self) -> List[str]:
        return sorted(self.d.keys())


def _worker_polish_chromosome_task(args):
    """
    Independent Polishing Worker executing hierarchical SIMD-POA polishing
    and circular seam normalization on a single chromosome using its own assigned reads.
    """
    (c_sub_idx, fused_scaffold, is_closed, node_reads_map, polish_fq, passes, enable_pileup, task_dir_str) = args
    mock_rs = _DictReadStore(node_reads_map)
    polisher = HierarchicalPolisher(
        passes=passes,
        enable_pore_inversion=False,
        enable_pileup_refinement=enable_pileup,
    )
    polished_seq = polisher.polish(
        draft_seq=fused_scaffold,
        read_ids=sorted(node_reads_map.keys()),
        read_store=cast(Any, mock_rs),
        fastq_path=polish_fq,
        is_circular=is_closed,
    )
    if is_closed and len(polished_seq) >= 3000:
        trimmed_seq, is_circular_resolved, _period = trim_circular_wrap(
            polished_seq, min_period=1000, min_overhang=50
        )
        if is_circular_resolved:
            polished_seq = trimmed_seq
    return c_sub_idx, polished_seq, is_closed


def _worker_solve_manifold_task(args):
    """独立分子流形求解器：使用稀疏特征分解 eigsh 与双向骨架提取。"""
    (m_idx, nodes, subG, mean_gc, node_seqs, min_contig_len, scaffold_min_probe, disjoint_phages_mode) = args
    mock_rs = _DictReadStore(node_seqs)

    t_bb = time.time()
    angles_dict, is_circ, spec_gap = solve_spectral_harmonic_gauge(subG, nodes)
    backbone_records = build_manifold_backbones(
        nodes, angles_dict, subG, mock_rs,
        is_circular_prior=is_circ, min_contig_len=min_contig_len,
    )
    deduplicator = HaplotypeDeduplicator(identical_identity_threshold=0.995, verbose=False)
    backbone_records = deduplicator.cluster_and_deduplicate(backbone_records)
    bb_dur = time.time() - t_bb

    raw_seqs = [
        rec["seq"]
        for rec in sorted(backbone_records, key=lambda x: (-len(x["seq"]), x["seq"][:64]))
        if len(rec["seq"]) >= min_contig_len
    ]
    if not raw_seqs:
        raw_seqs = [rec["seq"] for rec in backbone_records if rec["seq"]]

    t_sc = time.time()
    scaffolder = SpectralScaffolder(
        min_probe_sz=scaffold_min_probe,
        max_error_rate=0.25,
        verbose=False,
    )
    resolved_chromosomes = scaffolder.separate_and_scaffold_contigs(
        contig_seqs=raw_seqs,
        read_store=mock_rs,
        is_circular_prior=is_circ,
        disjoint_mode=disjoint_phages_mode,
        min_contig_len=min_contig_len,
    )
    sc_dur = time.time() - t_sc

    del mock_rs, node_seqs, subG
    gc.collect()
    return (m_idx, nodes, mean_gc, is_circ, spec_gap, bb_dur, sc_dur, backbone_records, resolved_chromosomes)


def _write_fastq_records(path: str, records: List[Tuple[str, str, str]]) -> None:
    with open(path, "w", encoding="utf-8") as f_out:
        for r_id, seq, qual in records:
            q_str = qual if len(qual) == len(seq) else ("?" * len(seq))
            f_out.write(f"@{r_id}\n{seq}\n+\n{q_str}\n")


def _stratified_length_sample(
    records: Sequence[Tuple[str, str, str]],
    limit: int,
) -> List[Tuple[str, str, str]]:
    """按 4 个长度桶确定性分层保底抽样，避免降序硬截断丢弃短质粒/噬菌体读段。"""
    if limit <= 0 or len(records) <= limit:
        return list(records)

    buckets: List[List[Tuple[str, str, str]]] = [[], [], [], []]
    for rec in records:
        rlen = len(rec[1])
        if rlen >= 15000:
            buckets[0].append(rec)
        elif rlen >= 5000:
            buckets[1].append(rec)
        elif rlen >= 2000:
            buckets[2].append(rec)
        else:
            buckets[3].append(rec)

    total = len(records)
    quotas = [0, 0, 0, 0]
    non_empty = [i for i, b in enumerate(buckets) if b]

    # 按桶比例分配基础配额，并对非空桶设定保底（最多不超过 limit 的 10% 均分保底）
    min_floor = max(1, min(limit // max(1, len(non_empty) * 4), 200))
    for i in non_empty:
        prop_q = round(len(buckets[i]) * limit / float(total))
        quotas[i] = min(len(buckets[i]), max(min_floor, prop_q))

    # 若配额总和超过 limit，优先从超出比例最多的大桶回收
    excess = sum(quotas) - limit
    while excess > 0:
        reducible = [i for i in non_empty if quotas[i] > 1]
        if not reducible:
            break
        # 每次从当前占比较大的桶削减
        donor = max(reducible, key=lambda i: (quotas[i] - len(buckets[i]) * limit / float(total), quotas[i]))
        quotas[donor] -= 1
        excess -= 1

    # 若配额总和不足 limit，按各桶剩余容量与比例缺口补齐
    deficit = limit - sum(quotas)
    while deficit > 0:
        expandable = [i for i in non_empty if quotas[i] < len(buckets[i])]
        if not expandable:
            break
        receiver = max(
            expandable,
            key=lambda i: (len(buckets[i]) * limit / float(total) - quotas[i], len(buckets[i]) - quotas[i]),
        )
        quotas[receiver] += 1
        deficit -= 1

    selected: List[Tuple[str, str, str]] = []
    for bucket, quota in zip(buckets, quotas):
        if quota <= 0:
            continue
        b_len = len(bucket)
        if quota >= b_len:
            selected.extend(bucket)
        else:
            # 确定性均匀步长抽样，覆盖桶内从长到短全区间
            for j in range(quota):
                idx = (j * b_len) // quota
                selected.append(bucket[idx])

    selected.sort(key=lambda x: (len(x[1]), x[0]), reverse=True)
    return selected


def _estimate_median_phred_q(fastq_path: str, max_reads: int = 200) -> Optional[float]:
    """从 FASTQ 前 max_reads 条真实非占位质量串抽样估算中位 Phred Q。"""
    if not fastq_path or not os.path.exists(fastq_path):
        return None
    read_medians: List[float] = []
    op_fn = gzip.open if fastq_path.endswith(".gz") else open
    try:
        with op_fn(fastq_path, "rt", encoding="utf-8", errors="ignore") as f_in:
            for idx, line in enumerate(f_in):
                if idx % 4 != 3:
                    continue
                q_str = line.strip()
                if not q_str:
                    continue
                # 忽略修剪回退时写入的全 '?' 占位质量串，避免误判为 Q30
                if q_str[0] == "?" and q_str.count("?") == len(q_str):
                    continue
                step = max(1, len(q_str) // 256)
                sampled_q = [max(0, min(60, ord(q_str[i]) - 33)) for i in range(0, len(q_str), step)]
                if sampled_q:
                    read_medians.append(float(np.median(sampled_q)))
                    if len(read_medians) >= max_reads:
                        break
    except OSError:
        return None
    if not read_medians:
        return None
    return float(np.median(read_medians))


def _adaptive_initial_max_dv(median_q: Optional[float], is_meta: bool) -> float:
    """统一返回宽松 Pass 1 采样窗口，由实测 Left-MAD 误差核在全测序化学上自主收敛。"""
    _ = (median_q, is_meta)
    return 0.22


def _can_safely_spawn_processes() -> bool:
    """Windows 下避免在无 __main__ 保护的动态脚本中触发递归 ProcessPoolExecutor spawn 崩溃。"""
    if not sys.platform.startswith("win"):
        return True
    main_mod = sys.modules.get("__main__")
    if main_mod is None:
        return False
    main_file = getattr(main_mod, "__file__", None)
    if not main_file:
        return False
    # 当通过 python -m ngcs.cli 或常规主模块运行时安全使用多进程；
    # 若作为顶层脚本无守卫运行（如外部子进程测试脚本），使用线程池保证安全
    return getattr(main_mod, "__spec__", None) is not None


class NGCSAssembler:
    """
    Unified end-to-end De Novo Genome & Metagenome Assembler.
    Uses PAF-geometry-driven Directed Bidirected String Graph (when minimap2 is available on
    real/long-read datasets) with clean spectral-manifold fallback, followed by targeted
    per-contig multi-pass racon polishing and strand-concordant Bayesian homopolymer calibration.
    """

    def __init__(
        self,
        min_read_len: int = 400,
        mode: str = "isolate",
        max_reads: Optional[int] = None,
        max_backbone_reads: Optional[int] = None,
        max_polish_reads: Optional[int] = None,
        min_contig_len: Optional[int] = None,
        max_polish_rounds: int = 3,
        min_gain_bp: int = 5,
        enable_scaffolding: bool = True,
        enable_rle_polish: bool = False,
        enable_hierarchical_polish: bool = True,
        enable_pileup_refinement: bool = True,
        polish_passes: int = 3,
        scaffold_min_probe: int = 100,
        scaffold_max_error: Optional[float] = None,
        disjoint_phages_mode: Optional[bool] = None,
        min_containment_identity: Optional[float] = None,
        threads: Optional[int] = None,
        verbose: bool = True,
    ):
        self.mode = mode if mode in ["isolate", "metagenome", "metagenome_deep", "unconstrained"] else "isolate"
        if threads is None:
            self.threads = get_safe_cpu_budget(reserve_cores=2, max_cap=16)
        else:
            self.threads = max(1, min(16, threads))
        self.min_read_len = min_read_len
        self.max_reads = max_reads
        self.max_backbone_reads = max_backbone_reads
        self.max_polish_reads = max_polish_reads

        if min_contig_len is not None:
            self.min_contig_len = min_contig_len
        elif self.mode in ["metagenome_deep", "unconstrained"]:
            self.min_contig_len = 100
        elif self.mode == "metagenome":
            self.min_contig_len = 300
        else:
            self.min_contig_len = 500

        self.max_polish_rounds = max(1, max_polish_rounds)
        self.min_gain_bp = max(0, min_gain_bp)
        self.enable_scaffolding = enable_scaffolding
        self.enable_rle_polish = enable_rle_polish
        self.enable_hierarchical_polish = enable_hierarchical_polish
        self.enable_pileup_refinement = enable_pileup_refinement
        self.polish_passes = max(1, polish_passes)
        self.scaffold_min_probe = scaffold_min_probe

        if scaffold_max_error is not None:
            self.scaffold_max_error = scaffold_max_error
        elif self.mode in ["metagenome_deep", "unconstrained"]:
            self.scaffold_max_error = 0.10
        elif self.mode == "metagenome":
            self.scaffold_max_error = 0.12
        else:
            self.scaffold_max_error = 0.18

        if disjoint_phages_mode is not None:
            self.disjoint_phages_mode = disjoint_phages_mode
        else:
            self.disjoint_phages_mode = (self.mode != "isolate")

        self.min_containment_identity: Optional[float] = min_containment_identity
        self._last_dv_kernel: Tuple[Optional[float], Optional[float]] = (None, None)
        self.verbose = verbose

    def _log(self, msg: str) -> None:
        if self.verbose:
            print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)

    def _ingest_and_trim_reads(self, fastq_path: str) -> Tuple[List[Tuple[str, str, str]], int, int]:
        """流式读取 FASTQ 并通过线程池并行完成接头检测与低熵过滤（完整保留碱基质量值）。"""
        raw_items: List[Tuple[str, str, str]] = []
        op_fn = gzip.open if fastq_path.endswith(".gz") else open
        with op_fn(fastq_path, "rt", encoding="utf-8", errors="ignore") as f_in:
            cur_id = ""
            cur_seq = ""
            for idx, line in enumerate(f_in):
                mod = idx % 4
                if mod == 0:
                    parts = line.strip().split()
                    cur_id = parts[0][1:] if parts and parts[0].startswith("@") else (parts[0] if parts else f"read_{idx // 4}")
                    cur_seq = ""
                elif mod == 1:
                    cur_seq = line.strip().upper()
                elif mod == 3 and cur_id:
                    raw_qual = line.strip()
                    if len(cur_seq) >= self.min_read_len:
                        raw_items.append((cur_id, cur_seq, raw_qual))

        batch_size = 500
        batches = [
            (raw_items[i:i + batch_size], self.min_read_len, 0.20)
            for i in range(0, len(raw_items), batch_size)
        ]
        all_records: List[Tuple[str, str, str]] = []
        trimmed_count = 0
        filtered_count = 0

        if len(batches) > 1 and self.threads > 1:
            with ThreadPoolExecutor(max_workers=min(self.threads, len(batches))) as pool:
                for recs, t_cnt, f_cnt in pool.map(_trim_and_clean_batch, batches):
                    all_records.extend(recs)
                    trimmed_count += t_cnt
                    filtered_count += f_cnt
        else:
            for b in batches:
                recs, t_cnt, f_cnt = _trim_and_clean_batch(b)
                all_records.extend(recs)
                trimmed_count += t_cnt
                filtered_count += f_cnt

        all_records.sort(key=lambda x: (len(x[1]), x[0]), reverse=True)
        return all_records, trimmed_count, filtered_count

    def _run_spectral_fallback(
        self,
        rs: ReadStore,
        subset_fq: str,
        paf_path: str,
        read_ids: List[str],
        read_gcs: Dict[str, float],
    ) -> Tuple[List[Dict[str, Any]], float, float, float, float]:
        """原有谱流形组装兜底路径（兼容无 minimap2 环境及小型合成单测）。"""
        t1 = time.time()
        bog = BidirectedOverlapGraph(window_size=10, kmer_size=13, min_shared=2)
        try:
            G = bog.build_from_fastq_paf(
                subset_fq, paf_path, read_ids, rs, threads=self.threads, min_matches=80, min_aln_len=150
            )
        except Exception as exc:
            self._log(f"           [WARN] PAF construction fallback to in-memory graph: {exc}")
            G = bog.build_from_read_store(read_ids, rs, min_shared=2)
        dur_phase2 = round(time.time() - t1, 2)
        self._log(f"           Graph Built: {G.number_of_nodes():,} nodes, {G.number_of_edges():,} overlap edges ({dur_phase2:.2f} s).")

        t2 = time.time()
        manifolds = bog.extract_connected_components(rs, min_size=2, target_k=64)
        dur_phase3 = round(time.time() - t2, 2)
        self._log(f"           Extracted {len(manifolds)} distinct physical manifolds ({dur_phase3:.2f} s).")

        manifold_tasks = []
        for m_idx, node_set in enumerate(manifolds):
            nodes = sorted(node_set)
            subG = G.subgraph(nodes).copy()
            mean_gc = float(np.mean([read_gcs[r] for r in nodes if r in read_gcs]) * 100.0) if nodes else 50.0
            node_seqs = rs.get_many(nodes)
            manifold_tasks.append((
                m_idx, nodes, subG, mean_gc, node_seqs,
                self.min_contig_len, self.scaffold_min_probe, self.disjoint_phages_mode,
            ))

        num_workers = max(1, min(len(manifold_tasks), self.threads))
        if num_workers > 1 and _can_safely_spawn_processes():
            with ProcessPoolExecutor(max_workers=num_workers) as executor:
                manifold_results = list(executor.map(_worker_solve_manifold_task, manifold_tasks))
        elif num_workers > 1:
            with ThreadPoolExecutor(max_workers=num_workers) as executor:
                manifold_results = list(executor.map(_worker_solve_manifold_task, manifold_tasks))
        else:
            manifold_results = [_worker_solve_manifold_task(t) for t in manifold_tasks]

        manifold_results.sort(key=lambda x: x[0])
        raw_scaffolds: List[Dict[str, Any]] = []
        last_backbone_records: List[Dict[str, Any]] = []
        t_bb_total = 0.0
        t_sc_total = 0.0
        contig_idx = 1

        for (_m_idx, nodes, _mean_gc, _is_circ, _gap, bb_dur, sc_dur, backbone_records, resolved_chromosomes) in manifold_results:
            t_bb_total += bb_dur
            t_sc_total += sc_dur
            last_backbone_records = backbone_records
            for (scaffold, closed) in resolved_chromosomes:
                if len(scaffold) >= self.min_contig_len:
                    raw_scaffolds.append({
                        "id": contig_idx,
                        "name": f"scaffold_{contig_idx}",
                        "sequence": scaffold,
                        "circular": closed,
                        "reads": list(nodes),
                    })
                    contig_idx += 1

        if not raw_scaffolds and last_backbone_records:
            for b_idx, rec in enumerate(last_backbone_records, start=1):
                if len(rec["seq"]) >= self.min_contig_len:
                    raw_scaffolds.append({
                        "id": b_idx,
                        "name": f"backbone_{b_idx}",
                        "sequence": rec["seq"],
                        "circular": rec.get("is_closed", False),
                        "reads": rec.get("all_reads", []),
                    })
        return raw_scaffolds, dur_phase2, dur_phase3, t_bb_total, t_sc_total

    @staticmethod
    def _digital_normalize_reads(
        records: List[Tuple[str, str, str]],
        target_cov: float = 60.0,
        k: int = 15,
        stride: int = 200,
    ) -> List[Tuple[str, str, str]]:
        """轻量确定性 canonical 15-mer 数字归一化：对估算局部覆盖 > target_cov 的读段衰减保留，<= target_cov 100% 保留。"""
        if len(records) <= 2000 or target_cov <= 0.0:
            return records
        import hashlib
        from collections import Counter

        comp_map = str.maketrans("ACGTacgt", "TGCAtgca")
        counts: Counter[str] = Counter()
        sampled_per_read: List[List[str]] = []
        for _rid, seq, _qual in records:
            kms: List[str] = []
            n = len(seq)
            if n >= k:
                for pos in range(0, n - k + 1, stride):
                    km = seq[pos : pos + k]
                    if "N" in km:
                        continue
                    rc = km.translate(comp_map)[::-1]
                    ck = km if km < rc else rc
                    kms.append(ck)
                    counts[ck] += 1
            sampled_per_read.append(kms)

        kept: List[Tuple[str, str, str]] = []
        for rec, kms in zip(records, sampled_per_read):
            if not kms:
                kept.append(rec)
                continue
            vals = sorted(counts[ck] for ck in kms)
            med_cnt = float(vals[len(vals) // 2])
            est_cov = med_cnt * float(stride) / float(max(1, len(rec[1])))
            if est_cov <= target_cov:
                kept.append(rec)
                continue
            keep_prob = target_cov / est_cov
            h_val = int.from_bytes(hashlib.blake2b(rec[0].encode("utf-8"), digest_size=4).digest(), "little") / 4294967296.0
            if h_val < keep_prob:
                kept.append(rec)
        return kept or records

    def _select_read_subsets(
        self, all_records: List[Tuple[str, str, str]], is_meta: bool
    ) -> Tuple[List[Tuple[str, str, str]], List[Tuple[str, str, str]]]:
        eff_bb_reads = self.max_backbone_reads
        if eff_bb_reads is None and all_records:
            if is_meta:
                norm_records = self._digital_normalize_reads(all_records, target_cov=60.0) if len(all_records) > 2000 else all_records
                accum_bp = 0
                sel_count = 0
                for _, s, _q in norm_records:
                    accum_bp += len(s)
                    sel_count += 1
                    if accum_bp >= 350_000_000 or sel_count >= 50000:
                        break
                eff_bb_reads = max(sel_count, min(len(norm_records), 30000))
                if self.max_reads and eff_bb_reads > self.max_reads:
                    eff_bb_reads = self.max_reads
                backbone_records = (
                    _stratified_length_sample(norm_records, eff_bb_reads)
                    if (eff_bb_reads and len(norm_records) > eff_bb_reads)
                    else norm_records
                )
            else:
                sample_100 = all_records[:min(100, len(all_records))]
                avg_l = sum(len(x[1]) for x in sample_100) / max(1, len(sample_100))
                if avg_l >= 5000 and len(all_records) > 2500:
                    eff_bb_reads = min(len(all_records), 30000)
                elif self.max_reads and len(all_records) > self.max_reads:
                    eff_bb_reads = self.max_reads
                backbone_records = (
                    _stratified_length_sample(all_records, eff_bb_reads)
                    if (eff_bb_reads and len(all_records) > eff_bb_reads)
                    else all_records
                )
        else:
            backbone_records = (
                _stratified_length_sample(all_records, eff_bb_reads)
                if (eff_bb_reads and len(all_records) > eff_bb_reads)
                else all_records
            )
        eff_pol_reads = self.max_polish_reads or self.max_reads
        if eff_pol_reads and len(all_records) > eff_pol_reads:
            polish_records = _stratified_length_sample(all_records, eff_pol_reads)
        elif len(all_records) > 50000:
            polish_records = _stratified_length_sample(all_records, 50000)
        else:
            polish_records = all_records
        return backbone_records, polish_records

    def _run_primary_assembly(
        self, rs: ReadStore, backbone_fq: str, output_dir: str,
        read_ids: List[str], read_gcs: Dict[str, float],
        avg_read_len: float, is_meta: bool,
    ) -> Tuple[List[Dict[str, Any]], bool, float, float, float, float]:
        raw_scaffolds: List[Dict[str, Any]] = []
        used_string_graph = False
        self._last_dv_kernel = (None, None)
        dur_phase2 = dur_phase3 = t_backbone_total = t_scaff_total = 0.0

        if len(read_ids) >= 100 and avg_read_len >= 1500.0:
            t_sg = time.time()
            median_q = _estimate_median_phred_q(backbone_fq, max_reads=200)
            init_max_dv = _adaptive_initial_max_dv(median_q, is_meta=is_meta)
            q_desc = f"Q{median_q:.1f}" if median_q is not None else "unknown"
            self._log(
                f"[Phase 02-04] Running PAF-Geometry Directed Bidirected String Graph Assembler "
                f"(median_qual={q_desc}, init_max_dv={init_max_dv:.3f})..."
            )
            sg_assembler = DirectedStringGraphAssembler(
                min_ovlp=500 if is_meta else 1000,
                min_matches=80 if is_meta else 120,
                max_dv=init_max_dv,
                max_overhang_abs=250,
                max_overhang_ratio=0.08,
                max_overhang_cap=800,
                transitive_fuzz=500,
                min_ext_len=100,
                min_contig_len=self.min_contig_len,
                threads=self.threads,
                is_metagenome=is_meta,
                verbose=self.verbose,
            )
            try:
                sg_unitigs, sg_report = sg_assembler.assemble_from_fastq(backbone_fq, output_dir, read_store=rs)
                if sg_unitigs:
                    used_string_graph = True
                    dur_phase2 = round(time.time() - t_sg, 2)
                    raw_mode = sg_report.get("dv_mode") if isinstance(sg_report, dict) else None
                    raw_sigma = sg_report.get("dv_sigma_l") if isinstance(sg_report, dict) else None
                    k_mode: Optional[float] = (
                        float(raw_mode)
                        if isinstance(raw_mode, (int, float)) and not isinstance(raw_mode, bool)
                        else None
                    )
                    k_sigma: Optional[float] = (
                        float(raw_sigma)
                        if isinstance(raw_sigma, (int, float)) and not isinstance(raw_sigma, bool)
                        else None
                    )
                    self._last_dv_kernel = (k_mode, k_sigma)
                    raw_scaffolds = [
                        {
                            "id": idx,
                            "name": u["name"],
                            "sequence": u["sequence"],
                            "circular": bool(u["circular"]),
                            "reads": u["reads"],
                        }
                        for idx, u in enumerate(sg_unitigs, start=1)
                    ]
                    self._log(
                        f"           String Graph Built: {sg_report['active_backbone_reads']:,} active reads "
                        f"(contained={sg_report['contained_reads_pass1']:,}, chimeras={sg_report['chimera_reads_filtered']:,}, "
                        f"TR_removed={sg_report['transitive_edges_removed']:,}, bubbles={sg_report['bubbles_popped']:,}) "
                        f"-> {len(raw_scaffolds)} unitig(s), {sg_report['circular_unitig_count']} circular ({dur_phase2:.2f} s)."
                    )
                    for sc in raw_scaffolds[:12]:
                        self._log(f"           * {sc['name']}: {len(sc['sequence']):,} bp | Circular={sc['circular']}")
            except Exception as exc:
                self._log(f"           [WARN] Directed String Graph fallback to spectral manifold: {exc}")

        if not used_string_graph:
            self._log("[Phase 02] Constructing Overlap Graph (Spectral Manifold Fallback)...")
            paf_path = os.path.join(output_dir, "overlaps.paf")
            raw_scaffolds, dur_phase2, dur_phase3, t_backbone_total, t_scaff_total = self._run_spectral_fallback(
                rs, backbone_fq, paf_path, read_ids, read_gcs
            )
        return raw_scaffolds, used_string_graph, dur_phase2, dur_phase3, t_backbone_total, t_scaff_total

    def _curate_and_polish(
        self, raw_scaffolds: List[Dict[str, Any]], used_string_graph: bool,
        is_meta: bool, total_clean_bases: int, polish_fq: str, output_dir: str,
        dv_mode: Optional[float] = None,
        dv_sigma_l: Optional[float] = None,
    ) -> Tuple[List[Tuple[int, str, str, bool]], Dict[str, float], AssemblyPostProcessor, float, float]:
        t_post_start = time.time()
        self._log("\n[Phase 05] Executing Post-Processing & Topological Curation...")
        # 区分抛光前（实测误差核自适应）与抛光后（种内亚株生物学边界）去冗余阈值。
        eff_dv_mode = self._last_dv_kernel[0] if dv_mode is None else dv_mode
        eff_dv_sigma_l = self._last_dv_kernel[1] if dv_sigma_l is None else dv_sigma_l
        is_meta_mode = self.mode in ("metagenome", "meta", "metagenome_deep", "unconstrained")
        if self.min_containment_identity is not None:
            user_id = self.min_containment_identity
            pre_polish_id = max(0.85, min(user_id, user_id - (eff_dv_mode if eff_dv_mode is not None else 0.015)))
            post_polish_id = user_id
        elif eff_dv_mode is not None and eff_dv_sigma_l is not None:
            if is_meta_mode:
                pre_polish_id = max(0.88, min(0.995, 1.0 - eff_dv_mode))
            else:
                pre_polish_id = max(0.85, min(0.992, 1.0 - (eff_dv_mode + 2.0 * eff_dv_sigma_l)))
            post_polish_id = 0.995 if is_meta_mode else 0.992
        else:
            pre_polish_id = 0.95 if is_meta_mode else 0.90
            post_polish_id = 0.995 if is_meta_mode else 0.992
        post_processor = AssemblyPostProcessor(
            platform="ont",
            min_containment_identity=post_polish_id,
            min_length=self.min_contig_len,
            min_coverage_ratio=0.0001 if is_meta else 0.08,
            min_absolute_coverage=1.0 if is_meta else 15.0,
            verbose=self.verbose,
        )
        raw_contig_tuples: List[Tuple[str, str, bool]] = [
            (str(c["name"]), str(c["sequence"]), bool(c.get("circular", False)))
            for c in raw_scaffolds
            if c.get("sequence")
        ]
        if used_string_graph:
            curated_tuples: List[Tuple[str, str, bool]] = []
            for name, seq, is_c in raw_contig_tuples:
                if is_c:
                    curated_tuples.append((name, seq, True))
                else:
                    t_seq, t_c, _ = post_processor.trim_circular_dtr_adaptive(seq, min_ovlp=1000, max_error_rate=0.08)
                    curated_tuples.append((name, t_seq if t_c else seq, t_c))
            curated_tuples = [
                (str(r[0]), str(r[1]), bool(r[2]))
                for r in post_processor.purge_contained_subsets(curated_tuples, min_identity=pre_polish_id)
            ]
        else:
            tot_raw_len = sum(len(s) for _, s, _ in raw_contig_tuples)
            global_depth = round(total_clean_bases / tot_raw_len, 1) if tot_raw_len > 0 and total_clean_bases > 0 else 0.0
            curated_tuples = post_processor.stitch_chromosomes(
                raw_contig_tuples, coverage_map=None, global_depth=global_depth, reads=polish_fq,
            )
        dur_post = round(time.time() - t_post_start, 2)
        self._log(f"           Post-Processing Complete: {len(raw_scaffolds)} -> {len(curated_tuples)} contig(s) ({dur_post:.2f} s).")

        t_pol_start = time.time()
        self._log(f"\n[Phase 06] Launching Targeted Per-Contig Polishing across {len(curated_tuples)} contig(s)...")
        os.makedirs(os.path.join(output_dir, "racon_workspace"), exist_ok=True)
        exact_depth_map: Dict[str, float] = {}
        polished_results: List[Tuple[int, str, str, bool]] = []
        if self.enable_hierarchical_polish and curated_tuples:
            polisher = HierarchicalPolisher(
                passes=self.polish_passes,
                enable_pore_inversion=False,
                enable_pileup_refinement=self.enable_pileup_refinement,
                max_workers=self.threads,
                target_coverage=80.0,
            )
            polished_tuples, exact_depth_map = polisher.polish_contigs_targeted(
                curated_tuples, fastq_path=polish_fq, logger_fn=self._log,
            )
            for idx, (c_name, p_seq, is_c) in enumerate(polished_tuples, start=1):
                if is_c and len(p_seq) >= 3000:
                    t_seq, t_circ, _ = trim_circular_wrap(p_seq, min_period=1000, min_overhang=50)
                    if t_circ and len(t_seq) >= int(len(p_seq) * 0.85):
                        p_seq = t_seq
                polished_results.append((idx, c_name, p_seq, is_c))
        else:
            polished_results = [
                (idx, c_name, c_seq, is_c) for idx, (c_name, c_seq, is_c) in enumerate(curated_tuples, start=1)
            ]
        dur_polish = round(time.time() - t_pol_start, 2)

        if len(polished_results) > 1:
            purged_pol = post_processor.purge_contained_subsets(
                [(orig_name, seq, is_c) for (_idx, orig_name, seq, is_c) in polished_results],
                min_identity=post_polish_id,
            )
            if len(purged_pol) < len(polished_results):
                self._log(f"           [Post-Polish Dedup] Retained {len(purged_pol)} / {len(polished_results)} contig(s).")
                polished_results = [(idx, rec[0], rec[1], bool(rec[2])) for idx, rec in enumerate(purged_pol, start=1)]
        return polished_results, exact_depth_map, post_processor, dur_post, dur_polish

    def _emit_assembly_outputs(
        self, polished_results: List[Tuple[int, str, str, bool]], exact_depth_map: Dict[str, float],
        post_processor: AssemblyPostProcessor, total_clean_bases: int, num_reads: int,
        fastq_path: str, fasta_path: str, output_dir: str, used_string_graph: bool,
        stage_timings: Dict[str, float], t_start: float,
    ) -> dict:
        tot_final_len = sum(len(p_seq) for _, _, p_seq, _ in polished_results)
        fallback_depth = round(total_clean_bases / tot_final_len, 1) if tot_final_len > 0 and total_clean_bases > 0 else 0.0
        contigs = []
        for (c_sub_idx, orig_name, raw_p_seq, is_closed) in polished_results:
            # 仅对低复杂度极端人工伪影触发内部重复清洗，避免误截断合法基因组的真实短串联重复
            polished_seq = (
                post_processor.scrub_internal_repeat_artifacts(raw_p_seq)
                if post_processor.is_low_complexity(raw_p_seq)
                else raw_p_seq
            )
            actual_gc = (
                polished_seq.count("G") + polished_seq.count("C") + polished_seq.count("g") + polished_seq.count("c")
            ) / max(1, len(polished_seq)) * 100.0
            c_depth = exact_depth_map.get(orig_name, fallback_depth)
            real_closed = is_closed and (c_depth >= 5.0 or (c_depth == 0.0 and fallback_depth == 0.0))
            contig_name = f"ngcs_chromosome_{c_sub_idx}" if real_closed else f"ngcs_contig_{c_sub_idx}"
            contigs.append({
                "id": c_sub_idx,
                "name": contig_name,
                "length": len(polished_seq),
                "gc": round(actual_gc, 2),
                "circular": real_closed,
                "depth": round(float(c_depth), 1),
                "reads": num_reads,
                "sequence": polished_seq,
            })
            self._log(
                f"      [EMITTED] {contig_name}: len={len(polished_seq):,} bp | GC={actual_gc:.2f}% "
                f"| circular={real_closed} | depth={c_depth:.1f}x"
            )

        with open(fasta_path, "w", encoding="utf-8") as f_out:
            for c in contigs:
                d_val = float(c.get("depth", 0.0))
                d_str = f" depth={d_val:.1f}x" if d_val > 0 else ""
                f_out.write(f">{c['name']} length={c['length']} gc={c['gc']:.2f}% circular={c['circular']}{d_str}\n")
                seq = c["sequence"]
                for i in range(0, len(seq), 80):
                    f_out.write(seq[i:i + 80] + "\n")
            f_out.flush()

        dur_total = round(time.time() - t_start, 2)
        tot_bp = sum(c["length"] for c in contigs)
        contig_lens = sorted([c["length"] for c in contigs], reverse=True)
        n50_cal = 0
        cum_b = 0
        for clen in contig_lens:
            cum_b += clen
            if cum_b >= tot_bp / 2.0:
                n50_cal = clen
                break
        overall_gc_pct = round(sum(c.get("gc", 0.0) * c["length"] for c in contigs) / tot_bp, 2) if tot_bp > 0 else 0.0
        global_avg_d = round(sum(c.get("depth", 0.0) * c["length"] for c in contigs) / tot_bp, 1) if tot_bp > 0 else 0.0

        manifest = {
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "assembly_mode": self.mode,
            "assembler_engine": "directed_string_graph" if used_string_graph else "spectral_manifold_fallback",
            "input_fastq": fastq_path,
            "output_fasta": fasta_path,
            "scaffolded_fasta": fasta_path,
            "total_contigs": len(contigs),
            "total_length_bp": tot_bp,
            "avg_depth": global_avg_d,
            "n50": n50_cal,
            "max_contig_length": contig_lens[0] if contig_lens else 0,
            "gc_percent": overall_gc_pct,
            "is_circular": any(c["circular"] for c in contigs),
            "duration_seconds": dur_total,
            "stage_timings": stage_timings,
            "contigs": [
                {
                    "id": c["id"], "name": c["name"], "length": c["length"],
                    "gc": c["gc"], "circular": c["circular"], "depth": c.get("depth", global_avg_d),
                }
                for c in contigs
            ],
        }
        manifest_path = os.path.join(output_dir, "assembly_manifest.json")
        with open(manifest_path, "w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2, ensure_ascii=False)

        self._log("\n" + "=" * 80)
        self._log(
            f"  [NGCS SUCCESS] Time={dur_total}s | Contigs={len(contigs)} "
            f"| Total={tot_bp:,} bp | N50={n50_cal:,} bp | Circular={sum(1 for c in contigs if c['circular'])}"
        )
        self._log(f"  FASTA Output: {fasta_path}")
        self._log("=" * 80 + "\n")
        return {
            "assembly_fasta": fasta_path,
            "scaffolded_fasta": fasta_path,
            "manifest_json": manifest_path,
            "assembly_mode": self.mode,
            "total_contigs": len(contigs),
            "total_length_bp": tot_bp,
            "duration_seconds": dur_total,
            "stage_timings": stage_timings,
            "contigs": contigs,
        }

    def assemble(self, fastq_path: str, output_dir: str) -> dict:
        """Executes end-to-end genome/metagenome assembly from raw FASTQ to polished FASTA."""
        t_start = time.time()
        output_dir = os.path.abspath(output_dir)
        os.makedirs(output_dir, exist_ok=True)
        fasta_path = os.path.join(output_dir, "assembly.fasta")
        db_path = os.path.join(output_dir, "reads.db")

        self._log("\n" + "=" * 80)
        self._log("   NEURAL GENOME COORDINATE SYSTEM (NGCS) -- LONG-READ OLC STRING GRAPH ENGINE")
        self._log("=" * 80)
        self._log(f"  Input FASTQ   : {fastq_path}")
        self._log(f"  Output Dir    : {output_dir}")
        self._log(f"  Assembly Mode : {self.mode.upper()}")
        self._log(f"  Threads       : {self.threads}")
        self._log(f"  Polish Passes : {self.polish_passes} (Targeted Per-Contig Racon + Strand HP-Bayes)")
        self._log(f"  Min Contig    : {self.min_contig_len} bp")
        self._log("=" * 80 + "\n")

        if os.path.exists(db_path):
            try:
                os.remove(db_path)
            except OSError as exc:
                self._log(f"  [WARN] Could not remove old db: {exc}")

        random.seed(42)
        np.random.seed(42)
        rs = ReadStore(db_path)
        try:
            t0 = time.time()
            all_records, trimmed_adapter_count, filtered_noise = self._ingest_and_trim_reads(fastq_path)
            if all_records:
                rs.put_many([(r_id, seq) for r_id, seq, _q in all_records])

            is_meta = self.mode in ["metagenome", "metagenome_deep", "unconstrained"]
            backbone_records, polish_records = self._select_read_subsets(all_records, is_meta)
            read_ids = [r_id for r_id, _, _ in backbone_records]
            read_gcs = {r_id: (seq.count("G") + seq.count("C")) / len(seq) for r_id, seq, _ in all_records}
            total_clean_bases = sum(len(seq) for _, seq, _ in all_records)
            avg_read_len = (total_clean_bases / max(1, len(all_records))) if all_records else 0.0

            backbone_fq = os.path.join(output_dir, "backbone_reads.fastq")
            _write_fastq_records(backbone_fq, backbone_records)
            polish_fq = backbone_fq if len(polish_records) == len(backbone_records) else os.path.join(output_dir, "polish_reads.fastq")
            if polish_fq != backbone_fq:
                _write_fastq_records(polish_fq, polish_records)

            self._log(
                f"  [Adapter Trimming] Trimmed {trimmed_adapter_count:,} reads "
                f"({trimmed_adapter_count / max(1, len(all_records) + filtered_noise) * 100:.1f}%)"
            )
            self._log(
                f"  [Read Pool] Clean={len(all_records):,} ({total_clean_bases:,} bp, avg={avg_read_len:.0f} bp) "
                f"| Backbone={len(backbone_records):,} | Polish={len(polish_records):,}"
            )
            del all_records, polish_records, backbone_records
            dur_phase1 = round(time.time() - t0, 2)
            self._log(f"[Phase 01] Ingested {len(read_ids):,} backbone reads into ReadStore (filtered {filtered_noise:,}, {dur_phase1:.2f} s).")

            if not read_ids:
                return {
                    "assembly_fasta": "",
                    "manifest_json": "",
                    "total_contigs": 0,
                    "total_length_bp": 0,
                    "contigs": [],
                    "duration_seconds": round(time.time() - t_start, 2),
                    "stage_timings": {"Phase01_Ingestion": dur_phase1},
                }

            raw_scaffolds, used_string_graph, dur_phase2, dur_phase3, t_bb, t_sc = self._run_primary_assembly(
                rs, backbone_fq, output_dir, read_ids, read_gcs, avg_read_len, is_meta
            )
            polished_results, exact_depth_map, post_processor, dur_post, dur_polish = self._curate_and_polish(
                raw_scaffolds, used_string_graph, is_meta, total_clean_bases, polish_fq, output_dir,
                dv_mode=self._last_dv_kernel[0],
                dv_sigma_l=self._last_dv_kernel[1],
            )
            stage_timings = {
                "Phase01_DataIngestion_s": dur_phase1,
                "Phase02_GraphConstruction_s": dur_phase2,
                "Phase03_ManifoldDisentanglement_s": dur_phase3,
                "Phase04_BackboneExtraction_s": round(t_bb + t_sc, 2),
                "Phase05_UnifiedPostProcessing_s": dur_post,
                "Phase06_ConsensusPolishing_s": round(dur_polish, 2),
            }
            return self._emit_assembly_outputs(
                polished_results, exact_depth_map, post_processor, total_clean_bases,
                len(read_ids), fastq_path, fasta_path, output_dir, used_string_graph,
                stage_timings, t_start,
            )
        finally:
            rs.close()
            gc.collect()


def assemble_fastq(
    fastq_path: str,
    output_dir: str,
    min_read_len: int = 400,
    mode: str = "isolate",
    max_reads: Optional[int] = None,
    min_contig_len: Optional[int] = None,
    max_polish_rounds: int = 3,
    min_gain_bp: int = 5,
    enable_scaffolding: bool = True,
    enable_pileup_refinement: bool = True,
    verbose: bool = True,
) -> dict:
    assembler = NGCSAssembler(
        min_read_len=min_read_len,
        mode=mode,
        max_reads=max_reads,
        min_contig_len=min_contig_len,
        max_polish_rounds=max_polish_rounds,
        min_gain_bp=min_gain_bp,
        enable_scaffolding=enable_scaffolding,
        enable_pileup_refinement=enable_pileup_refinement,
        verbose=verbose,
    )
    return assembler.assemble(fastq_path, output_dir)
