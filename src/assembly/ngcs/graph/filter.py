# -*- coding: utf-8 -*-
# NGCS Graph Module: Read Sequence Pre-filter & DUST/Entropy Cleaning

import collections
import math
from typing import List, Optional, Tuple


def calculate_shannon_entropy(seq: str) -> float:
    """
    Calculates nucleotide Shannon entropy (max ~2.0 for balanced ACGT).
    """
    if not seq:
        return 0.0
    counts = collections.Counter(seq.upper())
    total = len(seq)
    return -sum((cnt / total) * math.log2(cnt / total) for cnt in counts.values() if cnt > 0)


def find_max_homopolymer(seq: str) -> int:
    """
    Finds the maximum length of consecutive identical nucleotides.
    """
    if not seq:
        return 0
    max_run = 1
    current_run = 1
    for i in range(1, len(seq)):
        if seq[i] == seq[i - 1]:
            current_run += 1
            if current_run > max_run:
                max_run = current_run
        else:
            current_run = 1
    return max_run


def find_max_dinucleotide_repeat(seq: str) -> int:
    """
    Finds the maximum number of consecutive 2-mer tandem repeats (e.g. GTGTGT...).
    Scans both even (phase=0) and odd (phase=1) offsets so odd-phase repeats are never missed.
    """
    n = len(seq)
    if n < 4:
        return 0
    max_rep = 1
    for phase in (0, 1):
        current_rep = 1
        for i in range(phase + 2, n - 1, 2):
            if seq[i : i + 2] == seq[i - 2 : i]:
                current_rep += 1
                if current_rep > max_rep:
                    max_rep = current_rep
            else:
                current_rep = 1
    return max_rep


def _merged_span_length(intervals: List[Tuple[int, int]]) -> int:
    if not intervals:
        return 0
    intervals.sort()
    cur_s, cur_e = intervals[0]
    total = 0
    for st, en in intervals[1:]:
        if st <= cur_e:
            if en > cur_e:
                cur_e = en
        else:
            total += cur_e - cur_s
            cur_s, cur_e = st, en
    total += cur_e - cur_s
    return total


def _low_complexity_run_fraction(
    seq: str,
    min_homo_len: int = 12,
    min_dinuc_reps: int = 8,
) -> float:
    """计算读段中落在长单聚物（>=min_homo_len bp）或双相位长二聚物（>=min_dinuc_reps 次）中的总碱基占比。"""
    n = len(seq)
    if n == 0:
        return 0.0
    intervals: List[Tuple[int, int]] = []

    run_start = 0
    for i in range(1, n):
        if seq[i] != seq[run_start]:
            if i - run_start >= min_homo_len:
                intervals.append((run_start, i))
            run_start = i
    if n - run_start >= min_homo_len:
        intervals.append((run_start, n))

    if n >= 2 * min_dinuc_reps:
        for phase in (0, 1):
            rep_start = phase
            rep_cnt = 1
            for i in range(phase + 2, n - 1, 2):
                if seq[i : i + 2] == seq[i - 2 : i]:
                    rep_cnt += 1
                else:
                    if rep_cnt >= min_dinuc_reps:
                        intervals.append((rep_start, i))
                    rep_start = i
                    rep_cnt = 1
            if rep_cnt >= min_dinuc_reps:
                end_pos = rep_start + 2 * rep_cnt
                intervals.append((rep_start, min(n, end_pos)))

    return _merged_span_length(intervals) / float(n)


def clean_read_sequence_with_reason(
    seq: Optional[str],
    min_len: int = 500,
    max_homopolymer: int = 30,
    max_dinuc_repeat: int = 25,
    min_entropy: float = 1.20,
    max_low_complexity_ratio: float = 0.50,
) -> Tuple[Optional[str], str]:
    """
    面向长读长测序数据的低复杂度/堵孔伪信号过滤（返回 (cleaned_seq, reason)）。
    仅丢弃低复杂度占比过高、熵过低或本身极短（<200 bp）且被单/二聚物主导的垃圾读段，
    不再因 10 kb 正常长读中夹带一处局部单聚物/二聚物而整条连坐丢弃。
    """
    if not seq:
        return None, "empty"
    s = seq.strip().upper()
    n = len(s)
    if n < min_len:
        return None, "too_short"

    # 1. 过滤极端低香农熵读段
    if calculate_shannon_entropy(s) < min_entropy:
        return None, "low_entropy"

    # 2. 短读段（<200 bp）若出现超长单/二聚物直接丢弃；长读段改按全局占比判定
    max_hp = find_max_homopolymer(s)
    max_di = find_max_dinucleotide_repeat(s)
    if n < 200:
        if max_hp > max_homopolymer:
            return None, "short_homopolymer"
        if max_di > max_dinuc_repeat:
            return None, "short_dinuc_repeat"
    else:
        if max_hp > max_homopolymer and (max_hp / float(n)) >= 0.30:
            return None, "dominant_homopolymer"
        if max_di > max_dinuc_repeat and ((2 * max_di) / float(n)) >= 0.35:
            return None, "dominant_dinuc_repeat"

    # 3. 过滤全局单/二聚物低复杂度占比过高的堵孔/滑移伪读段
    if (max_hp >= 12 or max_di >= 8) and _low_complexity_run_fraction(s) > max_low_complexity_ratio:
        return None, "low_complexity_ratio"

    return s, ""


def clean_read_sequence(
    seq: Optional[str],
    min_len: int = 500,
    max_homopolymer: int = 30,
    max_dinuc_repeat: int = 25,
    min_entropy: float = 1.20,
    max_low_complexity_ratio: float = 0.50,
) -> Optional[str]:
    """
    High-performance read cleaner for long-read sequencing data.
    Keeps the Optional[str] return contract used by pipeline.py.
    """
    cleaned, _reason = clean_read_sequence_with_reason(
        seq,
        min_len=min_len,
        max_homopolymer=max_homopolymer,
        max_dinuc_repeat=max_dinuc_repeat,
        min_entropy=min_entropy,
        max_low_complexity_ratio=max_low_complexity_ratio,
    )
    return cleaned
