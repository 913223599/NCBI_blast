# -*- coding: utf-8 -*-
"""
局域微装配补洞器 (Local GapCloser).
针对排定顺序与方向的相连 Contig 对:
1. 优先尝试与估计间隙一致的 Dovetail 0-错配精确重叠熔接;
2. 在估计间隙接近 0 或负重叠时允许微错配重叠检测;
3. 可选支持基于局域读段锚点一致性的安全微补洞;
4. 无可靠证据时诚实填充物理估计间距 N，绝不零距离硬拼。
"""
from __future__ import annotations

from collections import Counter
from typing import Dict, List, Optional, Tuple

from src.assembly.ngcs.spectral.backbone import reverse_complement


def _build_flank_kmer_positions(
    tail1: str,
    head2: str,
    anchor_k: int,
) -> Tuple[Dict[str, int], Dict[str, int]]:
    left_pos: Dict[str, int] = {}
    for i in range(max(0, len(tail1) - 180), len(tail1) - anchor_k + 1):
        km = tail1[i : i + anchor_k]
        if "N" not in km:
            left_pos[km] = i

    right_pos: Dict[str, int] = {}
    for j in range(0, min(len(head2) - anchor_k + 1, 180)):
        km = head2[j : j + anchor_k]
        if "N" not in km:
            right_pos[km] = j
    return left_pos, right_pos


def _extract_read_bridge(
    raw_read: str,
    tail1_len: int,
    left_pos: Dict[str, int],
    right_pos: Dict[str, int],
    anchor_k: int,
    max_gap_len: int,
) -> Optional[str]:
    for cand in (raw_read, reverse_complement(raw_read)):
        if len(cand) < anchor_k * 2:
            continue
        l_hit = None
        r_hit = None
        for p in range(0, len(cand) - anchor_k + 1):
            km = cand[p : p + anchor_k]
            if l_hit is None and km in left_pos:
                l_hit = (p, left_pos[km])
            elif l_hit is not None and km in right_pos:
                r_hit = (p, right_pos[km])
                break
        if l_hit is not None and r_hit is not None and r_hit[0] > l_hit[0]:
            tail_remain = tail1_len - (l_hit[1] + anchor_k)
            head_prefix = r_hit[1]
            start_in_r = l_hit[0] + anchor_k + tail_remain
            end_in_r = r_hit[0] - head_prefix
            if end_in_r >= start_in_r and (end_in_r - start_in_r) <= max_gap_len:
                return cand[start_in_r:end_in_r]
    return None


def _build_anchor_consensus(
    tail1: str,
    head2: str,
    reads: List[str],
    anchor_k: int = 21,
    min_support: int = 3,
    max_gap_len: int = 600,
) -> Optional[str]:
    """Use anchor k-mers from flanking ends to safely bridge a short gap with reads."""
    if not reads or len(tail1) < anchor_k or len(head2) < anchor_k:
        return None

    left_pos, right_pos = _build_flank_kmer_positions(tail1, head2, anchor_k)
    if not left_pos or not right_pos:
        return None

    bridges: List[str] = []
    for raw_r in reads:
        bridge = _extract_read_bridge(raw_r, len(tail1), left_pos, right_pos, anchor_k, max_gap_len)
        if bridge is not None:
            bridges.append(bridge)

    if len(bridges) < min_support:
        return None

    # Require dominant consistent bridge length
    len_counts = Counter(len(b) for b in bridges)
    best_len, best_len_cnt = len_counts.most_common(1)[0]
    if best_len_cnt < min_support or (best_len_cnt / len(bridges)) < 0.70:
        return None

    same_len = [b for b in bridges if len(b) == best_len]
    if best_len == 0:
        # Directly abutting contigs verified by >= min_support spanning reads
        return ""

    consensus_chars: List[str] = []
    for pos in range(best_len):
        col = Counter(b[pos] for b in same_len if b[pos] in "ACGT")
        if not col:
            return None
        base, cnt = col.most_common(1)[0]
        if (cnt / len(same_len)) < 0.80:
            return None
        consensus_chars.append(base)
    return "".join(consensus_chars)


class LocalGapCloser:
    def __init__(self, min_overlap: int = 15, verbose: bool = True):
        self.min_overlap = max(12, int(min_overlap))
        self.verbose = verbose

    def close_gap_between_contigs(
        self,
        seq1: str,
        seq2: str,
        estimated_gap: float,
        junction_reads: Optional[List[str]] = None,
    ) -> Tuple[str, str, int]:
        """
        闭合 seq1 尾部与 seq2 头部之间的间隙。
        返回: (merged_seq, closing_status, gap_size)
        closing_status: "DOVETAIL_EXACT", "DOVETAIL_FUZZY", "READ_BRIDGED", "PHYSICAL_GAP_N"
        """
        w = min(len(seq1), len(seq2), 400)
        tail1 = seq1[-w:]
        head2 = seq2[:w]
        max_k = min(len(tail1), len(head2))

        # 1. 燕尾精准 0-错配无损重叠检测 (当估计间隙较大时提高最小重叠门槛防止误拼)
        req_exact = self.min_overlap if estimated_gap <= 150.0 else max(self.min_overlap, 35)
        for ovlp in range(max_k, req_exact - 1, -1):
            if tail1[-ovlp:] == head2[:ovlp]:
                merged = seq1 + seq2[ovlp:]
                return merged, "DOVETAIL_EXACT", 0

        # 2. 局部容错微错配重叠检测 (仅在估计间隙不大时允许，<= 4% 容错)
        if estimated_gap <= 80.0:
            req_fuzzy = max(25, self.min_overlap)
            for ovlp in range(max_k, req_fuzzy - 1, -1):
                s1 = tail1[-ovlp:]
                s2 = head2[:ovlp]
                mismatches = sum(1 for a, b in zip(s1, s2) if a != b)
                if mismatches <= 2 and (mismatches / ovlp) <= 0.04:
                    merged = seq1 + seq2[ovlp:]
                    return merged, "DOVETAIL_FUZZY", 0

        # 3. 安全局域读段锚点微补洞 (需要 >= 3 条一致跨越读段)
        if junction_reads:
            bridge = _build_anchor_consensus(tail1, head2, junction_reads, anchor_k=21, min_support=3)
            if bridge is not None:
                merged = seq1 + bridge + seq2
                return merged, "READ_BRIDGED", len(bridge)

        # 4. 无可靠闭合证据时诚实填充物理估计间距 N，严禁零距离硬拼
        gap_len = max(20, int(round(max(20.0, estimated_gap))))
        merged = seq1 + ("N" * gap_len) + seq2
        return merged, "PHYSICAL_GAP_N", gap_len

    def assemble_chain(
        self,
        chain: List[Tuple[str, bool, float]],
        raw_contigs_dict: Dict[str, str],
        junction_reads_map: Optional[Dict[Tuple[str, str], List[str]]] = None,
    ) -> Tuple[str, str, List[Dict]]:
        """
        将一条排定好的 chain 缝合成完整的 Scaffold。
        返回: (scaffold_name, scaffold_seq, junction_audit_info)
        """
        if len(chain) == 1:
            name, is_rc, _ = chain[0]
            seq = raw_contigs_dict[name]
            if is_rc:
                seq = reverse_complement(seq)
            return name, seq, []

        first_name, first_rc, _ = chain[0]
        curr_seq = raw_contigs_dict[first_name]
        if first_rc:
            curr_seq = reverse_complement(curr_seq)
        curr_name = first_name
        junctions: List[Dict] = []

        for i in range(len(chain) - 1):
            c_curr_name, c_curr_rc, est_gap = chain[i]
            nxt_name, nxt_rc, _ = chain[i + 1]

            nxt_seq = raw_contigs_dict[nxt_name]
            if nxt_rc:
                nxt_seq = reverse_complement(nxt_seq)

            j_reads = None
            if junction_reads_map:
                j_reads = junction_reads_map.get((c_curr_name, nxt_name)) or junction_reads_map.get(
                    (nxt_name, c_curr_name)
                )

            merged_seq, status, gap_len = self.close_gap_between_contigs(
                curr_seq, nxt_seq, est_gap, junction_reads=j_reads
            )
            junctions.append({
                "left": c_curr_name,
                "right": nxt_name,
                "left_rc": c_curr_rc,
                "right_rc": nxt_rc,
                "estimated_gap": est_gap,
                "status": status,
                "final_gap": gap_len,
            })

            curr_seq = merged_seq
            curr_name = f"{curr_name}_gapclosed_{nxt_name}"

        return curr_name, curr_seq, junctions
