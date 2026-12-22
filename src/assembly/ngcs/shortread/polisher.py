# -*- coding: utf-8 -*-
# NGCS 离线短读贝叶斯共识抛光器（双链索引 + 1–5 bp 短 Indel 修复 + 多进程加速）
from __future__ import annotations

import bisect
import gzip
import os
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from typing import Any, Dict, List, Optional, Tuple

from src.assembly.ngcs.shortread.parallel_engine import (
    get_default_threads,
    reverse_complement,
    worker_polish_scaffold,
)

# 离线短读抛光器短 Indel 修复默认门槛
_MAX_INDEL_LEN = 5
_INDEL_MIN_DEPTH = 5
_INDEL_MIN_FRAC = 0.70


def _left_normalize_indel(
    ref_seq: str,
    pos: int,
    del_len: int,
    alt_seq: str,
) -> Tuple[int, int, str]:
    """将插入或缺失标准化为最左对齐坐标，避免同聚物/串联重复区内投票分散。"""
    if del_len == 0 and alt_seq:
        ins_len = len(alt_seq)
        while pos > 0 and alt_seq[-1] == ref_seq[pos - 1]:
            alt_seq = alt_seq[-1] + alt_seq[:-1]
            pos -= 1
            if ins_len > 1 and pos == 0:
                break
        return pos, 0, alt_seq
    if del_len > 0 and not alt_seq:
        while pos > 0 and ref_seq[pos + del_len - 1] == ref_seq[pos - 1]:
            pos -= 1
        return pos, del_len, ""
    return pos, del_len, alt_seq


def _extract_pure_indel(
    ref_seq: str,
    ref_sub_start: int,
    ref_sub_end: int,
    read_sub: str,
    delta: int,
) -> Optional[Tuple[int, int, str]]:
    """从双锚点之间的局部子串中剥离公共前后缀，提取纯净的 1–5 bp 插删。"""
    ref_sub = ref_seq[ref_sub_start:ref_sub_end]
    if len(read_sub) - len(ref_sub) != delta:
        return None

    min_len = min(len(ref_sub), len(read_sub))
    lcp = 0
    while lcp < min_len and ref_sub[lcp] == read_sub[lcp]:
        lcp += 1

    ref_rem = len(ref_sub) - lcp
    read_rem = len(read_sub) - lcp
    min_rem = min(ref_rem, read_rem)
    lcs = 0
    while lcs < min_rem and ref_sub[len(ref_sub) - 1 - lcs] == read_sub[len(read_sub) - 1 - lcs]:
        lcs += 1

    ref_mid_len = ref_rem - lcs
    read_mid_start = lcp
    read_mid_end = len(read_sub) - lcs
    read_mid_len = read_mid_end - read_mid_start
    edit_pos = ref_sub_start + lcp

    if delta > 0 and ref_mid_len == 0 and 1 <= read_mid_len <= _MAX_INDEL_LEN:
        alt_seq = read_sub[read_mid_start:read_mid_end]
        if "N" in alt_seq:
            return None
        return _left_normalize_indel(ref_seq, edit_pos, 0, alt_seq)

    if delta < 0 and read_mid_len == 0 and 1 <= ref_mid_len <= _MAX_INDEL_LEN:
        return _left_normalize_indel(ref_seq, edit_pos, ref_mid_len, "")

    return None


def _collect_seed_hits(
    oriented_seq: str,
    k_seed: int,
    kmer_idx: Dict[str, Tuple[int, int]],
) -> List[Tuple[int, int, int]]:
    """扫描读段两端及均匀内部短窗（覆盖步长 5 全部相位），返回 (offset, s_id, ref_pos)。"""
    seq_len = len(oriented_seq)
    if seq_len < k_seed:
        return []
    max_off = seq_len - k_seed

    seen_offsets: set[int] = set()
    hits: List[Tuple[int, int, int]] = []

    def _probe_range(start_off: int, stop_off: int, step: int = 1, stop_after: int = 1) -> None:
        found_here = 0
        for off in range(start_off, stop_off, step):
            if off < 0 or off > max_off or off in seen_offsets:
                continue
            seen_offsets.add(off)
            km = oriented_seq[off : off + k_seed]
            loc = kmer_idx.get(km)
            if loc is not None:
                hits.append((off, loc[0], loc[1]))
                found_here += 1
                if found_here >= stop_after:
                    break

    # 左端窗口：覆盖任意相位
    _probe_range(0, min(15, max_off + 1), 1, stop_after=2)
    # 均匀内部短窗（每 ~25 bp 扫 5 个连续相位，便于分离同一读段上的多个 SNP/Indel）
    if max_off >= 30:
        for center in range(25, max_off - 5, 25):
            _probe_range(center, min(max_off + 1, center + 5), 1, stop_after=1)
    # 右端窗口：反向扫描，确保末端锚定
    _probe_range(max_off, max(-1, max_off - 15), -1, stop_after=2)

    hits.sort(key=lambda item: item[0])
    return hits


def _classify_oriented_read(
    oriented_seq: str,
    k_seed: int,
    kmer_idx: Dict[str, Tuple[int, int]],
    scaffolds: List[Dict[str, Any]],
) -> Optional[Tuple[str, int, int, int, Any]]:
    """
    识别单向读段的最佳锚定结果，支持同一读段携带多个 SNP 与 1–5 bp 短 Indel。
    返回:
      - ("exact", s_id, start_in_ref, anchor_count, None)
      - ("indel", s_id, first_est, last_est, (indels_list, cov_ranges))
    """
    hits = _collect_seed_hits(oriented_seq, k_seed, kmer_idx)
    if not hits:
        return None

    # 选出锚点最多的 scaffold
    hits_by_scf: Dict[int, List[Tuple[int, int]]] = defaultdict(list)
    for off, s_id, ref_pos in hits:
        hits_by_scf[s_id].append((off, ref_pos))

    best_s_id, scf_hits = max(hits_by_scf.items(), key=lambda item: len(item[1]))
    scf_hits.sort(key=lambda pt: pt[0])
    ref_seq = scaffolds[best_s_id]["sequence"]
    ref_len = len(ref_seq)
    seq_len = len(oriented_seq)

    # 按 est_start = ref_pos - off 切分为连续同偏移段
    runs: List[Tuple[int, List[Tuple[int, int]]]] = []
    for off, ref_pos in scf_hits:
        est = ref_pos - off
        if not runs or runs[-1][0] != est:
            runs.append((est, [(off, ref_pos)]))
        else:
            runs[-1][1].append((off, ref_pos))

    # 单一偏移段：等长精确路径
    if len(runs) == 1:
        est_start, pts = runs[0]
        if 0 <= est_start and est_start + seq_len <= ref_len:
            return ("exact", best_s_id, est_start, len(pts), None)
        return None

    # 多偏移段：分离出所有间距差为 delta in [-5, 5] \ {0} 的纯净短 Indel 与同偏移精确覆盖段
    indels: List[Tuple[int, int, str]] = []
    cov_ranges: List[Tuple[int, int, int]] = []

    def _append_run_cov(est: int, pts: List[Tuple[int, int]]) -> None:
        r_min = pts[0][0]
        ref_min = pts[0][1]
        r_max_end = pts[-1][0] + k_seed
        if ref_min >= 0 and ref_min + (r_max_end - r_min) <= ref_len:
            # 校验同段内锚点间的错配数，<= 3 个错配视为真实 SNP，否则仅采纳精确锚点
            mismatches = 0
            for idx_r in range(r_min, r_max_end):
                rp = ref_min + (idx_r - r_min)
                if oriented_seq[idx_r] != ref_seq[rp]:
                    mismatches += 1
                    if mismatches > 3:
                        break
            if mismatches <= 3:
                cov_ranges.append((r_min, ref_min, r_max_end))
                return
        for off_p, ref_p in pts:
            if 0 <= ref_p and ref_p + k_seed <= ref_len:
                cov_ranges.append((off_p, ref_p, off_p + k_seed))

    for est, pts in runs:
        _append_run_cov(est, pts)

    # 相邻段之间检查短 Indel
    for idx in range(len(runs) - 1):
        left_est, left_pts = runs[idx]
        right_est, right_pts = runs[idx + 1]
        delta = left_est - right_est
        if delta == 0 or abs(delta) > _MAX_INDEL_LEN:
            continue
        left_pt = left_pts[-1]
        right_pt = right_pts[0]
        r_sub_start = left_pt[0] + k_seed
        r_sub_end = right_pt[0]
        ref_sub_start = left_pt[1] + k_seed
        ref_sub_end = right_pt[1]
        if r_sub_start > r_sub_end or ref_sub_start > ref_sub_end:
            # 尝试在左段和右段间收缩，允许相邻紧贴
            continue
        if ref_sub_start < 0 or ref_sub_end > ref_len:
            continue
        extracted = _extract_pure_indel(
            ref_seq, ref_sub_start, ref_sub_end, oriented_seq[r_sub_start:r_sub_end], delta
        )
        if extracted is not None:
            indels.append(extracted)

    if indels:
        return ("indel", best_s_id, runs[0][0], runs[-1][0], (indels, cov_ranges))

    # 无合法短 Indel 时退回锚点最多的单一偏移段（若有唯一优势且越界安全）
    best_est, best_pts = max(runs, key=lambda r: len(r[1]))
    tied = sum(1 for r in runs if len(r[1]) == len(best_pts))
    if tied == 1 and 0 <= best_est and best_est + seq_len <= ref_len:
        return ("exact", best_s_id, best_est, len(best_pts), None)
    return None


def _add_qual_weighted_bases(
    base_matrix: List[Dict[str, float]],
    seq: str,
    qual: str,
    seq_start: int,
    ref_start: int,
    seq_end: int,
) -> None:
    """将读段切片 [seq_start, seq_end) 的质量加权碱基计入参考矩阵。"""
    q_len = len(qual)
    for r_i in range(seq_start, seq_end):
        base = seq[r_i]
        if base not in "ACGT":
            continue
        q_char = qual[r_i] if r_i < q_len else "?"
        q_val = ord(q_char) - 33
        prob_correct = 1.0 - (10.0 ** (-max(10, min(40, q_val)) / 10.0))
        base_matrix[ref_start + (r_i - seq_start)][base] += prob_correct


def _accumulate_read_likelihoods(
    seq: str,
    qual: str,
    k_seed: int,
    kmer_idx: Dict[str, Tuple[int, int]],
    scaffolds: List[Dict],
    base_matrices: List[List[Dict[str, float]]],
    indel_votes: Optional[List[Dict[Tuple[int, int, str], int]]] = None,
    indel_del_depth: Optional[List[Dict[int, float]]] = None,
) -> None:
    """双链（正链 + 反向互补）定位读段，累加碱基似然及可选的 1–5 bp 短 Indel 投票。"""
    seq_up = seq.upper()
    if len(seq_up) < k_seed:
        return

    fwd_res = _classify_oriented_read(seq_up, k_seed, kmer_idx, scaffolds)
    rc_seq = reverse_complement(seq_up)
    rc_qual = qual[::-1] if qual else ""
    rc_res = _classify_oriented_read(rc_seq, k_seed, kmer_idx, scaffolds)

    chosen: Optional[Tuple[str, str, Tuple[str, int, int, int, Any]]] = None
    if fwd_res is not None and rc_res is None:
        chosen = (seq_up, qual, fwd_res)
    elif rc_res is not None and fwd_res is None:
        chosen = (rc_seq, rc_qual, rc_res)
    elif fwd_res is not None and rc_res is not None:
        fwd_score = (2 if fwd_res[0] == "indel" else 1, fwd_res[3])
        rc_score = (2 if rc_res[0] == "indel" else 1, rc_res[3])
        if fwd_score > rc_score:
            chosen = (seq_up, qual, fwd_res)
        elif rc_score > fwd_score:
            chosen = (rc_seq, rc_qual, rc_res)
        else:
            # 双链完全同分但结果不同（回文/重复），保守跳过
            return

    if chosen is None:
        return

    ori_seq, ori_qual, res = chosen
    kind = res[0]
    s_id = res[1]

    if kind == "exact":
        start_in_ref = res[2]
        _add_qual_weighted_bases(base_matrices[s_id], ori_seq, ori_qual, 0, start_in_ref, len(ori_seq))
        return

    if kind == "indel":
        indels_list, cov_ranges = res[4]
        for r_s, ref_s, r_e in cov_ranges:
            _add_qual_weighted_bases(base_matrices[s_id], ori_seq, ori_qual, r_s, ref_s, r_e)
        for edit_pos, del_len, alt_seq in indels_list:
            if indel_votes is not None:
                indel_votes[s_id][(edit_pos, del_len, alt_seq)] += 1
            if indel_del_depth is not None and del_len > 0:
                for dp in range(edit_pos, edit_pos + del_len):
                    indel_del_depth[s_id][dp] += 1.0


def _select_and_apply_indels(
    seq: str,
    base_matrix: List[Dict[str, float]],
    votes: Dict[Tuple[int, int, str], int],
    del_depth_map: Dict[int, float],
    min_depth: int = _INDEL_MIN_DEPTH,
    min_frac: float = _INDEL_MIN_FRAC,
) -> Tuple[str, int]:
    """筛选满足多数共识门槛且不重叠的 1–5 bp Indel 并一次性重建序列。"""
    if not votes:
        return seq, 0

    seq_len = len(seq)
    pos_vote_sum: Dict[int, int] = defaultdict(int)
    for (edit_pos, del_len, _alt), cnt in votes.items():
        if del_len == 0:
            pos_vote_sum[edit_pos] += cnt
        else:
            for dp in range(edit_pos, min(seq_len, edit_pos + del_len)):
                pos_vote_sum[dp] += cnt

    candidates: List[Tuple[float, int, int, int, str]] = []
    for (edit_pos, del_len, alt_seq), cnt in votes.items():
        if edit_pos < 0 or edit_pos > seq_len:
            continue
        if del_len == 0:
            left_cov = sum(base_matrix[edit_pos - 1].values()) if edit_pos > 0 else 0.0
            right_cov = sum(base_matrix[edit_pos].values()) if edit_pos < seq_len else 0.0
            base_cov = min(left_cov, right_cov) if (edit_pos > 0 and edit_pos < seq_len) else max(left_cov, right_cov)
            # 插入读段两端锚点均覆盖到相邻参考位点，若锚点跨过插入点则补充当前计数
            denom = max(base_cov, float(pos_vote_sum[edit_pos]))
        else:
            end_pos = edit_pos + del_len
            if end_pos > seq_len:
                continue
            ref_cov = sum(sum(base_matrix[p].values()) for p in range(edit_pos, end_pos)) / float(del_len)
            d_cov = sum(del_depth_map.get(p, 0.0) for p in range(edit_pos, end_pos)) / float(del_len)
            denom = ref_cov + d_cov

        if denom < min_depth:
            continue
        frac = float(cnt) / denom
        if frac >= min_frac and float(cnt) > (denom - float(cnt)):
            candidates.append((frac, cnt, edit_pos, edit_pos + del_len, alt_seq))

    if not candidates:
        return seq, 0

    candidates.sort(key=lambda item: (-item[0], -item[1], item[2]))
    selected_starts: List[int] = []
    selected_ends: List[int] = []
    selected_edits: List[Tuple[int, int, str]] = []

    for _frac, _cnt, start, end, alt_seq in candidates:
        conflict = False
        idx = bisect.bisect_left(selected_starts, start)
        for check_idx in (idx - 1, idx):
            if 0 <= check_idx < len(selected_starts):
                s2 = selected_starts[check_idx]
                e2 = selected_ends[check_idx]
                if start == end:
                    if s2 <= start <= e2:
                        conflict = True
                        break
                elif s2 == e2:
                    if start <= s2 <= end:
                        conflict = True
                        break
                elif start < e2 and s2 < end:
                    conflict = True
                    break
        if conflict:
            continue
        selected_starts.insert(idx, start)
        selected_ends.insert(idx, end)
        selected_edits.insert(idx, (start, end, alt_seq))

    if not selected_edits:
        return seq, 0

    out_chunks: List[str] = []
    cursor = 0
    for start, end, alt_seq in selected_edits:
        out_chunks.append(seq[cursor:start])
        out_chunks.append(alt_seq)
        cursor = end
    out_chunks.append(seq[cursor:])
    return "".join(out_chunks), len(selected_edits)


class BayesianConsensusPolisher:
    """
    基于正反双链种子索引与质量加权贝叶斯最大后验（MAP）共识的短读抛光器，
    支持 SNP 与 1–5 bp 短 Indel 修订及多进程并行加速。
    """

    def __init__(
        self,
        k_seed: int = 25,
        min_depth: int = 3,
        threads: Optional[int] = None,
        pool: Optional[Any] = None,
    ):
        self.k_seed = k_seed
        self.min_depth = min_depth
        self.threads = threads if threads is not None else get_default_threads()
        self.pool = pool
        self.last_polish_stats: Dict[str, int] = {
            "snps_fixed": 0,
            "indels_fixed": 0,
        }

    def _build_kmer_seed_index(self, scaffolds: List[Dict]) -> Dict[str, Tuple[int, int]]:
        kmer_idx: Dict[str, Tuple[int, int]] = {}
        for s_id, s in enumerate(scaffolds):
            seq = s["sequence"].upper()
            length = len(seq)
            for i in range(0, length - self.k_seed + 1, 5):
                km = seq[i : i + self.k_seed]
                if "N" in km:
                    continue
                if km not in kmer_idx:
                    kmer_idx[km] = (s_id, i)
        return kmer_idx

    def polish_scaffolds(
        self,
        scaffolds: List[Dict],
        fq1_path: str,
        fq2_path: Optional[str],
        max_reads: Optional[int] = 1000000,
    ) -> List[Dict]:
        if not scaffolds:
            self.last_polish_stats = {"snps_fixed": 0, "indels_fixed": 0}
            return []

        norm_scaffolds: List[Dict[str, Any]] = []
        orig_meta_by_id: Dict[Any, Dict[str, Any]] = {}
        for idx, s in enumerate(scaffolds):
            sid = s.get("id", s.get("name", f"scaffold_{idx + 1}"))
            item = dict(s)
            item["id"] = sid
            item["sequence"] = s["sequence"].upper()
            item["length"] = len(item["sequence"])
            norm_scaffolds.append(item)
            orig_meta_by_id[sid] = s

        kmer_idx = self._build_kmer_seed_index(norm_scaffolds)
        base_matrices: List[List[Dict[str, float]]] = [
            [defaultdict(float) for _ in range(len(s["sequence"]))] for s in norm_scaffolds
        ]
        indel_votes: List[Dict[Tuple[int, int, str], int]] = [
            defaultdict(int) for _ in norm_scaffolds
        ]
        indel_del_depth: List[Dict[int, float]] = [
            defaultdict(float) for _ in norm_scaffolds
        ]

        n_reads = 0
        open_fn1 = gzip.open if fq1_path and fq1_path.endswith(".gz") else open
        open_fn2 = gzip.open if fq2_path and fq2_path.endswith(".gz") else open

        for fq_path, open_fn in ((fq1_path, open_fn1), (fq2_path, open_fn2)):
            if not fq_path or not os.path.exists(fq_path):
                continue
            with open_fn(fq_path, "rt", encoding="utf-8", errors="ignore") as f:
                while True:
                    h = f.readline()
                    if not h:
                        break
                    seq = f.readline().strip()
                    f.readline()
                    qual = f.readline().strip()
                    n_reads += 1
                    _accumulate_read_likelihoods(
                        seq,
                        qual,
                        self.k_seed,
                        kmer_idx,
                        norm_scaffolds,
                        base_matrices,
                        indel_votes=indel_votes,
                        indel_del_depth=indel_del_depth,
                    )
                    if max_reads and n_reads >= max_reads * 2:
                        break

        tasks = [
            (s_id, s, base_matrices[s_id], self.min_depth)
            for s_id, s in enumerate(norm_scaffolds)
        ]

        if len(norm_scaffolds) > 1 and self.threads > 1:
            if self.pool is not None:
                polished_scaffolds = list(self.pool.map(worker_polish_scaffold, tasks))
            else:
                with ProcessPoolExecutor(max_workers=self.threads) as pool:
                    polished_scaffolds = list(pool.map(worker_polish_scaffold, tasks))
        else:
            polished_scaffolds = [worker_polish_scaffold(t) for t in tasks]

        # 按 scaffold id 对齐应用 1–5 bp Indel 修复并统计修订数量
        by_id_idx = {s["id"]: idx for idx, s in enumerate(norm_scaffolds)}
        snps_fixed = 0
        indels_fixed = 0
        final_scaffolds: List[Dict[str, Any]] = []
        indel_depth_gate = max(_INDEL_MIN_DEPTH, self.min_depth)

        for pol in polished_scaffolds:
            sid = pol["id"]
            s_idx = by_id_idx[sid]
            orig_seq = norm_scaffolds[s_idx]["sequence"]
            snp_seq = pol["sequence"]
            snps_fixed += sum(1 for a, b in zip(orig_seq, snp_seq) if a != b)

            final_seq, n_indels = _select_and_apply_indels(
                snp_seq,
                base_matrices[s_idx],
                indel_votes[s_idx],
                indel_del_depth[s_idx],
                min_depth=indel_depth_gate,
                min_frac=_INDEL_MIN_FRAC,
            )
            indels_fixed += n_indels

            merged = dict(orig_meta_by_id.get(sid, {}))
            merged.update(pol)
            merged["sequence"] = final_seq
            merged["length"] = len(final_seq)
            final_scaffolds.append(merged)

        self.last_polish_stats = {
            "snps_fixed": snps_fixed,
            "indels_fixed": indels_fixed,
        }
        return sorted(final_scaffolds, key=lambda x: x["length"], reverse=True)
