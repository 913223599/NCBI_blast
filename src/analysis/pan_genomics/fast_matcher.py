# -*- coding: utf-8 -*-
"""
fast_matcher.py - 氨基酸序列相似度比对与 K-mer 剪枝模块
基于整型编码 K-mer 集合过滤、长度剪枝与 C 扩展 PairwiseAligner 对齐。
"""
from typing import Set, Optional, Dict
import functools
import threading
from Bio.Align import PairwiseAligner

# 标准 20 种氨基酸整型映射表 (0 ~ 20)
_AA_MAP: Dict[str, int] = {
    'A': 0, 'C': 1, 'D': 2, 'E': 3, 'F': 4,
    'G': 5, 'H': 6, 'I': 7, 'K': 8, 'L': 9,
    'M': 10, 'N': 11, 'P': 12, 'Q': 13, 'R': 14,
    'S': 15, 'T': 16, 'V': 17, 'W': 18, 'Y': 19,
    'X': 20, '*': 20, 'U': 20
}

# 线程局部存储，各工作线程独立复用 PairwiseAligner 实例（免加锁）
_THREAD_LOCAL = threading.local()


def get_thread_aligner() -> PairwiseAligner:
    """获取当前线程绑定的 PairwiseAligner 单例实例"""
    if not hasattr(_THREAD_LOCAL, "aligner"):
        aligner = PairwiseAligner()
        aligner.mode = 'global'
        aligner.match_score = 1.0
        aligner.mismatch_score = 0.0
        aligner.open_gap_score = -1.0
        aligner.extend_gap_score = -0.5
        _THREAD_LOCAL.aligner = aligner
    return _THREAD_LOCAL.aligner


def get_kmers(seq: str, k: int = 3) -> Set[int]:
    """
    生成序列的整型编码 k-mer 集合 (0 ~ 8000)
    采用整数运算替代字符串切片，减少内存分配与 GC 开销
    """
    if not seq or len(seq) < k:
        return set()

    upper_seq = seq.upper()
    kmers: Set[int] = set()
    val = 0
    # 预填充前 k-1 个字符
    for i in range(k - 1):
        c_code = _AA_MAP.get(upper_seq[i], 20)
        val = val * 21 + c_code

    mod = 21 ** (k - 1)
    for i in range(k - 1, len(upper_seq)):
        c_code = _AA_MAP.get(upper_seq[i], 20)
        val = (val % mod) * 21 + c_code
        kmers.add(val)

    return kmers


@functools.lru_cache(maxsize=32768)
def _cached_align_identity(seq1: str, seq2: str) -> float:
    """
    带 LRU 记忆化缓存的 C 扩展全局对齐精确一致性 (0.0 ~ 1.0)。

    通过 PairwiseAligner.align(seq1, seq2)[0] 的对齐坐标块统计真实匹配残基数
    `identities / max(len(seq1), len(seq2))`，避免 gap open/extend 罚分把带连续插入缺失
    （如尾丝结构域长短差异）的真实同源蛋白相似度人为压低。
    """
    aligner = get_thread_aligner()
    max_len = max(len(seq1), len(seq2))
    if max_len == 0:
        return 0.0
    try:
        alignment = next(iter(aligner.align(seq1, seq2)), None)
        if alignment is None:
            return 0.0
        identities = 0
        blocks_a, blocks_b = alignment.aligned
        for (a_start, a_end), (b_start, b_end) in zip(blocks_a, blocks_b):
            seg_a = seq1[a_start:a_end]
            seg_b = seq2[b_start:b_end]
            identities += sum(1 for ca, cb in zip(seg_a, seg_b) if ca == cb)
        return max(0.0, min(1.0, identities / max_len))
    except Exception:
        min_l = min(len(seq1), len(seq2))
        matches = sum(1 for a, b in zip(seq1[:min_l], seq2[:min_l]) if a == b)
        return max(0.0, min(1.0, matches / max_len))


def fast_seq_identity(
    seq1: str,
    seq2: str,
    ident_thresh: float = 0.5,
    cov_thresh: float = 0.5,
    kmers1: Optional[Set[int]] = None,
    kmers2: Optional[Set[int]] = None
) -> float:
    """
    计算两条氨基酸序列的一致性 (0.0 ~ 1.0)
    具备 4 级提前退出与剪枝优化：
    1. 长度覆盖度硬剪枝 (O(1))
    2. 3-mer Jaccard 理论下限剪枝 (整型位集合操作)
    3. 同长序列向量化直接比对
    4. C-扩展 PairwiseAligner 全局比对 + 线程局部实例复用
    """
    if not seq1 or not seq2:
        return 0.0

    if seq1 == seq2:
        return 1.0

    len1 = len(seq1)
    len2 = len(seq2)
    min_len = min(len1, len2)
    max_len = max(len1, len2)

    # 1. 长度覆盖度剪枝
    if min_len / max_len < cov_thresh:
        return 0.0

    # 2. K-mer (3-mer) 共有度理论下限剪枝
    if kmers1 is None:
        kmers1 = get_kmers(seq1, 3)
    if kmers2 is None:
        kmers2 = get_kmers(seq2, 3)

    if kmers1 and kmers2:
        intersection_cnt = len(kmers1 & kmers2)
        min_kmers = min(len(kmers1), len(kmers2))
        if min_kmers > 0:
            kmer_ratio = intersection_cnt / min_kmers
            # 理论 3-mer 共有期望约 p^3（如 p=0.5 时为 0.125），取 0.5*p^3 作为保守剪枝下界防误杀
            kmer_cutoff = max(0.02, (ident_thresh ** 3) * 0.5)
            if kmer_ratio < kmer_cutoff:
                return 0.0

    # 3. 等长无移位快速通过捷径（仅做早通过，不做早淘汰，避免 N/C 端 1aa 移位被误杀）
    if len1 == len2:
        matches = sum(1 for a, b in zip(seq1, seq2) if a == b)
        ratio = matches / len1
        if ratio >= max(0.9, ident_thresh):
            return ratio

    if max_len <= 15:
        matches = sum(1 for a, b in zip(seq1, seq2) if a == b)
        ratio = matches / max_len
        return ratio if ratio >= ident_thresh else 0.0

    # 4. 使用 C 扩展 PairwiseAligner 计算无 gap 罚分失真的精确序列一致性
    identity = _cached_align_identity(seq1, seq2)
    return identity if identity >= ident_thresh else 0.0
