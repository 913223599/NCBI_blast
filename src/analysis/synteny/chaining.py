# -*- coding: utf-8 -*-
"""
共线性区块链化、多 Contig 参考引导重排定向、环状起点旋转与结构变异/特异岛检测。
算法原则：完全基于坐标单调性、加权中位数与加权最长递增子序列（LIS）推导，无硬编码样本特例。
"""
from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from .aligner import RawContigHit
from .loader import LoadedContig, LoadedGenome, compute_gc_percent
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


def _interval_overlap_bp(merged: Sequence[Tuple[int, int]], start: int, end: int) -> int:
    """在有序不重叠区间列表上用二分定位计算 [start, end] 的已覆盖碱基数。"""
    if not merged or start > end:
        return 0
    idx = bisect_left(merged, (start, -1))
    if idx > 0:
        idx -= 1
    ov = 0
    n = len(merged)
    while idx < n:
        ms, me = merged[idx]
        if ms > end:
            break
        if me >= start:
            ov += min(end, me) - max(start, ms) + 1
        idx += 1
    return ov


def _insert_interval(merged: List[Tuple[int, int]], start: int, end: int) -> None:
    """向有序不重叠区间列表增量插入并合并 [start, end]。"""
    if start > end:
        return
    idx = bisect_left(merged, (start, end))
    if idx > 0 and merged[idx - 1][1] >= start - 1:
        idx -= 1
    new_s, new_e = start, end
    end_idx = idx
    n = len(merged)
    while end_idx < n and merged[end_idx][0] <= new_e + 1:
        ms, me = merged[end_idx]
        if ms < new_s:
            new_s = ms
        if me > new_e:
            new_e = me
        end_idx += 1
    merged[idx:end_idx] = [(new_s, new_e)]


@dataclass
class ChainingDiagnostics:
    """链化与 1-对-1 主匹配过滤的完整产出。"""

    blocks: List[SyntenyBlock]
    all_candidate_blocks: List[SyntenyBlock]
    kept_hits: List[SyntenyAlignmentHit]
    filtered_repeat_count: int = 0


def reorder_and_orient_genome(
    query: LoadedGenome,
    ref: LoadedGenome,
    raw_hits: Sequence[RawContigHit],
    *,
    auto_orient_and_order: bool = True,
    auto_circular_shift: bool = True,
) -> Tuple[int, int, int]:
    """
    基于与参考基因组的初筛比对，对 Query 的多 Contig 做参考引导定向与排序；
    对单条环状基因组及多 Contig 中的环状质粒/复制子按目标 Contig 局部坐标检测跨切口回绕并自动旋转起点对齐。
    返回 (重排发生位移的 Contig 数, 被翻转方向的 Contig 数, 被环状起点旋转对齐的 Contig 数)。
    """
    if not query.contigs or not raw_hits:
        query.refresh_offsets()
        return 0, 0, 0

    ref.refresh_offsets()
    ref_offset_map = {c.contig_id: c.offset_start for c in ref.contigs}
    ref_contig_map = {c.contig_id: c for c in ref.contigs}

    hits_by_qctg: Dict[str, List[RawContigHit]] = defaultdict(list)
    for h in raw_hits:
        hits_by_qctg[h.query_contig].append(h)

    flipped_count = 0
    circular_shifted_count = 0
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

    # 2. 对单条环状基因组及多 Contig 中的环状质粒/染色体检测跨切口回绕并按局部坐标旋转起点对齐
    if auto_circular_shift:
        for ctg in query.contigs:
            if ctg.unplaced or ctg.length < 1000:
                continue
            chits = hits_by_qctg.get(ctg.contig_id, [])
            shift = _estimate_contig_circular_shift(ctg, chits, ref_contig_map)
            if shift > 0:
                ctg.circular_shift_bp = shift
                circular_shifted_count += 1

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
    return reordered_count, flipped_count, circular_shifted_count


def _estimate_contig_circular_shift(
    ctg: LoadedContig,
    chits: Sequence[RawContigHit],
    ref_contig_map: Dict[str, LoadedContig],
) -> int:
    """
    针对单条 Query Contig（支持单环噬菌体与多 Contig 中的环状质粒）在主导目标 Contig 局部坐标系下
    估计最优环状起始旋转偏移（bp）。
    安全守卫：
    - 要求主导目标 Contig 占比 >= 75% 且长度比 >= 0.85（同复制子 1-对-1 匹配），杜绝误旋线性碎片；
    - 任一方显式标注 circular 时放行标准覆盖阈值 (>=45%)；
    - 双方均未标注 circular 时，仅当检出切口两侧双向环绕且总覆盖 >=75% 才认定为环状复制子切口位移。
    """
    q_len = ctg.length
    if q_len < 1000 or not chits:
        return 0
    dom_strand: SyntenyStrand = "-" if ctg.flipped else "+"
    dom_hits = [h for h in chits if h.strand == dom_strand and h.align_length >= 300]
    if not dom_hits:
        return 0

    by_target: Dict[str, List[RawContigHit]] = defaultdict(list)
    target_weights: Dict[str, float] = defaultdict(float)
    for h in dom_hits:
        if h.target_contig not in ref_contig_map:
            continue
        by_target[h.target_contig].append(h)
        target_weights[h.target_contig] += float(h.align_length) * (h.identity / 100.0)
    if not target_weights:
        return 0

    total_w = sum(target_weights.values())
    best_t_id, best_w = max(target_weights.items(), key=lambda item: item[1])
    if total_w <= 0 or (best_w / total_w) < 0.75:
        return 0

    best_t_ctg = ref_contig_map[best_t_id]
    t_len = best_t_ctg.length
    if t_len < 1000:
        return 0
    if (min(q_len, t_len) / max(q_len, t_len)) < 0.85:
        return 0

    explicit_circular = bool(ctg.is_circular or best_t_ctg.is_circular)
    return _estimate_circular_shift_from_local_hits(
        q_len=q_len,
        flipped=ctg.flipped,
        local_hits=by_target[best_t_id],
        explicit_circular=explicit_circular,
    )


def _estimate_circular_shift_from_local_hits(
    *,
    q_len: int,
    flipped: bool,
    local_hits: Sequence[RawContigHit],
    explicit_circular: bool,
) -> int:
    """在单对目标 Contig 局部坐标下通过环形分桶投票与双向环绕校验求解最优起点偏移量（bp）。"""
    if not local_hits:
        return 0

    bin_size = max(50, q_len // 400)
    num_bins = max(1, (q_len + bin_size - 1) // bin_size)
    # 每条记录: (raw_shift, qs, qe, ts, te, weight)
    bin_items: Dict[int, List[Tuple[int, int, int, int, int, float]]] = defaultdict(list)

    for h in local_hits:
        if flipped:
            qs = q_len - h.q_end + 1
            qe = q_len - h.q_start + 1
        else:
            qs = h.q_start
            qe = h.q_end
        ts = h.t_start
        te = h.t_end
        raw_shift = (qs - ts) % q_len
        b_key = (raw_shift // bin_size) % num_bins
        bin_items[b_key].append((raw_shift, qs, qe, ts, te, float(h.align_length) * (h.identity / 100.0)))

    if not bin_items:
        return 0

    # 合并循环相邻 3 个桶（防止真实偏移正好落在桶边界被拆散），按不重叠 Query 覆盖长度择优
    best_cluster: List[Tuple[int, int, int, int, int, float]] = []
    best_cov_bp = 0
    best_center_bin = 0
    for b_key in bin_items:
        neighbor_keys = {b_key}
        if num_bins >= 2:
            neighbor_keys.add((b_key - 1) % num_bins)
            neighbor_keys.add((b_key + 1) % num_bins)
        cluster = [entry for k in neighbor_keys for entry in bin_items.get(k, ())]
        cov_bp = _covered_bp([(item[1], item[2]) for item in cluster])
        if cov_bp > best_cov_bp:
            best_cov_bp = cov_bp
            best_cluster = cluster
            best_center_bin = b_key

    min_cov_ratio = 0.45 if explicit_circular else 0.75
    if best_cov_bp < q_len * min_cov_ratio:
        return 0

    # 以主桶中心为锚展开环形坐标，避免 0 / q_len 边界取中位数产生跳变
    anchor = (best_center_bin * bin_size + bin_size // 2) % q_len
    half_len = q_len * 0.5
    unwrapped: List[Tuple[float, float]] = []
    pos_diffs: List[Tuple[float, float]] = []
    pos_ivs: List[Tuple[int, int]] = []
    neg_ivs: List[Tuple[int, int]] = []

    for raw_shift, qs, qe, ts, _te, weight in best_cluster:
        delta = raw_shift - anchor
        if delta > half_len:
            delta -= q_len
        elif delta < -half_len:
            delta += q_len
        unwrapped.append((anchor + delta, weight))

        # 真环状跨切口回绕必同时具备：
        # 1) 正位移命中 (qs > ts)：Query 后段贴合 Target 头部
        # 2) 负位移命中 (qs < ts)：Query 前段贴合 Target 尾部
        # 线性前缀/后缀长度差异仅有单侧位移，据此彻底阻断对线性 Contig 的误旋。
        signed_diff = qs - ts
        if signed_diff > 0:
            pos_diffs.append((float(signed_diff), weight))
            pos_ivs.append((qs, qe))
        elif signed_diff < 0:
            neg_ivs.append((qs, qe))

    min_side_bp = max(300, int(q_len * 0.02)) if explicit_circular else max(500, int(q_len * 0.03))
    if _covered_bp(pos_ivs) < min_side_bp or _covered_bp(neg_ivs) < min_side_bp:
        return 0

    # 优先以正位移侧（直接锚定参考起点 ts=1）计算精确偏移，避免两端 k-mer 重叠引起微小偏移
    if pos_diffs:
        shift = int(round(_weighted_median(pos_diffs))) % q_len
    else:
        shift = int(round(_weighted_median(unwrapped))) % q_len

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


def filter_blocks_one_to_one(
    candidates: Sequence[Tuple[SyntenyBlock, float, List[SyntenyAlignmentHit]]],
    *,
    min_block_length: int,
    max_overlap_ratio: float = 0.50,
) -> Tuple[List[SyntenyBlock], List[SyntenyAlignmentHit], int]:
    """
    对链化后的候选共线性区块执行确定性 1-对-1 主匹配筛选（对标 MUMmer delta-filter -1 语义）：
    - 按无重叠有效对齐得分降序占位，消除多拷贝重复序列（rRNA / IS / 串联重复）产生的次优交叉命中；
    - 要求候选块在 Query 与 Target 两侧均保留至少 50% 非重叠比例且净新增长度 >= min_block_length；
    - 真实倒位与真实易位占据独立非重叠基因组区间，100% 保留。
    """
    if not candidates:
        return [], [], 0

    ordered = sorted(
        candidates,
        key=lambda item: (
            -item[1],
            -item[0].identity,
            -item[0].length_bp,
            item[0].q_start,
            item[0].t_start,
        ),
    )

    used_q: List[Tuple[int, int]] = []
    used_t: List[Tuple[int, int]] = []
    kept_blocks: List[SyntenyBlock] = []
    kept_hits: List[SyntenyAlignmentHit] = []
    filtered_count = 0

    for blk, _score, chain_hits in ordered:
        len_q = max(1, blk.q_end - blk.q_start + 1)
        len_t = max(1, blk.t_end - blk.t_start + 1)
        ov_q = _interval_overlap_bp(used_q, blk.q_start, blk.q_end)
        ov_t = _interval_overlap_bp(used_t, blk.t_start, blk.t_end)
        uncov_q = len_q - ov_q
        uncov_t = len_t - ov_t

        if (
            (ov_q / len_q) > max_overlap_ratio
            or (ov_t / len_t) > max_overlap_ratio
            or uncov_q < min_block_length
            or uncov_t < min_block_length
        ):
            filtered_count += 1
            continue

        _insert_interval(used_q, blk.q_start, blk.q_end)
        _insert_interval(used_t, blk.t_start, blk.t_end)
        kept_blocks.append(blk)
        kept_hits.extend(chain_hits)

    return kept_blocks, kept_hits, filtered_count


def chain_hits_with_diagnostics(
    hits: Sequence[SyntenyAlignmentHit],
    *,
    query_len: int,
    target_len: int,
    min_block_length: int,
    max_gap_bp: int,
    is_adjacent_pair: bool,
    pair_prefix: str,
    primary_only: bool = True,
) -> ChainingDiagnostics:
    """将一对基因组间的细碎 HSP 链化为宏观区块，可选执行 1-对-1 主匹配过滤并分类正向/倒位/易位。"""
    if not hits:
        return ChainingDiagnostics(blocks=[], all_candidate_blocks=[], kept_hits=[], filtered_repeat_count=0)

    eff_gap = _derive_adaptive_gap_bp(hits, min(query_len, target_len), max_gap_bp)
    grouped: Dict[Tuple[str, str, SyntenyStrand], List[SyntenyAlignmentHit]] = defaultdict(list)
    for h in hits:
        grouped[(h.query_contig, h.target_contig, h.strand)].append(h)

    candidates: List[Tuple[SyntenyBlock, float, List[SyntenyAlignmentHit]]] = []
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
            eff_aligned = min(
                _covered_bp([(item.q_start, item.q_end) for item in chain]),
                _covered_bp([(item.t_start, item.t_end) for item in chain]),
            )
            primary_score = float(eff_aligned) * ((avg_id / 100.0) ** 2)
            block_seq += 1
            blk = SyntenyBlock(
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
            candidates.append((blk, primary_score, chain))

    all_candidate_blocks = [item[0] for item in candidates]
    if primary_only:
        final_blocks, kept_hits, filtered_count = filter_blocks_one_to_one(
            candidates,
            min_block_length=min_block_length,
        )
    else:
        final_blocks = list(all_candidate_blocks)
        kept_hits = [h for _b, _s, ch in candidates for h in ch] or list(hits)
        filtered_count = 0

    _mark_translocations_via_weighted_lis(final_blocks)
    final_blocks.sort(key=lambda b: (b.q_start, -b.length_bp))
    for seq_idx, blk in enumerate(final_blocks, start=1):
        blk.block_id = f"{pair_prefix}_b{seq_idx:04d}"

    return ChainingDiagnostics(
        blocks=final_blocks,
        all_candidate_blocks=all_candidate_blocks,
        kept_hits=kept_hits,
        filtered_repeat_count=filtered_count,
    )


def chain_hits_to_blocks(
    hits: Sequence[SyntenyAlignmentHit],
    *,
    query_len: int,
    target_len: int,
    min_block_length: int,
    max_gap_bp: int,
    is_adjacent_pair: bool,
    pair_prefix: str,
    primary_only: bool = True,
) -> List[SyntenyBlock]:
    """将一对基因组间的细碎 HSP 链化合并为宏观共线性区块，并自动分类正向/倒位/易位。"""
    return chain_hits_with_diagnostics(
        hits,
        query_len=query_len,
        target_len=target_len,
        min_block_length=min_block_length,
        max_gap_bp=max_gap_bp,
        is_adjacent_pair=is_adjacent_pair,
        pair_prefix=pair_prefix,
        primary_only=primary_only,
    ).blocks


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
