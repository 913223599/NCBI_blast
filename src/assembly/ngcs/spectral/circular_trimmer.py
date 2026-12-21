# -*- coding: utf-8 -*-
"""
NGCS 通用环状重叠拓扑修剪与多聚体/倒位折叠去冗余引擎
(Universal Direct and Inverted Circular Topology Trimmer & Concatemer Resolver)

功能特性:
1. 高阶多聚体递归解绕 (Higher-order Rolling Concatemer Resolution)
   - 基于 K-mer 频谱周期探测与递归单倍体降解
2. 正向同向双聚体/多倍体修剪 (Direct Tandem Dimer: S = G + G)
   - 消除质粒与染色体在组装或滚环复制中形成的直接倍增冗余
3. 反向倒位双聚体修剪 (Inverted Palindromic Dimer: S = G + RC(G))
   - 支持高保真对称反向互补双倍体解绕 (最高支持 8% 生物学变异容差)
4. 不对称反向折叠嵌合体消除 (Asymmetric Palindromic Foldback)
5. 头部/尾部直接与反向循环重叠修剪 (Direct & Inverted Terminal Overhangs)
"""

from typing import Tuple, List, Any

from src.assembly.ngcs.utils.edlib_compat import edlib
from src.assembly.ngcs.shortread.parallel_engine import reverse_complement

def _extract_edit_distance(aln_res: Any) -> int:
    """安全提取 edlib 比对结果的编辑距离"""
    if isinstance(aln_res, dict):
        ed = aln_res.get('editDistance')
        if isinstance(ed, int):
            return ed
    return -1

def _extract_locations(aln_res: Any) -> List[Tuple[int, int]]:
    """安全提取 edlib 比对结果位置"""
    if isinstance(aln_res, dict):
        locs = aln_res.get('locations')
        if isinstance(locs, list):
            res: List[Tuple[int, int]] = []
            for item in locs:
                if isinstance(item, (tuple, list)) and len(item) == 2:
                    res.append((int(item[0]), int(item[1])))
            return res
    return []

def trim_palindromic_foldback(
    seq: str, 
    min_foldback_len: int = 2000, 
    max_divergence: float = 0.04
) -> Tuple[str, bool, int]:
    """
    探测并修剪非对称反向折叠嵌合体 (Asymmetric Palindromic Foldback Chimera).
    """
    L = len(seq)
    if L < min_foldback_len * 2:
        return seq, False, L

    probe_len = 1000
    for probe_offset in [1000, 3000, 5000, 8000, 12000]:
        if L < probe_offset + probe_len + min_foldback_len:
            break
        probe = seq[L - probe_offset - probe_len : L - probe_offset]
        probe_rc = reverse_complement(probe)

        max_ed = max(2, int(probe_len * max_divergence))
        aln = edlib.align(probe_rc, seq[:L - min_foldback_len], mode='HW', task='locations', k=max_ed)
        locs = _extract_locations(aln)
        if _extract_edit_distance(aln) != -1 and locs:
            match_start, match_end = locs[0]
            tail_center = L - probe_offset - probe_len // 2
            prefix_center = (match_start + match_end) // 2
            cand_P = (tail_center + prefix_center) // 2

            tail_len = L - cand_P
            if tail_len >= min_foldback_len and cand_P >= min_foldback_len:
                check_w = min(tail_len, cand_P, 10000)
                t_probe = seq[L - check_w : L]
                t_rc = reverse_complement(t_probe)
                aln_check = edlib.align(t_rc, seq[:cand_P], mode='HW')
                if _extract_edit_distance(aln_check) <= int(check_w * max_divergence):
                    d_trans = 0
                    for d in range(100, min(cand_P, L - cand_P, 4000), 50):
                        if d >= 300:
                            l_outer = seq[cand_P - d : cand_P - d + 200]
                            r_outer = seq[cand_P + d - 200 : cand_P + d]
                            r_outer_rc = reverse_complement(r_outer)
                            ed_outer = _extract_edit_distance(edlib.align(l_outer, r_outer_rc, mode='NW'))
                            if ed_outer != -1 and ed_outer <= int(200 * max_divergence):
                                d_trans = d
                                break

                    cut_point = (cand_P - d_trans) if d_trans > 0 else cand_P
                    return seq[:cut_point], True, cut_point

    return seq, False, L

def _trim_symmetric_dimer(
    seq: str,
    half_L: int,
    min_period: int,
    min_overhang: int,
    max_divergence: float,
) -> Tuple[str, bool, int]:
    """检测并递归解绕正向同向/反向倒位双聚体。"""
    if half_L < min_period:
        return seq, False, 0
    first_half = seq[:half_L]
    second_half = seq[half_L : 2 * half_L]

    max_ed_dimer = max(2, int(half_L * max(max_divergence, 0.05)))
    ed_direct = _extract_edit_distance(
        edlib.align(first_half, second_half, mode='NW', task='distance', k=max_ed_dimer)
    )
    if ed_direct != -1 and ed_direct <= max_ed_dimer:
        sub_seq, _, _ = trim_circular_wrap(
            first_half, min_period=min_period, min_overhang=min_overhang, max_divergence=max_divergence
        )
        return sub_seq, True, len(sub_seq)

    max_ed_inv = max(2, int(half_L * max(max_divergence, 0.08)))
    ed_inv = _extract_edit_distance(
        edlib.align(first_half, reverse_complement(second_half), mode='NW', task='distance', k=max_ed_inv)
    )
    if ed_inv != -1 and ed_inv <= max_ed_inv:
        sub_seq, _, _ = trim_circular_wrap(
            first_half, min_period=min_period, min_overhang=min_overhang, max_divergence=max_divergence
        )
        return sub_seq, True, len(sub_seq)
    return seq, False, 0


def _trim_kmer_monomer(
    seq: str,
    min_period: int,
    min_overhang: int,
    max_divergence: float,
) -> Tuple[str, bool, int]:
    """基于 K-mer 频度谱探测基元多聚体单体周期并校验全长周期性。"""
    L = len(seq)
    if L < min_period * 2:
        return seq, False, 0
    from src.assembly.ngcs.spectral.backbone import find_fundamental_monomer_period

    p_kmer = find_fundamental_monomer_period(seq, min_period=min_period)
    if p_kmer <= 0 or p_kmer > L - min_overhang:
        return seq, False, 0
    cand_sub = seq[:p_kmer]
    is_valid = False
    if p_kmer <= L // 2:
        next_chunk = seq[p_kmer : 2 * p_kmer]
        max_ed_p = max(4, int(p_kmer * max(max_divergence, 0.08)))
        ed_pf = _extract_edit_distance(edlib.align(cand_sub, next_chunk, mode='NW', task='distance', k=max_ed_p))
        if ed_pf != -1 and ed_pf <= max_ed_p:
            is_valid = True
        else:
            ed_pr = _extract_edit_distance(
                edlib.align(cand_sub, reverse_complement(next_chunk), mode='NW', task='distance', k=max_ed_p)
            )
            is_valid = ed_pr != -1 and ed_pr <= max_ed_p
    else:
        ovlp = L - p_kmer
        max_ed_ovlp = max(2, int(ovlp * max_divergence))
        ed_ov = _extract_edit_distance(
            edlib.align(seq[:ovlp], seq[p_kmer:], mode='NW', task='distance', k=max_ed_ovlp)
        )
        is_valid = ed_ov != -1 and ed_ov <= max_ed_ovlp

    if not is_valid:
        return seq, False, 0
    sub_seq, sub_circ, _ = trim_circular_wrap(
        cand_sub, min_period=min_period, min_overhang=min_overhang, max_divergence=max_divergence
    )
    if sub_circ:
        return sub_seq, True, len(sub_seq)
    return cand_sub, True, p_kmer


def _trim_direct_overhangs(
    seq: str,
    min_period: int,
    min_overhang: int,
    max_divergence: float,
) -> Tuple[str, bool, int]:
    """多锚点直接循环重叠修剪。"""
    L = len(seq)
    k_anchor = 40
    anchors = [
        (offset, seq[offset : offset + k_anchor])
        for offset in range(0, min(1500, L // 4), 100)
        if offset + k_anchor <= L
    ] or [(0, seq[:k_anchor])]

    cand_periods_set = set()
    for offset, anchor_seq in anchors:
        curr_idx = offset + min_period
        while curr_idx <= L - k_anchor:
            found_pos = seq.find(anchor_seq, curr_idx)
            if found_pos == -1:
                break
            p_cand = found_pos - offset
            if p_cand >= min_period and (L - p_cand) >= min_overhang:
                cand_periods_set.add(p_cand)
            curr_idx = found_pos + 1

    for p in sorted(cand_periods_set):
        overlap_len = L - p
        if overlap_len < min_overhang or overlap_len > min(8000, L // 2):
            continue
        max_allowed_ed = max(2, int(overlap_len * max_divergence))
        ed = _extract_edit_distance(edlib.align(seq[:overlap_len], seq[p:], mode='NW', task='distance', k=max_allowed_ed))
        if ed != -1 and ed <= max_allowed_ed:
            cand_sub = seq[:p]
            sub_seq, sub_circ, _ = trim_circular_wrap(
                cand_sub, min_period=min_period, min_overhang=min_overhang, max_divergence=max_divergence
            )
            return (sub_seq, True, len(sub_seq)) if sub_circ else (cand_sub, True, p)
    return seq, False, 0


def _trim_inverted_overhang(
    seq: str,
    min_period: int,
    min_overhang: int,
    max_divergence: float,
) -> Tuple[str, bool, int]:
    """末端反向互补拼接重叠修剪 (Tail ≈ RC(Head))。"""
    L = len(seq)
    max_search_w = min(4000, L // 4)
    if L < min_period + min_overhang or max_search_w < min_overhang:
        return seq, False, 0
    w_exact = 0
    while w_exact < max_search_w and seq[L - 1 - w_exact] == reverse_complement(seq[w_exact]):
        w_exact += 1
    best_inv_w = w_exact if w_exact >= min_overhang else 0
    if best_inv_w == 0:
        for test_w in range(max_search_w, min_overhang - 1, -10):
            max_ed = max(2, int(test_w * max_divergence))
            ed_check = _extract_edit_distance(
                edlib.align(seq[L - test_w :], reverse_complement(seq[:test_w]), mode='NW', task='distance', k=max_ed)
            )
            if ed_check != -1 and ed_check <= max_ed:
                best_inv_w = test_w
                break
    if best_inv_w >= min_overhang:
        cand_sub = seq[: L - best_inv_w]
        if len(cand_sub) >= min_period:
            sub_seq, sub_circ, _ = trim_circular_wrap(
                cand_sub, min_period=min_period, min_overhang=min_overhang, max_divergence=max_divergence
            )
            return (sub_seq, True, len(sub_seq)) if sub_circ else (cand_sub, True, len(cand_sub))
    return seq, False, 0


def trim_circular_wrap(
    seq: str,
    min_period: int = 2000,
    min_overhang: int = 50,
    max_divergence: float = 0.02
) -> Tuple[str, bool, int]:
    """检测并修剪环状序列的多倍拼接冗余与倒位折叠嵌合体，自动递归降解至严格 1 倍体。"""
    if not seq:
        return "", False, 0
    L = len(seq)
    if L < min_period + min_overhang:
        return seq, False, 0

    for fn in (
        lambda: _trim_symmetric_dimer(seq, L // 2, min_period, min_overhang, max_divergence),
        lambda: _trim_kmer_monomer(seq, min_period, min_overhang, max_divergence),
    ):
        trimmed, is_circ, period = fn()
        if is_circ:
            return trimmed, True, period

    seq_fb, is_fb, cut_p = trim_palindromic_foldback(
        seq, min_foldback_len=max(2000, min_period), max_divergence=max_divergence * 2.0
    )
    if is_fb and cut_p >= max(min_period, int(L * 0.25)):
        inner_trimmed, inner_circ, inner_p = trim_circular_wrap(
            seq_fb, min_period=min_period, min_overhang=min_overhang, max_divergence=max_divergence
        )
        return (inner_trimmed, True, inner_p) if inner_circ else (seq_fb, True, cut_p)

    trimmed, is_circ, period = _trim_direct_overhangs(seq, min_period, min_overhang, max_divergence)
    if is_circ:
        return trimmed, True, period
    return _trim_inverted_overhang(seq, min_period, min_overhang, max_divergence)
