# -*- coding: utf-8 -*-
# NGCS Graph Module: Read Sequence Pre-filter & DUST/Entropy Cleaning

import collections
import math


def calculate_shannon_entropy(seq):
    """
    Calculates nucleotide Shannon entropy (max ~2.0 for balanced ACGT).
    """
    if not seq:
        return 0.0
    counts = collections.Counter(seq.upper())
    total = len(seq)
    return -sum((cnt / total) * math.log2(cnt / total) for cnt in counts.values() if cnt > 0)


def find_max_homopolymer(seq):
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


def find_max_dinucleotide_repeat(seq):
    """
    Finds the maximum number of consecutive 2-mer tandem repeats (e.g. GTGTGT...).
    """
    if len(seq) < 4:
        return 0
    max_rep = 1
    current_rep = 1
    for i in range(2, len(seq) - 1, 2):
        if seq[i : i + 2] == seq[i - 2 : i]:
            current_rep += 1
            if current_rep > max_rep:
                max_rep = current_rep
        else:
            current_rep = 1
    return max_rep


def clean_read_sequence(seq, min_len=500, max_homopolymer=30, max_dinuc_repeat=25, min_entropy=1.20):
    """
    High-performance read cleaner for long-read sequencing data.
    Filters out Nanopore pore blockage artifacts, voltage slip repeats, and low-complexity noise.
    """
    if not seq:
        return None
    s = seq.strip().upper()
    if len(s) < min_len:
        return None

    # 1. 过滤超长单聚物 (Poly-N 堵孔伪信号)
    if find_max_homopolymer(s) > max_homopolymer:
        return None

    # 2. 过滤超长微卫星简单串联重复 ((AG)n, (CT)n 电压滑移伪信号)
    if find_max_dinucleotide_repeat(s) > max_dinuc_repeat:
        return None

    # 3. 过滤极端低香农熵读段
    if calculate_shannon_entropy(s) < min_entropy:
        return None

    return s
