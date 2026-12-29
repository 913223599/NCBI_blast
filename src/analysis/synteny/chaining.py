# -*- coding: utf-8 -*-
"""
共线性区块链化、多 Contig 参考引导重排定向、环状起点旋转与结构变异/特异岛检测。
算法原则：完全基于坐标单调性、加权中位数与加权最长递增子序列（LIS）推导，无硬编码样本特例。
"""
from __future__ import annotations

from collections import defaultdict
from typing import Dict, List, Optional, Sequence, Tuple

from .aligner import RawContigHit
from .loader import LoadedGenome, compute_gc_percent
from .types import (
    SyntenyAlignmentHit,
    SyntenyBlock,
    SyntenyGenomeTrack,
    SyntenyPairMetrics,
    SyntenyStrand,
    SyntenyUnalignedIsland,
)


def _weighted_median(weighted_vals: Sequence[Tuple[float, float]]) -> float:
    """计算带权重序列的中位数，对局部噪声或少量重复比对天然鲁棒。"""
    if not weighted_vals:
        return 0.0
    ordered = sorted(weighted_vals, key=lambda pair: pair[0])
    total_w = sum(max(0.0, w) for _, w in ordered)
    if total_w <= 0:
        return ordered[len(ordered) // 2][0]
    half = total_w * 0.5
    acc = 0.0
    for val, w in ordered:
        acc += max(0.0, w)
        if acc >= half:
            return val
    return ordered[-1][0]


def _merge_intervals(intervals: Sequence[Tuple[int, int]]) -> List[Tuple[int, int]]:
    if not intervals:
        return []
    ordered = sorted((min(a, b), max(a, b)) for a, b in intervals)
    merged: List[Tuple[int, int]] = [ordered[0]]
    for s, e in ordered[1:]:
        prev_s, prev_e = merged[-1]
        if s <= prev_e + 1:
            merged[-1] = (prev_s, max(prev_e, e))
        else:
            merged.append((s, e))
    return merged


def _covered_bp(intervals: Sequence[Tuple[int, int]]) -> int:
    return sum(max(0, e - s + 1) for s, e in _merge_intervals(intervals))


def reorder_and_orient_genome(
    query: LoadedGenome,
    ref: LoadedGenome,
    raw_hits: Sequence[RawContigHit],
    *,
    auto_orient_and_order: bool = True,
    auto_circular_shift: bool = True,
) -> Tuple[int, int]:
    """
    基于与参考基因组的初筛比对，对 Query 的多 Contig 做参考引导定向与排序；
    对单条环状基因组检测跨末端回绕并求解最优起点旋转偏移。
    返回 (重排发生位移的 Contig 数, 被翻转方向的 Contig 数)。
    """
    if not query.contigs or not raw_hits:
        query.refresh_offsets()
        return 0, 0

    ref.refresh_offsets()
    ref_offset_map = {c.contig_id: c.offset_start for c in ref.contigs}

    hits_by_qctg: Dict[str, List[RawContigHit]] = defaultdict(list)
    for h in raw_hits:
        hits_by_qctg[h.query_contig].append(h)

    flipped_count = 0
    # 1. 每个 Query Contig 的主链定向与参考中位坐标计算
    for ctg in query.contigs:
        chits = hits_by_qctg.get(ctg.contig_id, [])
        if not chits:
            ctg.unplaced = True
            ctg.ref_anchor_start = None
            ctg.ref_anchor_end = None
            continue

        ctg.unplaced = False
        fwd_w = sum(h.align_length * (h.identity / 100.0) for h in chits if h.strand == "+")
        rev_w = sum(h.align_length * (h.identity / 100.0) for h in chits if h.strand == "-")

        if auto_orient_and_order and rev_w > fwd_w * 1.15 and rev_w >= max(300.0, ctg.length * 0.12):
            ctg.flipped = True
            ctg.orientation = "-"
            flipped_count += 1
        else:
            ctg.flipped = False
            ctg.orientation = "+"

        # 用主链方向（若无主链则全部）计算参考加权中位锚点
        dom_strand: SyntenyStrand = "-" if ctg.flipped else "+"
        dom_hits = [h for h in chits if h.strand == dom_strand] or chits
        weighted_mids: List[Tuple[float, float]] = []
        ref_starts: List[int] = []
        ref_ends: List[int] = []
        for h in dom_hits:
            r_off = ref_offset_map.get(h.target_contig, 0)
            rs = r_off + h.t_start
            re_ = r_off + h.t_end
            ref_starts.append(rs)
            ref_ends.append(re_)
            weighted_mids.append(((rs + re_) * 0.5, float(h.align_length) * (h.identity / 100.0)))

        ctg.ref_anchor_start = min(ref_starts) if ref_starts else None
        ctg.ref_anchor_end = max(ref_ends) if ref_ends else None
        ctg.display_order = int(_weighted_median(weighted_mids))

    # 2. 对单条环状 Contig（如环状噬菌体）检测跨起点回绕并对齐参考起点
    if auto_circular_shift and len(query.contigs) == 1 and query.contigs[0].is_circular:
        ctg = query.contigs[0]
        chits = hits_by_qctg.get(ctg.contig_id, [])
        shift = _estimate_circular_shift(ctg.length, ctg.flipped, chits, ref_offset_map, ref.total_length)
        if shift > 0:
            ctg.circular_shift_bp = shift

    # 3. 按参考锚点排序已定位 Contig；未定位 Contig 按长度降序置于末尾
    reordered_count = 0
    if auto_orient_and_order and len(query.contigs) > 1:
        placed = [c for c in query.contigs if not c.unplaced]
        unplaced = [c for c in query.contigs if c.unplaced]
        placed.sort(key=lambda c: (c.display_order, -c.length, c.original_index))
        unplaced.sort(key=lambda c: (-c.length, c.original_index))
        new_order = placed + unplaced
        for idx, ctg in enumerate(new_order):
            if ctg.original_index != idx:
                reordered_count += 1
        query.contigs = new_order

    query.refresh_offsets()
    return reordered_count, flipped_count


def _estimate_circular_shift(
    q_len: int,
    flipped: bool,
    chits: Sequence[RawContigHit],
    ref_offset_map: Dict[str, int],
    ref_total_len: int,
) -> int:
    """
    若环状基因组存在跨参考起止点的回绕匹配（即查询序列尾段匹配参考起点、头段匹配参考尾部），
    通过最大覆盖环状对角线偏移投票计算最优起点旋转偏移量（bp）。
    """
    if q_len < 1000 or ref_total_len < 1000 or not chits:
        return 0
    dom_strand: SyntenyStrand = "-" if flipped else "+"
    dom_hits = [h for h in chits if h.strand == dom_strand and h.align_length >= 300]
    if not dom_hits:
        return 0

    # 将每个命中变换到已翻转后的坐标，计算环状偏移 shift = (q_start - t_start) mod q_len
    bin_size = max(50, q_len // 400)
    votes: Dict[int, List[Tuple[int, float]]] = defaultdict(list)
    for h in dom_hits:
        qs = (q_len - h.q_end + 1) if flipped else h.q_start
        ts = ref_offset_map.get(h.target_contig, 0) + h.t_start
        raw_shift = (qs - ts) % q_len
        b_key = raw_shift // bin_size
        votes[b_key].append((raw_shift, float(h.align_length)))

    if not votes:
        return 0
    best_bin = max(votes.items(), key=lambda item: sum(w for _, w in item[1]))[1]
    best_weight = sum(w for _, w in best_bin)
    if best_weight < q_len * 0.45:
        return 0

    shift = int(round(_weighted_median([(float(s), w) for s, w in best_bin]))) % q_len
    # 偏移量接近 0 或接近全长时无需旋转（避免微小抖动）
    edge_tol = max(200, int(q_len * 0.02))
    if shift <= edge_tol or (q_len - shift) <= edge_tol:
        return 0
    return shift


def map_raw_hits_to_global(
    raw_hits: Sequence[RawContigHit],
    query: LoadedGenome,
    target: LoadedGenome,
    pair_prefix: str,
) -> List[SyntenyAlignmentHit]:
    """将当前坐标系下的 RawContigHit 转换为含全局与 Contig 双坐标的 SyntenyAlignmentHit。"""
    q_off = {c.contig_id: c.offset_start for c in query.contigs}
    t_off = {c.contig_id: c.offset_start for c in target.contigs}
    out: List[SyntenyAlignmentHit] = []
    for idx, h in enumerate(raw_hits, start=1):
        if h.query_contig not in q_off or h.target_contig not in t_off:
            continue
        qo = q_off[h.query_contig]
        to = t_off[h.target_contig]
        align_type = h.align_type if h.align_type in ("nucleotide", "translated", "protein") else "nucleotide"
        out.append(
            SyntenyAlignmentHit(
                hit_id=f"{pair_prefix}_h{idx:05d}",
                query_genome_id=query.genome_id,
                target_genome_id=target.genome_id,
                query_contig=h.query_contig,
                target_contig=h.target_contig,
                q_start=qo + h.q_start,
                q_end=qo + h.q_end,
                t_start=to + h.t_start,
                t_end=to + h.t_end,
                q_contig_start=h.q_start,
                q_contig_end=h.q_end,
                t_contig_start=h.t_start,
                t_contig_end=h.t_end,
                strand=h.strand,
                identity=h.identity,
                align_length=h.align_length,
                evalue=h.evalue,
                bitscore=h.bitscore,
                align_type=align_type,  # type: ignore[arg-type]
            )
        )
    return out


def _derive_adaptive_gap_bp(
    hits: Sequence[SyntenyAlignmentHit],
    min_genome_len: int,
    user_max_gap_bp: int,
) -> int:
    if user_max_gap_bp > 0:
        return user_max_gap_bp
    # 按较短基因组长度的 2.5% 自适应给出基线间隙，再限制在合理物理区间内
    base_gap = max(500, min(15000, int(min_genome_len * 0.025)))
    if len(hits) < 4:
        return base_gap
    ordered = sorted(hits, key=lambda h: h.q_start)
    pos_gaps = [
        ordered[i].q_start - ordered[i - 1].q_end
        for i in range(1, len(ordered))
        if ordered[i].query_contig == ordered[i - 1].query_contig
        and ordered[i].strand == ordered[i - 1].strand
        and 0 < (ordered[i].q_start - ordered[i - 1].q_end) <= base_gap * 2
    ]
    if not pos_gaps:
        return base_gap
    pos_gaps.sort()
    median_gap = pos_gaps[len(pos_gaps) // 2]
    return max(400, min(base_gap, max(median_gap * 3, 800)))


def _mark_translocations_via_weighted_lis(blocks: List[SyntenyBlock]) -> None:
    """
    在正链区块中用按长度加权的最长递增子序列（Weighted LIS）识别主共线性骨架；
    显著偏离主骨架顺序的正链区块标注为 translocation，反链区块标注为 inversion。
    """
    fwd_indices = [idx for idx, b in enumerate(blocks) if b.strand == "+"]
    if len(fwd_indices) <= 1:
        for b in blocks:
            b.event_type = "inversion" if b.strand == "-" else "collinear"
        return

    # 按 query 中点排序正链区块
    fwd_indices.sort(key=lambda idx: ((blocks[idx].q_start + blocks[idx].q_end) * 0.5, blocks[idx].q_start))
    n = len(fwd_indices)
    t_mids = [(blocks[i].t_start + blocks[i].t_end) * 0.5 for i in fwd_indices]
    weights = [float(blocks[i].length_bp) for i in fwd_indices]

    dp = list(weights)
    prev = [-1] * n
    for i in range(n):
        for j in range(i):
            if t_mids[j] <= t_mids[i]:
                cand = dp[j] + weights[i]
                if cand > dp[i]:
                    dp[i] = cand
                    prev[i] = j

    best_end = max(range(n), key=lambda idx: dp[idx])
    lis_set = set()
    cur = best_end
    while cur >= 0:
        lis_set.add(fwd_indices[cur])
        cur = prev[cur]

    for idx, b in enumerate(blocks):
        if b.strand == "-":
            b.event_type = "inversion"
        elif idx in lis_set:
            b.event_type = "collinear"
        else:
            b.event_type = "translocation"


def chain_hits_to_blocks(
    hits: Sequence[SyntenyAlignmentHit],
    *,
    query_len: int,
    target_len: int,
    min_block_length: int,
    max_gap_bp: int,
    is_adjacent_pair: bool,
    pair_prefix: str,
) -> List[SyntenyBlock]:
    """将一对基因组间的细碎 HSP 链化合并为宏观共线性区块，并自动分类正向/倒位/易位。"""
    if not hits:
        return []

    eff_gap = _derive_adaptive_gap_bp(hits, min(query_len, target_len), max_gap_bp)
    grouped: Dict[Tuple[str, str, SyntenyStrand], List[SyntenyAlignmentHit]] = defaultdict(list)
    for h in hits:
        grouped[(h.query_contig, h.target_contig, h.strand)].append(h)

    raw_blocks: List[SyntenyBlock] = []
    block_seq = 0

    for (q_ctg, t_ctg, strand), group_hits in grouped.items():
        group_hits.sort(key=lambda h: (h.q_start, -h.align_length))
        chains: List[List[SyntenyAlignmentHit]] = []

        for h in group_hits:
            placed = False
            for chain in reversed(chains):
                last = chain[-1]
                q_gap = h.q_start - last.q_end
                if q_gap > eff_gap or q_gap < -int(min(h.align_length, last.align_length) * 0.6):
                    continue
                if strand == "+":
                    t_gap = h.t_start - last.t_end
                    monotonic = h.t_end >= last.t_start
                else:
                    t_gap = last.t_start - h.t_end
                    monotonic = last.t_end >= h.t_start
                if not monotonic or t_gap > eff_gap or t_gap < -int(min(h.align_length, last.align_length) * 0.6):
                    continue
                # 防止跨越超大单侧缺失岛被强行连成一块（确保插入岛可见）
                if abs(q_gap - t_gap) > max(600, eff_gap // 2):
                    continue
                chain.append(h)
                placed = True
                break
            if not placed:
                chains.append([h])

        for chain in chains:
            qs = min(item.q_start for item in chain)
            qe = max(item.q_end for item in chain)
            ts = min(item.t_start for item in chain)
            te = max(item.t_end for item in chain)
            length_bp = max(qe - qs + 1, te - ts + 1)
            if length_bp < min_block_length:
                continue
            total_w = sum(max(1, item.align_length) for item in chain)
            avg_id = sum(item.identity * max(1, item.align_length) for item in chain) / total_w
            block_seq += 1
            raw_blocks.append(
                SyntenyBlock(
                    block_id=f"{pair_prefix}_b{block_seq:04d}",
                    query_genome_id=chain[0].query_genome_id,
                    target_genome_id=chain[0].target_genome_id,
                    query_contig=q_ctg,
                    target_contig=t_ctg,
                    q_start=qs,
                    q_end=qe,
                    t_start=ts,
                    t_end=te,
                    strand=strand,
                    event_type="inversion" if strand == "-" else "collinear",
                    identity=round(avg_id, 2),
                    length_bp=length_bp,
                    hit_count=len(chain),
                    is_adjacent_pair=is_adjacent_pair,
                )
            )

    _mark_translocations_via_weighted_lis(raw_blocks)
    raw_blocks.sort(key=lambda b: (b.q_start, -b.length_bp))
    return raw_blocks


def detect_unaligned_islands(
    track_a: SyntenyGenomeTrack,
    track_b: SyntenyGenomeTrack,
    genome_a_seq: str,
    genome_b_seq: str,
    pair_blocks: Sequence[SyntenyBlock],
    *,
    min_island_length: int,
    pair_prefix: str,
) -> List[SyntenyUnalignedIsland]:
    """
    识别一对基因组中未被共线性区块覆盖的连续特异区段（缺失岛 / 特异插入岛），
    并关联落入区间的注释基因与局部 GC 含量。
    """
    islands: List[SyntenyUnalignedIsland] = []
    idx_counter = 0

    specs = [
        (
            track_a,
            track_b.genome_id,
            genome_a_seq,
            [(b.t_start, b.t_end) if b.target_genome_id == track_a.genome_id else (b.q_start, b.q_end) for b in pair_blocks],
            "missing_in_query",
        ),
        (
            track_b,
            track_a.genome_id,
            genome_b_seq,
            [(b.q_start, b.q_end) if b.query_genome_id == track_b.genome_id else (b.t_start, b.t_end) for b in pair_blocks],
            "unique_insertion",
        ),
    ]

    for track, partner_id, full_seq, cov_raw, island_kind in specs:
        merged_cov = _merge_intervals(cov_raw)
        for ctg in track.contigs:
            c_start = ctg.offset_start + 1
            c_end = ctg.offset_end
            if c_end - c_start + 1 < min_island_length:
                continue
            local_cov = [
                (max(c_start, s), min(c_end, e))
                for s, e in merged_cov
                if e >= c_start and s <= c_end
            ]
            cursor = c_start
            gaps: List[Tuple[int, int]] = []
            for s, e in local_cov:
                if s - cursor >= min_island_length:
                    gaps.append((cursor, s - 1))
                cursor = max(cursor, e + 1)
            if c_end - cursor + 1 >= min_island_length:
                gaps.append((cursor, c_end))

            for gs, ge in gaps:
                idx_counter += 1
                sub_seq = full_seq[gs - 1 : ge] if ge <= len(full_seq) else ""
                overlapping_feats = [
                    f.product
                    for f in track.features
                    if f.end >= gs and f.start <= ge and f.product
                ]
                unique_prods: List[str] = []
                for prod in overlapping_feats:
                    if prod not in unique_prods:
                        unique_prods.append(prod)
                    if len(unique_prods) >= 8:
                        break
                islands.append(
                    SyntenyUnalignedIsland(
                        island_id=f"{pair_prefix}_isl{idx_counter:04d}",
                        genome_id=track.genome_id,
                        partner_genome_id=partner_id,
                        contig_id=ctg.contig_id,
                        start=gs,
                        end=ge,
                        length_bp=ge - gs + 1,
                        island_kind=island_kind,  # type: ignore[arg-type]
                        gc_percent=compute_gc_percent(sub_seq),
                        feature_count=len(overlapping_feats),
                        feature_products=unique_prods,
                    )
                )
    islands.sort(key=lambda item: item.length_bp, reverse=True)
    return islands


def compute_pair_metrics(
    track_a: SyntenyGenomeTrack,
    track_b: SyntenyGenomeTrack,
    pair_blocks: Sequence[SyntenyBlock],
    *,
    is_adjacent: bool,
    ani: Optional[float] = None,
    af: Optional[float] = None,
    taxonomy_call: str = "",
) -> SyntenyPairMetrics:
    """计算成对基因组的共线性覆盖率、倒位占比、平均一致度与事件计数。"""
    intervals_a: List[Tuple[int, int]] = []
    intervals_b: List[Tuple[int, int]] = []
    inv_intervals_b: List[Tuple[int, int]] = []

    col_cnt = 0
    inv_cnt = 0
    tra_cnt = 0
    weighted_id_sum = 0.0
    weight_sum = 0

    for b in pair_blocks:
        if b.target_genome_id == track_a.genome_id:
            intervals_a.append((b.t_start, b.t_end))
            intervals_b.append((b.q_start, b.q_end))
            if b.event_type == "inversion":
                inv_intervals_b.append((b.q_start, b.q_end))
        else:
            intervals_a.append((b.q_start, b.q_end))
            intervals_b.append((b.t_start, b.t_end))
            if b.event_type == "inversion":
                inv_intervals_b.append((b.t_start, b.t_end))

        if b.event_type == "collinear":
            col_cnt += 1
        elif b.event_type == "inversion":
            inv_cnt += 1
        else:
            tra_cnt += 1

        weighted_id_sum += b.identity * b.length_bp
        weight_sum += b.length_bp

    aligned_a = _covered_bp(intervals_a)
    aligned_b = _covered_bp(intervals_b)
    inv_bp = _covered_bp(inv_intervals_b)

    cov_a = round(min(100.0, (aligned_a / max(1, track_a.total_length)) * 100.0), 2)
    cov_b = round(min(100.0, (aligned_b / max(1, track_b.total_length)) * 100.0), 2)
    inv_pct = round(min(100.0, (inv_bp / max(1, track_b.total_length)) * 100.0), 2)
    mean_id = round(weighted_id_sum / weight_sum, 2) if weight_sum > 0 else 0.0

    return SyntenyPairMetrics(
        genome_a=track_a.genome_id,
        genome_b=track_b.genome_id,
        is_adjacent=is_adjacent,
        block_count=len(pair_blocks),
        collinear_count=col_cnt,
        inversion_count=inv_cnt,
        translocation_count=tra_cnt,
        aligned_bp_a=aligned_a,
        aligned_bp_b=aligned_b,
        coverage_a_pct=cov_a,
        coverage_b_pct=cov_b,
        inversion_bp=inv_bp,
        inversion_pct=inv_pct,
        mean_identity=mean_id,
        ani=ani,
        af=af,
        taxonomy_call=taxonomy_call,
    )


def suggest_track_order(
    genome_ids: Sequence[str],
    ref_id: str,
    ani_matrix: Dict[str, Dict[str, Optional[float]]],
    pair_metrics: Sequence[SyntenyPairMetrics],
) -> List[str]:
    """根据与参考基因组的 ANI / 共线性覆盖度降序建议最清晰的轨道排列顺序。"""
    if len(genome_ids) <= 2 or ref_id not in genome_ids:
        return list(genome_ids)

    cov_to_ref: Dict[str, float] = {}
    for pm in pair_metrics:
        if pm.genome_a == ref_id:
            cov_to_ref[pm.genome_b] = (pm.coverage_a_pct + pm.coverage_b_pct) * 0.5
        elif pm.genome_b == ref_id:
            cov_to_ref[pm.genome_a] = (pm.coverage_a_pct + pm.coverage_b_pct) * 0.5

    others = [gid for gid in genome_ids if gid != ref_id]

    def _score(gid: str) -> Tuple[float, float]:
        ani_val = (ani_matrix.get(ref_id) or {}).get(gid)
        return (float(ani_val) if ani_val is not None else -1.0, cov_to_ref.get(gid, 0.0))

    others.sort(key=_score, reverse=True)
    return [ref_id] + others
