# -*- coding: utf-8 -*-
"""
NGCS Nanopore Adapter & Chimera Trimming Engine.
专用于 Oxford Nanopore / 三代单分子长读长测序数据的适配子检测与末端精准修剪模块，
消除接头污染导致的重叠图假阳性分支与过早截断。
"""
from __future__ import annotations

from typing import FrozenSet, List, Optional, Tuple

from src.assembly.ngcs.utils.edlib_compat import edlib

# Oxford Nanopore 官方核心接头、文库引物与捕获接头集合
ONT_CORE_ADAPTERS = [
    # 1. ONT SQK-LSK109 / LSK110 / LSK114 标准核心接头
    ("ONT_LSK_Core_Fwd", "AATGTACTTCGTTCAGTTACGTATTGCT"),
    ("ONT_LSK_Core_Rev", "AGCAATACGTAACTGAACGAAGTACATT"),
    ("ONT_LSK_Short_Fwd", "ACTTCGTTCAGTTACGTATTGCT"),
    ("ONT_LSK_Short_Rev", "AGCAATACGTAACTGAACGAAGT"),
    # 2. ONT SQK-RAD004 / Rapid Barcoding 系列
    ("ONT_Rapid_Fwd", "TTTTTTTTTTCCTGTACTTCGTTCAGTTACGTATTGCT"),
    ("ONT_Rapid_Rev", "AGCAATACGTAACTGAACGAAGTACAGGAAAAAAAAAA"),
    # 3. ONT PCR / cDNA 转录组测序引物 (SQK-PCS108 / PBK004)
    ("ONT_cDNA_Primer_Fwd", "TTTCTGTTGGTGCTGATATTGCG"),
    ("ONT_cDNA_Primer_Rev", "CGCAATATCAGCACCAACAGAAA"),
    ("ONT_PBK_Primer_Fwd", "ACTTGCCTGTCGCTCTATCTTC"),
    ("ONT_PBK_Primer_Rev", "GAAGATAGAGCGACAGGCAAGT"),
]


class ONTAdapterTrimmer:
    """
    高通量长读长测序接头检测与修剪器。
    采用 8-mer 种子预筛 + Myers 动态规划对读段 5' 与 3' 端进行快速容错扫描与剥离。
    """

    _SEED_K = 8

    def __init__(self, max_error_rate: float = 0.20, scan_window: int = 150):
        self.scan_window = scan_window
        self.max_error_rate = max_error_rate
        # 预计算每个接头的最大允许编辑距离与 8-mer 种子集合
        self.head_adapters: List[Tuple[str, str, int, FrozenSet[str]]] = []
        self.tail_adapters: List[Tuple[str, str, int, FrozenSet[str]]] = []
        head_union: set[str] = set()
        tail_union: set[str] = set()
        k = self._SEED_K

        for name, ad in ONT_CORE_ADAPTERS:
            ad_u = ad.upper()
            max_ed = max(2, int(len(ad_u) * self.max_error_rate))
            seeds = frozenset(ad_u[i : i + k] for i in range(0, len(ad_u) - k + 1))
            if "Rev" in name:
                self.tail_adapters.append((name, ad_u, max_ed, seeds))
                tail_union.update(seeds)
            else:
                self.head_adapters.append((name, ad_u, max_ed, seeds))
                head_union.update(seeds)

        self._head_seed_union = frozenset(head_union)
        self._tail_seed_union = frozenset(tail_union)

    def _window_has_seed(self, sub: str, seed_union: FrozenSet[str]) -> bool:
        k = self._SEED_K
        if len(sub) < k:
            return False
        return any(sub[i : i + k] in seed_union for i in range(0, len(sub) - k + 1))

    def _find_best_cut(
        self,
        sub: str,
        adapters: List[Tuple[str, str, int, FrozenSet[str]]],
        seed_union: FrozenSet[str],
        *,
        is_head: bool,
    ) -> int:
        if not self._window_has_seed(sub, seed_union):
            return -1
        k = self._SEED_K
        sub_kmers = {sub[i : i + k] for i in range(0, len(sub) - k + 1)}
        best_pos = -1
        for _, ad, max_ed, ad_seeds in adapters:
            if sub_kmers.isdisjoint(ad_seeds):
                continue
            aln = edlib.align(ad, sub, mode="HW", task="locations", k=max_ed)
            ed_val = aln.get("editDistance", -1)
            locs = aln.get("locations")
            if ed_val == -1 or not isinstance(locs, list):
                continue
            for item in locs:
                if not (isinstance(item, (tuple, list)) and len(item) >= 2):
                    continue
                if is_head:
                    end_pos = int(item[1])
                    if end_pos > best_pos:
                        best_pos = end_pos
                else:
                    start_pos = int(item[0])
                    if best_pos == -1 or start_pos < best_pos:
                        best_pos = start_pos
        return best_pos

    def trim_read(self, seq: str, min_len: int = 500) -> Optional[Tuple[str, bool]]:
        """
        修剪单条长读长的 5' 和 3' 接头。
        返回: (修剪后的序列, 是否发生了修剪)，若修剪后长度小于 min_len 则返回 None。
        """
        if not seq or len(seq) < min_len:
            return None

        trimmed = False
        s = seq

        # 1. 扫描 5' 头部 (前 scan_window 碱基)
        w_head = min(self.scan_window, len(s))
        best_head_end = self._find_best_cut(
            s[:w_head],
            self.head_adapters,
            self._head_seed_union,
            is_head=True,
        )
        if best_head_end != -1:
            s = s[best_head_end + 1 :]
            trimmed = True

        # 2. 扫描 3' 尾部 (后 scan_window 碱基)
        if len(s) < min_len:
            return None

        w_tail = min(self.scan_window, len(s))
        best_tail_start = self._find_best_cut(
            s[-w_tail:],
            self.tail_adapters,
            self._tail_seed_union,
            is_head=False,
        )
        if best_tail_start != -1:
            cut_idx = len(s) - w_tail + best_tail_start
            s = s[:cut_idx]
            trimmed = True

        if len(s) < min_len:
            return None

        return s, trimmed
