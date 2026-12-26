# -*- coding: utf-8 -*-
"""
Polypolish 风格防嵌合短读抛光器（Wave 5D-2）。

核心机制：
1. 在线主路径（minimap2 可用）：
   - 调用 minimap2 -a -x sr --secondary=yes -N <max_secondary> -t <threads>；
   - 双端模式下执行 FR 插入片段方向与距离（<= 1500 bp）过滤，剔除嵌合/异常配对；
   - 对过滤后仍多映射的读段执行 1 / n_valid_hits 等权投票分摊，避免重复区交叉污染；
   - 过滤读段两端各 3 bp 及 Q < 15 低质碱基，流式按读段名聚合 flush，稀疏累计错配与 1–15 bp 短 Indel；
   - 仅当加权深度 >= min_depth、变异占比 >= min_alt_frac 且严格高于参考权重时应用非重叠编辑。
2. 离线降级路径（minimap2 不可用或无有效 sr_r1）：
   - 自动延迟导入并调用升级后的 BayesianConsensusPolisher，保证零异常降级。
"""
from __future__ import annotations

import bisect
import json
import logging
import os
import re
import subprocess
import time
from array import array
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from src.assembly.ngcs.runtime import (
    build_native_engine_cmd,
    copy_from_wsl,
    make_task_temp_dir,
    popen_process,
    read_text_from_wsl,
    remove_task_temp_dir,
    resolve_tool_runner,
    to_exec_path,
    write_text_to_wsl,
)
from src.assembly.ngcs.utils.edlib_compat import edlib

logger = logging.getLogger("Assembly.NGCS.ShortRead.PolypolishLite")

_CIGAR_RE = re.compile(r"(\d+)([MIDNSHP=X])")
_NON_ACGT_RE = re.compile(r"[^ACGT]")
_DEFAULT_MAX_INSERT = 1500
_MAX_SAMPLE_INSERT = 20000
_MAX_AUTO_INSERT = 25000
_AUTO_INSERT_MAX_GROUPS = 2000
_AUTO_INSERT_TARGET_SAMPLES = 200
_AUTO_INSERT_MIN_SAMPLES = 20
_FR_OVERLAP_TOLERANCE = 10
_END_TRIM_BP = 3
_MIN_BASE_QUAL = 15
_MIN_BASE_QUAL_CHR = chr(_MIN_BASE_QUAL + 33)
_MAX_INDEL_LEN = 15
_WSL_COPY_FASTQ_LIMIT_BYTES = 1_000_000_000
_VALID_BASES = frozenset("ACGT")


@dataclass(slots=True)
class _SamHit:
    """单条有效 SAM 比对记录（仅保留当前读段对，随读段名切换即时释放）。"""

    rname: str
    pos: int
    ref_end: int
    is_rev: bool
    is_read1: bool
    cigar: str
    seq: str
    qual: str
    nm: Optional[int] = None
    ops: Optional[Tuple[Tuple[int, str], ...]] = None
    has_indel: bool = False


def _is_isolated_n_py(seq: str, pos: int) -> bool:
    """仅当参考 pos 处为长度 <= 2 bp 的孤立 N 时返回 True，严禁篡改长段科学缺口。"""
    n = len(seq)
    if pos < 0 or pos >= n or seq[pos] != "N":
        return False
    run = 1
    l_idx = pos - 1
    while l_idx >= 0 and seq[l_idx] == "N" and run <= 2:
        run += 1
        l_idx -= 1
    r_idx = pos + 1
    while r_idx < n and seq[r_idx] == "N" and run <= 2:
        run += 1
        r_idx += 1
    return run <= 2


class _ScaffoldPileup:
    """单条 scaffold 的内存紧凑稀疏统计器（array('f') 深度 + delta==0 原生支撑 + 稀疏变异字典）。"""

    __slots__ = (
        "ref_seq",
        "length",
        "has_non_acgt",
        "eff_depth",
        "_depth_diff",
        "best_ref_fwd",
        "best_ref_rev",
        "_best_ref_fwd_diff",
        "_best_ref_rev_diff",
        "del_cov",
        "_del_cov_diff",
        "snp_votes",
        "snp_best_cnt",
        "indel_votes",
        "indel_best_cnt",
    )

    def __init__(self, ref_seq: str) -> None:
        self.ref_seq = ref_seq.upper()
        self.length = len(self.ref_seq)
        self.has_non_acgt = bool(_NON_ACGT_RE.search(self.ref_seq))
        self.eff_depth = array("f", [0.0]) * self.length
        self._depth_diff: Optional[array[float]] = None
        self.best_ref_fwd = array("i", [0]) * self.length
        self.best_ref_rev = array("i", [0]) * self.length
        self._best_ref_fwd_diff: Optional[array[int]] = None
        self._best_ref_rev_diff: Optional[array[int]] = None
        self.del_cov = array("f", [0.0]) * self.length
        self._del_cov_diff: Optional[array[float]] = None
        self.snp_votes: Dict[int, Dict[str, float]] = {}
        self.snp_best_cnt: Dict[Tuple[int, str], int] = defaultdict(int)
        self.indel_votes: Dict[Tuple[int, int, str], float] = defaultdict(float)
        self.indel_best_cnt: Dict[Tuple[int, int, str], int] = defaultdict(int)

    def begin_diff(self) -> None:
        """启用 O(1) 区间差分覆盖度累加，需配合 finalize_depth() 归并。"""
        if self._depth_diff is None:
            self._depth_diff = array("f", [0.0]) * (self.length + 1)
        if self._best_ref_fwd_diff is None:
            self._best_ref_fwd_diff = array("i", [0]) * (self.length + 1)
        if self._best_ref_rev_diff is None:
            self._best_ref_rev_diff = array("i", [0]) * (self.length + 1)
        if self._del_cov_diff is None:
            self._del_cov_diff = array("f", [0.0]) * (self.length + 1)

    def finalize_depth(self) -> None:
        """将差分覆盖度数组前缀和归并并释放临时缓冲。"""
        diff = self._depth_diff
        if diff is not None:
            eff_depth = self.eff_depth
            acc = 0.0
            for i in range(self.length):
                acc += diff[i]
                if acc != 0.0:
                    eff_depth[i] += acc
            self._depth_diff = None
        bf = self._best_ref_fwd_diff
        br = self._best_ref_rev_diff
        if bf is not None and br is not None:
            af = 0
            ar = 0
            for i in range(self.length):
                af += bf[i]
                ar += br[i]
                self.best_ref_fwd[i] = af if af > 0 else 0
                self.best_ref_rev[i] = ar if ar > 0 else 0
            self._best_ref_fwd_diff = None
            self._best_ref_rev_diff = None
        dc = self._del_cov_diff
        if dc is not None:
            ad = 0.0
            for i in range(self.length):
                ad += dc[i]
                if ad > 0.0:
                    self.del_cov[i] += ad
            self._del_cov_diff = None

    def add_depth_range(self, start: int, end: int, weight: float) -> None:
        """在半开区间 [start, end) 上累加覆盖度权重。"""
        if start >= end or weight == 0.0:
            return
        diff = self._depth_diff
        if diff is not None:
            diff[start] += weight
            diff[end] -= weight
        else:
            eff_depth = self.eff_depth
            for idx in range(start, end):
                eff_depth[idx] += weight


def _parse_cigar_ops(cigar: str) -> List[Tuple[int, str]]:
    """解析 CIGAR 字符串为 (长度, 操作符) 列表。"""
    if not cigar or cigar == "*":
        return []
    return [(int(length), op) for length, op in _CIGAR_RE.findall(cigar)]


def _get_hit_ops(hit: _SamHit) -> Tuple[Tuple[int, str], ...]:
    """返回命中记录缓存的 CIGAR 操作元组，缺失时按需解析。"""
    if hit.ops is not None:
        return hit.ops
    return tuple(_parse_cigar_ops(hit.cigar))


def _parse_sam_nm_tag(extra_fields: List[str]) -> Optional[int]:
    """从 SAM 可选字段列表中解析 NM:i:<n> 编辑距离标签。"""
    for field in extra_fields:
        if field.startswith("NM:i:"):
            try:
                return int(field[5:])
            except ValueError:
                return None
    return None


def _cigar_ref_span(ops: Iterable[Tuple[int, str]]) -> int:
    """计算 CIGAR 消耗参考序列的跨度。"""
    return sum(length for length, op in ops if op in ("M", "=", "X", "D", "N"))


def _normalize_qname(qname: str, is_paired: bool) -> str:
    """双端模式下剥离尾部 /1 或 /2，确保 mate 聚合到同一读段对键。"""
    if is_paired and len(qname) > 2 and qname[-2] == "/" and qname[-1] in ("1", "2"):
        return qname[:-2]
    return qname


def _left_normalize_indel(
    ref_seq: str,
    pos: int,
    del_len: int,
    alt_seq: str,
) -> Tuple[int, int, str]:
    """将插入/缺失标准化为最左对齐坐标，防止同聚物/串联重复区内投票分散。"""
    if del_len == 0 and alt_seq:
        while pos > 0 and alt_seq[-1] == ref_seq[pos - 1]:
            alt_seq = alt_seq[-1] + alt_seq[:-1]
            pos -= 1
        return pos, 0, alt_seq
    if del_len > 0 and not alt_seq:
        while pos > 0 and pos + del_len - 1 < len(ref_seq) and ref_seq[pos + del_len - 1] == ref_seq[pos - 1]:
            pos -= 1
        return pos, del_len, ""
    return pos, del_len, alt_seq


def _dedup_hits(hits: List[_SamHit]) -> List[_SamHit]:
    """按 (rname, pos, is_rev, cigar) 去重，避免重复记录扭曲等权分摊。"""
    if len(hits) <= 1:
        return hits
    seen: set[Tuple[str, int, bool, str]] = set()
    unique: List[_SamHit] = []
    for h in hits:
        key = (h.rname, h.pos, h.is_rev, h.cigar)
        if key not in seen:
            seen.add(key)
            unique.append(h)
    return unique


def _is_valid_fr_pair(h1: _SamHit, h2: _SamHit, max_insert_size: int) -> bool:
    """判定两条命中是否构成合法同 scaffold 内向 FR 配对且插入片段长度位于合理区间。"""
    if h1.rname != h2.rname or h1.is_rev == h2.is_rev:
        return False
    fwd, rev = (h1, h2) if not h1.is_rev else (h2, h1)
    if fwd.pos > rev.pos + _FR_OVERLAP_TOLERANCE:
        return False
    if rev.ref_end < fwd.pos:
        return False
    frag_len = max(fwd.ref_end, rev.ref_end) - min(fwd.pos, rev.pos)
    min_frag = max(1, min(fwd.ref_end - fwd.pos, rev.ref_end - rev.pos) - _FR_OVERLAP_TOLERANCE)
    return min_frag <= frag_len <= max_insert_size


def _filter_pair_alignments_fr(
    r1_hits: List[_SamHit],
    r2_hits: List[_SamHit],
    max_insert_size: int = _DEFAULT_MAX_INSERT,
) -> Tuple[List[_SamHit], List[_SamHit]]:
    """
    双端 FR 插入片段方向与距离过滤：
    - 若存在至少一对合法 FR 配对，仅保留参与合法 FR 配对的命中；
    - 若双端均存在命中但无任何合法 FR 配对，返回 ([], [])，严禁原样放行异常多映射。
    """
    u1 = _dedup_hits(r1_hits)
    u2 = _dedup_hits(r2_hits)
    if not u1 or not u2:
        return u1, u2

    # 按 scaffold 建索引避免大量次级比对时 O(n^2) 全量配对
    u2_by_ref: Dict[str, List[int]] = defaultdict(list)
    for j, h2 in enumerate(u2):
        u2_by_ref[h2.rname].append(j)

    kept_i: set[int] = set()
    kept_j: set[int] = set()
    for i, h1 in enumerate(u1):
        cand_js = u2_by_ref.get(h1.rname)
        if not cand_js:
            continue
        for j in cand_js:
            if _is_valid_fr_pair(h1, u2[j], max_insert_size):
                kept_i.add(i)
                kept_j.add(j)

    if kept_i and kept_j:
        return [u1[i] for i in sorted(kept_i)], [u2[j] for j in sorted(kept_j)]

    return [], []


def _has_sufficient_qual(qual: str, start: int, end: int, min_qual: int = _MIN_BASE_QUAL) -> bool:
    """检查读段区间 [start, end) 质量值是否全部达标（QUAL == '*' 视为可用）。"""
    if not qual or qual == "*":
        return True
    if end > len(qual):
        return False
    threshold = min_qual + 33
    for idx in range(start, end):
        if ord(qual[idx]) < threshold:
            return False
    return True


def _add_depth_interval(
    eff_depth: "array[float]",
    depth_diff: "Optional[array[float]]",
    start: int,
    end: int,
    weight: float,
) -> None:
    """在半开区间 [start, end) 上累加覆盖度权重（优先走 O(1) 差分数组）。"""
    if depth_diff is not None:
        depth_diff[start] += weight
        depth_diff[end] -= weight
    else:
        for idx in range(start, end):
            eff_depth[idx] += weight


def _add_uncovered_depth(
    eff_depth: "array[float]",
    depth_diff: "Optional[array[float]]",
    covered: List[Tuple[int, int]],
    start: int,
    end: int,
    weight: float,
) -> None:
    """仅对 [start, end) 中尚未被本条读段计入深度的子区间补记权重，避免双倍计入。"""
    if start >= end:
        return
    # 收集与目标区间重叠的已覆盖片段并按起点排序求差集
    overlaps = [(max(start, cs), min(end, ce)) for cs, ce in covered if cs < end and ce > start]
    if not overlaps:
        _add_depth_interval(eff_depth, depth_diff, start, end, weight)
        covered.append((start, end))
        return
    overlaps.sort()
    cursor = start
    for os_, oe_ in overlaps:
        if os_ > cursor:
            _add_depth_interval(eff_depth, depth_diff, cursor, os_, weight)
            covered.append((cursor, os_))
        if oe_ > cursor:
            cursor = oe_
    if cursor < end:
        _add_depth_interval(eff_depth, depth_diff, cursor, end, weight)
        covered.append((cursor, end))


def _record_snp_vote(
    snp_votes: Dict[int, Dict[str, float]],
    snp_best_cnt: Optional[Dict[Tuple[int, str], int]],
    rp: int,
    qb: str,
    weight: float,
    is_best: bool,
) -> None:
    entry = snp_votes.get(rp)
    if entry is None:
        snp_votes[rp] = {qb: weight}
    else:
        entry[qb] = entry.get(qb, 0.0) + weight
    if is_best and snp_best_cnt is not None:
        snp_best_cnt[(rp, qb)] += 1


def _accumulate_match_block_slow(
    ref_seq: str,
    q_sub: str,
    r_sub: str,
    r_start: int,
    r_end: int,
    span: int,
    qual_sub: str,
    has_qual: bool,
    eff_depth: "array[float]",
    depth_diff: "Optional[array[float]]",
    snp_votes: Dict[int, Dict[str, float]],
    weight: float,
    covered_del: Optional[List[Tuple[int, int]]],
    is_best: bool,
    best_ref_diff: "Optional[array[int]]",
    snp_best_cnt: Optional[Dict[Tuple[int, str], int]],
) -> None:
    valid_bases = _VALID_BASES
    qual_thr = _MIN_BASE_QUAL + 33
    run_start = -1
    for i in range(span):
        if (has_qual and ord(qual_sub[i]) < qual_thr) or (q_sub[i] not in valid_bases):
            if covered_del is not None and run_start >= 0:
                covered_del.append((run_start, r_start + i))
                run_start = -1
            continue
        qb = q_sub[i]
        rp = r_start + i
        if covered_del is not None and run_start < 0:
            run_start = rp
        _add_depth_interval(eff_depth, depth_diff, rp, rp + 1, weight)
        if qb == r_sub[i]:
            if is_best and best_ref_diff is not None:
                best_ref_diff[rp] += 1
                best_ref_diff[rp + 1] -= 1
        else:
            if r_sub[i] == "N" and not _is_isolated_n_py(ref_seq, rp):
                continue
            _record_snp_vote(snp_votes, snp_best_cnt, rp, qb, weight, is_best)
    if covered_del is not None and run_start >= 0:
        covered_del.append((run_start, r_end))


def _accumulate_match_block(
    ref_seq: str,
    ref_len: int,
    ref_has_non_acgt: bool,
    eff_depth: "array[float]",
    depth_diff: "Optional[array[float]]",
    snp_votes: Dict[int, Dict[str, float]],
    q_seq: str,
    q_len: int,
    qual: str,
    has_qual: bool,
    min_q_pos: int,
    max_q_pos: int,
    r_pos: int,
    q_pos: int,
    op_len: int,
    weight: float,
    covered_del: Optional[List[Tuple[int, int]]] = None,
    *,
    is_best: bool = True,
    is_rev: bool = False,
    best_ref_diff: "Optional[array[int]]" = None,
    snp_best_cnt: Optional[Dict[Tuple[int, str], int]] = None,
) -> None:
    """处理单个 M/=/X 操作块，含裁剪边界、C 级切片相等快路径与低质慢路径。"""
    q_start = q_pos if q_pos >= min_q_pos else min_q_pos
    q_end = min(q_pos + op_len, max_q_pos, q_len)
    if q_start >= q_end:
        return
    r_start = r_pos + (q_start - q_pos)
    r_end = r_pos + (q_end - q_pos)
    if r_start < 0:
        q_start += -r_start
        r_start = 0
    if r_end > ref_len:
        q_end -= r_end - ref_len
        r_end = ref_len
    if r_start >= r_end:
        return

    span = r_end - r_start
    qual_ok = (not has_qual) or (min(qual[q_start:q_end]) >= _MIN_BASE_QUAL_CHR)
    q_sub = q_seq[q_start:q_end]
    r_sub = ref_seq[r_start:r_end]
    valid_bases = _VALID_BASES
    _ = is_rev

    if qual_ok and not ref_has_non_acgt and ("N" not in q_sub):
        _add_depth_interval(eff_depth, depth_diff, r_start, r_end, weight)
        if is_best and best_ref_diff is not None:
            best_ref_diff[r_start] += 1
            best_ref_diff[r_end] -= 1
        if q_sub == r_sub:
            if covered_del is not None:
                covered_del.append((r_start, r_end))
            return
        seg_start = r_start
        for i in range(span):
            qb = q_sub[i]
            if qb == r_sub[i]:
                continue
            rp = r_start + i
            if is_best and best_ref_diff is not None:
                best_ref_diff[rp] -= 1
                best_ref_diff[rp + 1] += 1
            if qb not in valid_bases:
                _add_depth_interval(eff_depth, depth_diff, rp, rp + 1, -weight)
                if covered_del is not None:
                    if rp > seg_start:
                        covered_del.append((seg_start, rp))
                    seg_start = rp + 1
            else:
                _record_snp_vote(snp_votes, snp_best_cnt, rp, qb, weight, is_best)
        if covered_del is not None and r_end > seg_start:
            covered_del.append((seg_start, r_end))
        return

    _accumulate_match_block_slow(
        ref_seq, q_sub, r_sub, r_start, r_end, span,
        qual[q_start:q_end] if has_qual else "", has_qual,
        eff_depth, depth_diff, snp_votes, weight, covered_del,
        is_best, best_ref_diff, snp_best_cnt,
    )


def _accumulate_hit(pileup: _ScaffoldPileup, hit: _SamHit, weight: float, *, is_best: bool = True) -> None:
    """解析单条比对 CIGAR 并按权重累加高质量碱基深度、SNP 与 1–15 bp Indel。"""
    if weight <= 0.0:
        return
    ops = _get_hit_ops(hit)
    if not ops:
        return

    ref_seq = pileup.ref_seq
    ref_len = pileup.length
    ref_has_non_acgt = pileup.has_non_acgt
    eff_depth = pileup.eff_depth
    depth_diff = pileup._depth_diff
    best_ref_diff = pileup._best_ref_rev_diff if hit.is_rev else pileup._best_ref_fwd_diff
    del_cov_diff = pileup._del_cov_diff
    snp_votes = pileup.snp_votes
    snp_best_cnt = pileup.snp_best_cnt
    indel_votes = pileup.indel_votes
    indel_best_cnt = pileup.indel_best_cnt
    q_seq = hit.seq if hit.seq.isupper() else hit.seq.upper()
    q_len = len(q_seq)
    qual = hit.qual
    has_qual = bool(qual) and qual != "*" and len(qual) == q_len
    min_q_pos = _END_TRIM_BP
    max_q_pos = q_len - _END_TRIM_BP
    covered_del: Optional[List[Tuple[int, int]]] = (
        [] if any(op == "D" for _, op in ops) else None
    )

    r_pos = hit.pos
    q_pos = 0

    for op_len, op in ops:
        if op in ("M", "=", "X"):
            _accumulate_match_block(
                ref_seq,
                ref_len,
                ref_has_non_acgt,
                eff_depth,
                depth_diff,
                snp_votes,
                q_seq,
                q_len,
                qual,
                has_qual,
                min_q_pos,
                max_q_pos,
                r_pos,
                q_pos,
                op_len,
                weight,
                covered_del=covered_del,
                is_best=is_best,
                is_rev=hit.is_rev,
                best_ref_diff=best_ref_diff,
                snp_best_cnt=snp_best_cnt,
            )
            r_pos += op_len
            q_pos += op_len
        elif op == "I":
            if 1 <= op_len <= _MAX_INDEL_LEN and q_pos >= min_q_pos and (q_pos + op_len) <= max_q_pos:
                if _has_sufficient_qual(qual if has_qual else "*", q_pos, q_pos + op_len):
                    ins_seq = q_seq[q_pos : q_pos + op_len]
                    if "N" not in ins_seq and 0 <= r_pos <= ref_len:
                        n_pos, n_del, n_alt = _left_normalize_indel(ref_seq, r_pos, 0, ins_seq)
                        ikey = (n_pos, n_pos + n_del, n_alt)
                        indel_votes[ikey] += weight
                        if is_best:
                            indel_best_cnt[ikey] += 1
            q_pos += op_len
        elif op == "D":
            if del_cov_diff is not None and 0 <= r_pos < ref_len:
                d_end = min(ref_len, r_pos + op_len)
                if d_end > r_pos:
                    del_cov_diff[r_pos] += weight
                    del_cov_diff[d_end] -= weight
            if 1 <= op_len <= _MAX_INDEL_LEN and q_pos >= min_q_pos and q_pos <= max_q_pos:
                if r_pos >= 0 and r_pos + op_len <= ref_len:
                    n_pos, n_del, n_alt = _left_normalize_indel(ref_seq, r_pos, op_len, "")
                    assert covered_del is not None
                    _add_uncovered_depth(eff_depth, depth_diff, covered_del, r_pos, r_pos + op_len, weight)
                    if 0 <= n_pos and n_pos + n_del <= ref_len and n_pos != r_pos:
                        _add_uncovered_depth(eff_depth, depth_diff, covered_del, n_pos, n_pos + n_del, weight)
                    ikey = (n_pos, n_pos + n_del, n_alt)
                    indel_votes[ikey] += weight
                    if is_best:
                        indel_best_cnt[ikey] += 1
            r_pos += op_len
        elif op == "N":
            r_pos += op_len
        elif op == "S":
            q_pos += op_len
        # H 与 P 不消耗参考或 SEQ 坐标


def _compute_hit_weights(
    hits_or_pileups: Any,
    hits: Optional[List[_SamHit]] = None,
    *,
    use_nm_weighting: bool = False,
) -> List[float]:
    """
    计算多映射候选权重：
    统一使用精确 1/n 等权分摊（无论是否含 SNP/Indel），避免重复区含 1-2 个 SNP
    的拷贝受指数衰减惩罚而被饿死（对齐原版 Polypolish 无偏机制）。
    兼容 `_compute_hit_weights(hits, ...)` 与 `_compute_hit_weights(pileups, hits, ...)` 两种调用签名。
    """
    _ = use_nm_weighting
    target_hits: List[_SamHit] = hits_or_pileups if hits is None else hits
    n = len(target_hits)
    if n == 0:
        return []
    return [1.0 / float(n)] * n


def _estimate_auto_max_insert(samples: List[int]) -> int:
    """从唯一 FR 配对插入长度样本估算自适应上限（不足 20 对回退默认值）。"""
    if len(samples) < _AUTO_INSERT_MIN_SAMPLES:
        return _DEFAULT_MAX_INSERT
    ordered = sorted(samples)
    n = len(ordered)
    med = float(ordered[n // 2])
    devs = sorted(abs(float(x) - med) for x in ordered)
    mad = devs[n // 2]
    sigma = max(25.0, 1.4826 * mad)
    p99 = float(ordered[min(n - 1, int(0.99 * float(n - 1)))])
    est = int(p99 + 4.0 * sigma)
    return min(_MAX_AUTO_INSERT, max(_DEFAULT_MAX_INSERT, est))


def _sample_unique_fr_insert(r1_hits: List[_SamHit], r2_hits: List[_SamHit]) -> Optional[int]:
    """若双端各仅一条去重命中且构成合法 FR 配对（<= 20 kb），返回片段长度。"""
    u1 = _dedup_hits(r1_hits)
    u2 = _dedup_hits(r2_hits)
    if len(u1) != 1 or len(u2) != 1:
        return None
    h1, h2 = u1[0], u2[0]
    if _is_valid_fr_pair(h1, h2, _MAX_SAMPLE_INSERT):
        return max(h1.ref_end, h2.ref_end) - min(h1.pos, h2.pos)
    return None


def _flush_read_group(
    pileups: Dict[str, _ScaffoldPileup],
    r1_hits: List[_SamHit],
    r2_hits: List[_SamHit],
    *,
    is_paired: bool,
    max_insert_size: int,
    use_nm_weighting: bool = True,
) -> None:
    """对当前读段（或读段对）执行 FR 过滤、等权分摊与 delta==0 最佳命中标记后累加至 pileup。"""
    if is_paired:
        kept_r1, kept_r2 = _filter_pair_alignments_fr(r1_hits, r2_hits, max_insert_size=max_insert_size)
    else:
        kept_r1 = _dedup_hits(r1_hits)
        kept_r2 = []

    def _compute_best_flags(hits: List[_SamHit]) -> List[bool]:
        if len(hits) <= 1:
            return [True] * len(hits)
        if any(h.nm is None for h in hits):
            return [True] * len(hits)
        min_nm = min(h.nm for h in hits if h.nm is not None)
        return [h.nm == min_nm for h in hits]

    if is_paired and kept_r1 and kept_r2:
        r2_by_ref: Dict[str, List[_SamHit]] = defaultdict(list)
        for h2 in kept_r2:
            r2_by_ref[h2.rname].append(h2)
        pair_list: List[Tuple[_SamHit, _SamHit]] = []
        for h1 in kept_r1:
            for h2 in r2_by_ref.get(h1.rname, ()):
                if _is_valid_fr_pair(h1, h2, max_insert_size):
                    pair_list.append((h1, h2))
        if pair_list:
            all_nm = all(p[0].nm is not None and p[1].nm is not None for p in pair_list)
            min_pnm = min((p[0].nm or 0) + (p[1].nm or 0) for p in pair_list) if all_nm else 0
            best_r1_ids = {id(p[0]) for p in pair_list if (not all_nm) or ((p[0].nm or 0) + (p[1].nm or 0) == min_pnm)}
            best_r2_ids = {id(p[1]) for p in pair_list if (not all_nm) or ((p[0].nm or 0) + (p[1].nm or 0) == min_pnm)}
            w1 = _compute_hit_weights(kept_r1, use_nm_weighting=use_nm_weighting)
            w2 = _compute_hit_weights(kept_r2, use_nm_weighting=use_nm_weighting)
            for h, wk in zip(kept_r1, w1):
                pileup = pileups.get(h.rname)
                if pileup is not None:
                    _accumulate_hit(pileup, h, wk, is_best=(id(h) in best_r1_ids))
            for h, wk in zip(kept_r2, w2):
                pileup = pileups.get(h.rname)
                if pileup is not None:
                    _accumulate_hit(pileup, h, wk, is_best=(id(h) in best_r2_ids))
            return

    if kept_r1:
        weights1 = _compute_hit_weights(kept_r1, use_nm_weighting=use_nm_weighting)
        best1 = _compute_best_flags(kept_r1)
        for h, w1, b1 in zip(kept_r1, weights1, best1):
            pileup = pileups.get(h.rname)
            if pileup is not None:
                _accumulate_hit(pileup, h, w1, is_best=b1)

    if kept_r2:
        weights2 = _compute_hit_weights(kept_r2, use_nm_weighting=use_nm_weighting)
        best2 = _compute_best_flags(kept_r2)
        for h, w2, b2 in zip(kept_r2, weights2, best2):
            pileup = pileups.get(h.rname)
            if pileup is not None:
                _accumulate_hit(pileup, h, w2, is_best=b2)


def _ingest_sam_stream(
    sam_lines: Iterable[str],
    pileups: Dict[str, _ScaffoldPileup],
    *,
    is_paired: bool,
    max_insert_size: Optional[int] = None,
    use_nm_weighting: bool = True,
    resolved_out: Optional[Dict[str, int]] = None,
) -> int:
    """流式解析 SAM 行迭代器并按读段名即时聚合 flush，返回处理读段对/组数。"""
    cur_key: Optional[str] = None
    cur_r1: List[_SamHit] = []
    cur_r2: List[_SamHit] = []
    groups_processed = 0

    auto_ins = is_paired and (max_insert_size is None)
    eff_max_ins: int = _DEFAULT_MAX_INSERT if max_insert_size is None else max(1, int(max_insert_size))
    pending_groups: List[Tuple[List[_SamHit], List[_SamHit]]] = []
    ins_samples: List[int] = []
    ins_ready = not auto_ins

    def _emit_group(g1: List[_SamHit], g2: List[_SamHit]) -> None:
        nonlocal ins_ready, eff_max_ins
        if not ins_ready:
            sample = _sample_unique_fr_insert(g1, g2)
            if sample is not None:
                ins_samples.append(sample)
            pending_groups.append((list(g1), list(g2)))
            if len(ins_samples) >= _AUTO_INSERT_TARGET_SAMPLES or len(pending_groups) >= _AUTO_INSERT_MAX_GROUPS:
                eff_max_ins = _estimate_auto_max_insert(ins_samples)
                ins_ready = True
                for pg1, pg2 in pending_groups:
                    _flush_read_group(
                        pileups,
                        pg1,
                        pg2,
                        is_paired=is_paired,
                        max_insert_size=eff_max_ins,
                        use_nm_weighting=use_nm_weighting,
                    )
                pending_groups.clear()
            return
        _flush_read_group(
            pileups,
            g1,
            g2,
            is_paired=is_paired,
            max_insert_size=eff_max_ins,
            use_nm_weighting=use_nm_weighting,
        )

    for pileup in pileups.values():
        pileup.begin_diff()

    try:
        for raw_line in sam_lines:
            if not raw_line or raw_line[0] == "@":
                continue
            parts = raw_line.rstrip("\r\n").split("\t")
            if len(parts) < 11:
                continue

            try:
                flag = int(parts[1])
            except ValueError:
                continue
            # 排除 unmapped (0x4) 与 supplementary (0x800)
            if flag & (4 | 2048):
                continue

            qname = parts[0]
            rname = parts[2]
            cigar = parts[5]
            seq = parts[9]
            qual = parts[10]
            if qname == "*" or rname == "*" or cigar == "*" or seq == "*":
                continue
            if rname not in pileups:
                continue

            ops = tuple(_parse_cigar_ops(cigar))
            if not ops:
                continue
            try:
                pos0 = int(parts[3]) - 1
            except ValueError:
                continue
            ref_end = pos0 + _cigar_ref_span(ops)
            has_indel = any(op in ("I", "D") for _, op in ops)
            nm_tag = _parse_sam_nm_tag(parts[11:]) if len(parts) > 11 else None
            is_rev = bool(flag & 16)
            is_read2 = is_paired and bool(flag & 128)
            key = _normalize_qname(qname, is_paired)

            if cur_key is not None and key != cur_key:
                _emit_group(cur_r1, cur_r2)
                groups_processed += 1
                cur_r1.clear()
                cur_r2.clear()
            cur_key = key

            hit = _SamHit(
                rname=rname,
                pos=pos0,
                ref_end=ref_end,
                is_rev=is_rev,
                is_read1=not is_read2,
                cigar=cigar,
                seq=seq.upper(),
                qual=qual,
                nm=nm_tag,
                ops=ops,
                has_indel=has_indel,
            )
            if is_read2:
                cur_r2.append(hit)
            else:
                cur_r1.append(hit)

        if cur_key is not None and (cur_r1 or cur_r2):
            _emit_group(cur_r1, cur_r2)
            groups_processed += 1

        if not ins_ready:
            eff_max_ins = _estimate_auto_max_insert(ins_samples)
            ins_ready = True
            for pg1, pg2 in pending_groups:
                _flush_read_group(
                    pileups,
                    pg1,
                    pg2,
                    is_paired=is_paired,
                    max_insert_size=eff_max_ins,
                    use_nm_weighting=use_nm_weighting,
                )
            pending_groups.clear()
    finally:
        for pileup in pileups.values():
            pileup.finalize_depth()

    if resolved_out is not None:
        resolved_out["max_insert_size"] = eff_max_ins

    return groups_processed


def _rotate_seq(seq: str, shift: int) -> str:
    """将环化序列按指定偏移量向左循环旋转。"""
    n = len(seq)
    if n < 2:
        return seq
    s = shift % n
    if s == 0:
        return seq
    return seq[s:] + seq[:s]


def _unrotate_by_anchor(orig_seq: str, edited_rot_seq: str, rot_shift: int) -> str:
    """
    在不含逐位编辑表（如 C++20 原生引擎输出）时，利用原序列起点锚点将
    旋转后编辑过的闭环序列精确旋回原物理起点。
    """
    n_orig = len(orig_seq)
    n_new = len(edited_rot_seq)
    if n_new < 2 or rot_shift <= 0:
        return edited_rot_seq
    pred_zero = (n_new - rot_shift) % n_new
    anchor_len = min(64, max(16, n_orig // 4))
    if n_orig < anchor_len or n_new < anchor_len:
        return _rotate_seq(edited_rot_seq, pred_zero)

    anchor = orig_seq[:anchor_len]
    slack = max(64, abs(n_new - n_orig) + 32)
    win_half = min(n_new // 2, slack)
    # 构造围绕 pred_zero 的环状搜索窗口（长度 2*win_half + anchor_len）
    start_idx = (pred_zero - win_half) % n_new
    win_len = min(n_new, 2 * win_half + anchor_len)
    if start_idx + win_len <= n_new:
        window = edited_rot_seq[start_idx : start_idx + win_len]
    else:
        window = edited_rot_seq[start_idx:] + edited_rot_seq[: (start_idx + win_len) - n_new]

    # 优先精确匹配离 pred_zero 最近的位置
    best_offset: Optional[int] = None
    best_dist = win_len + 1
    search_pos = 0
    while True:
        hit = window.find(anchor, search_pos)
        if hit == -1:
            break
        dist = abs(hit - win_half)
        if dist < best_dist:
            best_dist = dist
            best_offset = hit
        search_pos = hit + 1
    if best_offset is not None:
        zero_pos = (start_idx + best_offset) % n_new
        return _rotate_seq(edited_rot_seq, zero_pos)

    # 锚点本身若被抛光修改，使用 edlib 半全局定位容错找回原起点
    max_ed = max(2, anchor_len // 8)
    aln = edlib.align(anchor, window, mode="HW", task="locations", k=max_ed)
    raw_ed = aln.get("editDistance", -1) if isinstance(aln, dict) else -1
    locs = aln.get("locations") if isinstance(aln, dict) else None
    if isinstance(raw_ed, int) and 0 <= raw_ed <= max_ed and locs:
        t_start = int(locs[0][0])
        zero_pos = (start_idx + t_start) % n_new
        return _rotate_seq(edited_rot_seq, zero_pos)

    return _rotate_seq(edited_rot_seq, pred_zero)


def _has_native_ref_support(pileup: _ScaffoldPileup, start: int, end: int) -> bool:
    """判断参考区间 [start, end) 是否具备双链 delta==0 原生参考支撑 (>=1 fwd, >=1 rev, sum >= 3)。"""
    n = pileup.length
    if n <= 0:
        return False
    lo = max(0, min(start, n - 1))
    hi = max(lo + 1, min(end, n))
    for p in range(lo, hi):
        bf = pileup.best_ref_fwd[p]
        br = pileup.best_ref_rev[p]
        if bf >= 1 and br >= 1 and (bf + br) >= 3:
            return True
    return False


def _collect_edit_candidates(
    pileup: _ScaffoldPileup,
    *,
    min_depth: int,
    min_alt_frac: float,
) -> List[Tuple[int, int, str, str, float, float]]:
    """收集满足深度、占比与原生 delta==0 单倍型保护门槛的 SNP 与 1-15 bp 短 Indel 候选编辑。"""
    ref_len = pileup.length
    ref_seq = pileup.ref_seq
    eff_depth = pileup.eff_depth
    del_cov = pileup.del_cov
    snp_best_cnt = pileup.snp_best_cnt
    indel_best_cnt = pileup.indel_best_cnt
    candidates: List[Tuple[int, int, str, str, float, float]] = []

    for pos, alt_map in pileup.snp_votes.items():
        if pos < 0 or pos >= ref_len:
            continue
        ref_b = ref_seq[pos]
        is_iso_n = ref_b == "N" and _is_isolated_n_py(ref_seq, pos)
        if ref_b not in _VALID_BASES and not is_iso_n:
            continue
        depth = float(eff_depth[pos]) + float(del_cov[pos])
        if depth < min_depth:
            continue
        best_base, best_w = max(alt_map.items(), key=lambda item: item[1])
        total_alt_w = sum(alt_map.values())
        ref_w = max(0.0, depth - total_alt_w)
        frac = best_w / depth
        if frac >= min_alt_frac and best_w > ref_w:
            if not is_iso_n and snp_best_cnt.get((pos, best_base), 0) == 0 and _has_native_ref_support(pileup, pos, pos + 1):
                continue
            candidates.append((pos, pos + 1, best_base, "snp", frac, best_w))

    for (start, end, alt_seq), indel_w in pileup.indel_votes.items():
        if start < 0 or end > ref_len or start > end:
            continue
        if start == end:
            left_cov = float(eff_depth[start - 1]) if start > 0 else 0.0
            right_cov = float(eff_depth[start]) if start < ref_len else 0.0
            base_cov = (
                min(left_cov, right_cov)
                if (start > 0 and start < ref_len)
                else max(left_cov, right_cov)
            )
            denom = max(base_cov, indel_w)
        else:
            del_len = end - start
            avg_cov = sum(float(eff_depth[p]) for p in range(start, end)) / float(del_len)
            denom = max(avg_cov, indel_w)
        if denom < min_depth:
            continue
        frac = indel_w / denom
        ref_w = max(0.0, denom - indel_w)
        if frac >= min_alt_frac and indel_w > ref_w:
            if indel_best_cnt.get((start, end, alt_seq), 0) == 0:
                g_lo = max(0, start - 1) if start == end else start
                g_hi = min(ref_len, start + 1) if start == end else end
                if _has_native_ref_support(pileup, g_lo, g_hi):
                    continue
            candidates.append((start, end, alt_seq, "indel", frac, indel_w))

    return candidates


def _filter_non_overlapping_edits(
    candidates: List[Tuple[int, int, str, str, float, float]],
) -> List[Tuple[int, int, str, str]]:
    """按 0.05 占比分桶、加权支持度与 Indel 优先原则贪心选择互不重叠编辑。"""
    import math

    ordered = sorted(
        candidates,
        key=lambda item: (
            -int(math.floor(item[4] * 20.0)),
            -item[5],
            0 if item[3] == "indel" else 1,
            item[0],
        ),
    )
    sel_starts: List[int] = []
    sel_ends: List[int] = []
    sel_edits: List[Tuple[int, int, str, str]] = []

    for start, end, alt_seq, kind, _frac, _weight in ordered:
        idx = bisect.bisect_left(sel_starts, start)
        conflict = False
        for check_idx in (idx - 1, idx):
            if 0 <= check_idx < len(sel_starts):
                s2 = sel_starts[check_idx]
                e2 = sel_ends[check_idx]
                if (start == end and s2 <= start <= e2) or (s2 == e2 and start <= s2 <= end) or (
                    start != end and s2 != e2 and start < e2 and s2 < end
                ):
                    conflict = True
                    break
        if conflict:
            continue
        sel_starts.insert(idx, start)
        sel_ends.insert(idx, end)
        sel_edits.insert(idx, (start, end, alt_seq, kind))

    return sel_edits


def _select_and_apply_edits(
    pileup: _ScaffoldPileup,
    *,
    min_depth: int,
    min_alt_frac: float,
    rot_shift: int = 0,
) -> Tuple[str, int, int]:
    """根据严格门槛筛选 SNP 与 1–15 bp 短 Indel，防重叠重建序列，并在旋转态下精确旋回原起点。"""
    ref_seq = pileup.ref_seq
    ref_len = pileup.length
    candidates = _collect_edit_candidates(pileup, min_depth=min_depth, min_alt_frac=min_alt_frac)
    if not candidates:
        return (_rotate_seq(ref_seq, ref_len - rot_shift) if rot_shift > 0 else ref_seq), 0, 0

    sel_edits = _filter_non_overlapping_edits(candidates)
    if not sel_edits:
        return (_rotate_seq(ref_seq, ref_len - rot_shift) if rot_shift > 0 else ref_seq), 0, 0

    snps_fixed = 0
    indels_fixed = 0
    chunks: List[str] = []
    cursor = 0
    orig_zero = (ref_len - rot_shift) if rot_shift > 0 else 0
    orig_zero_new = orig_zero
    for start, end, alt_seq, kind in sel_edits:
        chunks.append(ref_seq[cursor:start])
        chunks.append(alt_seq)
        cursor = end
        if rot_shift > 0:
            delta = len(alt_seq) - (end - start)
            if end <= orig_zero:
                orig_zero_new += delta
            elif start < orig_zero < end:
                orig_zero_new -= (orig_zero - start)
        if kind == "snp":
            snps_fixed += 1
        else:
            indels_fixed += 1
    chunks.append(ref_seq[cursor:])
    rebuilt = "".join(chunks)
    if rot_shift > 0 and len(rebuilt) >= 2:
        rebuilt = _rotate_seq(rebuilt, orig_zero_new)
    return rebuilt, snps_fixed, indels_fixed


def _apply_pileup_edits(
    pileup: _ScaffoldPileup,
    *,
    min_depth: int,
    min_alt_frac: float,
) -> Tuple[str, int, int]:
    """根据严格门槛筛选 SNP 与 1–15 bp 短 Indel，去重防重叠并一次性重建序列。"""
    return _select_and_apply_edits(
        pileup,
        min_depth=min_depth,
        min_alt_frac=min_alt_frac,
        rot_shift=0,
    )


def _write_fasta(
    scaffolds: List[Dict[str, Any]],
    target_path: str,
    *,
    use_wsl: bool,
    rot_shifts: Optional[Dict[str, int]] = None,
    circ_pads: Optional[Dict[str, int]] = None,
) -> None:
    """将当前参考序列集合写入本地或 WSL 临时目录 FASTA（支持按 scaffold 旋转）。"""
    chunks: List[str] = []
    for idx, s in enumerate(scaffolds):
        name = str(s.get("name") or s.get("id") or f"scaffold_{idx + 1}")
        seq = str(s.get("sequence") or "").upper()
        shift = rot_shifts.get(name, 0) if rot_shifts else 0
        if shift > 0 and len(seq) >= 2:
            seq = _rotate_seq(seq, shift)
        pad = circ_pads.get(name, 0) if circ_pads else 0
        if pad > 0 and len(seq) > pad:
            seq = seq + seq[:pad]
        chunks.append(f">{name}\n{seq}\n")
    content = "".join(chunks)
    if use_wsl:
        write_text_to_wsl(content, target_path)
    else:
        with open(target_path, "w", encoding="utf-8") as fh:
            fh.write(content)


def _parse_fasta_text(text: str) -> Dict[str, str]:
    """解析 FASTA 文本为 {name: UPPER_SEQ} 字典。"""
    seqs: Dict[str, str] = {}
    cur_name = ""
    cur_parts: List[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith(">"):
            if cur_name:
                seqs[cur_name] = "".join(cur_parts).upper()
            cur_name = line[1:].split()[0]
            cur_parts = []
        else:
            cur_parts.append(line)
    if cur_name:
        seqs[cur_name] = "".join(cur_parts).upper()
    return seqs


def _terminate_proc(proc: subprocess.Popen, timeout: float = 5.0) -> None:
    """安全终止并回收子进程，防止僵尸进程与阻塞。"""
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            logger.debug("强制回收子进程超时 pid=%s", getattr(proc, "pid", "?"))
    except OSError as exc:
        logger.debug("回收子进程异常: %s", exc)


def _run_cxx_polypolish_pipe(
    mm2_full_cmd: List[str],
    cxx_cmd_prefix: List[str],
    *,
    cxx_ref_path: str,
    cxx_out_path: str,
    cxx_stats_path: str,
    cxx_pad_path: Optional[str] = None,
    cxx_edits_out_path: Optional[str] = None,
    cxx_edit_windows_path: Optional[str] = None,
    cxx_use_wsl: bool,
    is_paired: bool,
    min_depth: int,
    min_alt_frac: float,
    max_insert_size: Optional[int],
    threads: int,
    log: Callable[[str], None],
) -> Optional[Tuple[Dict[str, str], Dict[str, Any]]]:
    """
    通过无 shell=True 的双 Popen OS 匿名管道直连 minimap2 -> ngcs_cxx_engine --polypolish-sam。
    失败、超时或输出缺失时返回 None，交由调用方无损回退 Python 路径。
    """
    cxx_full_cmd = [
        *cxx_cmd_prefix,
        "--polypolish-sam",
        "--ref",
        cxx_ref_path,
        "--out",
        cxx_out_path,
        "--stats",
        cxx_stats_path,
        "--min-depth",
        str(min_depth),
        "--min-alt-frac",
        str(min_alt_frac),
        "--max-insert",
        str(0 if max_insert_size is None else max(1, int(max_insert_size))),
        "--threads",
        str(threads),
    ]
    if cxx_pad_path:
        cxx_full_cmd.extend(["--circular-pad-file", cxx_pad_path])
    if cxx_edits_out_path:
        cxx_full_cmd.extend(["--edits-out", cxx_edits_out_path])
    if cxx_edit_windows_path:
        cxx_full_cmd.extend(["--edit-windows", cxx_edit_windows_path])
    if is_paired:
        cxx_full_cmd.append("--paired")

    mm2_proc: Optional[subprocess.Popen] = None
    cxx_proc: Optional[subprocess.Popen] = None
    try:
        mm2_proc = popen_process(
            mm2_full_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=False,
        )
        cxx_proc = popen_process(
            cxx_full_cmd,
            stdin=mm2_proc.stdout,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=False,
        )
        # 立即在父进程关闭上游 stdout 句柄，防止下游提前退出导致死锁
        if mm2_proc.stdout is not None:
            mm2_proc.stdout.close()

        _out, cxx_err = cxx_proc.communicate(timeout=1800)
        mm2_rc = mm2_proc.wait(timeout=120)
        cxx_rc = cxx_proc.returncode

        if cxx_rc != 0 or mm2_rc != 0:
            err_tail = ""
            if isinstance(cxx_err, (bytes, bytearray)):
                err_tail = cxx_err.decode("utf-8", errors="ignore").strip()[-240:]
            log(f"[PolypolishLite] C++20 管道异常退出 (mm2_rc={mm2_rc}, cxx_rc={cxx_rc}) {err_tail}")
            return None

        if cxx_use_wsl:
            stats_text = read_text_from_wsl(cxx_stats_path)
            out_text = read_text_from_wsl(cxx_out_path)
        else:
            if not (os.path.exists(cxx_stats_path) and os.path.exists(cxx_out_path)):
                return None
            with open(cxx_stats_path, "r", encoding="utf-8", errors="ignore") as f_st:
                stats_text = f_st.read()
            with open(cxx_out_path, "r", encoding="utf-8", errors="ignore") as f_fa:
                out_text = f_fa.read()

        if not stats_text.strip() or not out_text.strip():
            return None
        stats_data = json.loads(stats_text)
        seqs = _parse_fasta_text(out_text)
        if not isinstance(stats_data, dict) or not seqs:
            return None
        return seqs, stats_data
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        log(f"[PolypolishLite] C++20 管道执行失败，将回退 Python 实现: {exc}")
        return None
    finally:
        if mm2_proc is not None and mm2_proc.stdout is not None and not mm2_proc.stdout.closed:
            mm2_proc.stdout.close()
        if cxx_proc is not None:
            if cxx_proc.stderr is not None and not cxx_proc.stderr.closed:
                cxx_proc.stderr.close()
            _terminate_proc(cxx_proc)
        if mm2_proc is not None:
            _terminate_proc(mm2_proc)


def _prepare_fastq_exec_path(local_path: str, work_dir: str, tag: str, *, use_wsl: bool) -> str:
    """直接返回目标执行路径供 minimap2 流式多线程读取，避免预先单核跨盘复制双倍 I/O。"""
    del work_dir, tag
    return to_exec_path(local_path, use_wsl=use_wsl)


def _run_bayesian_fallback(
    scaffolds: List[Dict[str, Any]],
    sr_r1: str,
    sr_r2: Optional[str],
    *,
    threads: int,
    min_depth: int,
    t0: float,
    reason: str,
    log: Callable[[str], None],
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """无 minimap2 或主路径失败时延迟导入并降级至 BayesianConsensusPolisher。"""
    log(f"[PolypolishLite] 降级至 BayesianConsensusPolisher: {reason}")
    if not sr_r1 or not os.path.exists(sr_r1):
        copied = []
        for idx, s in enumerate(scaffolds):
            item = dict(s)
            seq = str(item.get("sequence") or "")
            item.setdefault("name", str(item.get("id") or f"scaffold_{idx + 1}"))
            item["sequence"] = seq
            item["length"] = len(seq)
            copied.append(item)
        return copied, {
            "engine": "bayesian_fallback",
            "rounds_run": 0,
            "snps_fixed": 0,
            "indels_fixed": 0,
            "total_edits": 0,
            "fallback_used": True,
            "elapsed_s": round(time.time() - t0, 3),
        }

    # 离线 CI 兼容：延迟导入
    from src.assembly.ngcs.shortread.polisher import BayesianConsensusPolisher

    valid_r2 = sr_r2 if (sr_r2 and os.path.exists(sr_r2)) else None
    input_items: List[Dict[str, Any]] = []
    order_map: Dict[str, int] = {}
    for idx, s in enumerate(scaffolds):
        name = str(s.get("name") or s.get("id") or f"scaffold_{idx + 1}")
        item = dict(s)
        item["id"] = name
        item["name"] = name
        item["sequence"] = str(s.get("sequence") or "")
        item["length"] = len(item["sequence"])
        input_items.append(item)
        order_map[name] = idx

    polisher = BayesianConsensusPolisher(min_depth=max(1, min_depth), threads=max(1, threads))
    polished_list = polisher.polish_scaffolds(input_items, sr_r1, valid_r2)

    by_id = {str(item.get("id") or item.get("name")): item for item in polished_list}
    result: List[Dict[str, Any]] = []
    for idx, orig in enumerate(scaffolds):
        name = str(orig.get("name") or orig.get("id") or f"scaffold_{idx + 1}")
        merged = dict(orig)
        pol = by_id.get(name)
        if pol is not None:
            merged["sequence"] = pol["sequence"]
            merged["length"] = len(pol["sequence"])
        else:
            merged["length"] = len(str(merged.get("sequence") or ""))
        merged["name"] = name
        result.append(merged)

    stats_raw = getattr(polisher, "last_polish_stats", {}) or {}
    snps_fixed = int(stats_raw.get("snps_fixed", 0))
    indels_fixed = int(stats_raw.get("indels_fixed", 0))
    return result, {
        "engine": "bayesian_fallback",
        "rounds_run": 1,
        "snps_fixed": snps_fixed,
        "indels_fixed": indels_fixed,
        "total_edits": snps_fixed + indels_fixed,
        "fallback_used": True,
        "elapsed_s": round(time.time() - t0, 3),
    }


def _try_cxx_polypolish_round(
    current_scaffolds: List[Dict[str, Any]],
    mm2_full_cmd: List[str],
    cxx_cmd_prefix: List[str],
    *,
    round_idx: int,
    ref_path: str,
    use_wsl: bool,
    cxx_work_dir: str,
    cxx_use_wsl: bool,
    rot_shifts: Dict[str, int],
    circ_pads: Optional[Dict[str, int]] = None,
    orig_lens: Optional[Dict[str, int]] = None,
    cxx_edits_out_path: Optional[str] = None,
    cxx_edit_windows_path: Optional[str] = None,
    is_paired: bool,
    min_depth: int,
    min_alt_frac: float,
    max_insert_size: Optional[int],
    n_threads: int,
    log: Callable[[str], None],
) -> Optional[Tuple[int, int, Optional[int]]]:
    """执行单轮 C++20 原生 Polypolish 管道并更新 scaffold；失败返回 None 供回退。"""
    cxx_ref_path = ref_path
    if cxx_use_wsl != use_wsl:
        cxx_ref_path = (
            f"{cxx_work_dir}/ref_r{round_idx}.fasta"
            if cxx_use_wsl
            else os.path.join(cxx_work_dir, f"ref_r{round_idx}.fasta")
        )
        if not cxx_use_wsl and use_wsl:
            copy_from_wsl(ref_path, cxx_ref_path)
        else:
            _write_fasta(current_scaffolds, cxx_ref_path, use_wsl=cxx_use_wsl, rot_shifts=rot_shifts, circ_pads=circ_pads)

    cxx_pad_path: Optional[str] = None
    if circ_pads and orig_lens:
        cxx_pad_path = (
            f"{cxx_work_dir}/pad_r{round_idx}.tsv"
            if cxx_use_wsl
            else os.path.join(cxx_work_dir, f"pad_r{round_idx}.tsv")
        )
        pad_txt = "".join(f"{nm}\t{orig_lens[nm]}\n" for nm in circ_pads if nm in orig_lens)
        if cxx_use_wsl:
            write_text_to_wsl(pad_txt, cxx_pad_path)
        else:
            with open(cxx_pad_path, "w", encoding="utf-8") as fp:
                fp.write(pad_txt)

    cxx_out_path = (
        f"{cxx_work_dir}/out_r{round_idx}.fasta"
        if cxx_use_wsl
        else os.path.join(cxx_work_dir, f"out_r{round_idx}.fasta")
    )
    cxx_stats_path = (
        f"{cxx_work_dir}/stats_r{round_idx}.json"
        if cxx_use_wsl
        else os.path.join(cxx_work_dir, f"stats_r{round_idx}.json")
    )
    cxx_res = _run_cxx_polypolish_pipe(
        mm2_full_cmd,
        cxx_cmd_prefix,
        cxx_ref_path=cxx_ref_path,
        cxx_out_path=cxx_out_path,
        cxx_stats_path=cxx_stats_path,
        cxx_pad_path=cxx_pad_path,
        cxx_edits_out_path=cxx_edits_out_path,
        cxx_edit_windows_path=cxx_edit_windows_path,
        cxx_use_wsl=cxx_use_wsl,
        is_paired=is_paired,
        min_depth=min_depth,
        min_alt_frac=min_alt_frac,
        max_insert_size=max_insert_size,
        threads=n_threads,
        log=log,
    )
    if cxx_res is None:
        return None
    new_seqs_map, cxx_stats = cxx_res
    for s in current_scaffolds:
        name = s["name"]
        pol_seq = new_seqs_map.get(name)
        if not pol_seq:
            continue
        shift = rot_shifts.get(name, 0)
        if shift > 0 and len(pol_seq) >= 2:
            pol_seq = _unrotate_by_anchor(s["sequence"], pol_seq, shift)
        s["sequence"] = pol_seq
        s["length"] = len(pol_seq)
    raw_max_ins = cxx_stats.get("resolved_max_insert_size")
    max_ins_val = int(raw_max_ins) if raw_max_ins else None
    return int(cxx_stats.get("snps_fixed", 0)), int(cxx_stats.get("indels_fixed", 0)), max_ins_val


def _run_python_polypolish_round(
    current_scaffolds: List[Dict[str, Any]],
    mm2_full_cmd: List[str],
    *,
    rot_shifts: Dict[str, int],
    is_paired: bool,
    min_depth: int,
    min_alt_frac: float,
    max_insert_size: Optional[int],
    use_nm_weighting: bool,
) -> Tuple[int, int, int, Optional[int]]:
    """执行单轮 Python 流式 SAM 解析与抛光，返回 (rc, snps, indels, resolved_max_ins)。"""
    pileups: Dict[str, _ScaffoldPileup] = {}
    for s in current_scaffolds:
        if s["length"] <= 0:
            continue
        shift = rot_shifts.get(s["name"], 0)
        seq_use = _rotate_seq(s["sequence"], shift) if shift > 0 else s["sequence"]
        pileups[s["name"]] = _ScaffoldPileup(seq_use)

    proc = popen_process(
        mm2_full_cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        bufsize=1048576,
    )
    rc = -1
    stream_finished = False
    resolved_ins: Optional[int] = None
    try:
        stdout_stream = proc.stdout if proc.stdout is not None else ()
        res_meta: Dict[str, int] = {}
        _ingest_sam_stream(
            stdout_stream,
            pileups,
            is_paired=is_paired,
            max_insert_size=max_insert_size,
            use_nm_weighting=use_nm_weighting,
            resolved_out=res_meta,
        )
        stream_finished = True
        resolved_ins = res_meta.get("max_insert_size")
    finally:
        if proc.stdout is not None:
            proc.stdout.close()
        if not stream_finished and proc.poll() is None:
            _terminate_proc(proc, timeout=15.0)
            rc = proc.returncode if proc.returncode is not None else -1
        else:
            try:
                rc = proc.wait(timeout=300)
            except subprocess.TimeoutExpired:
                _terminate_proc(proc, timeout=5.0)
                rc = proc.returncode if proc.returncode is not None else -1

    if rc != 0:
        return rc, 0, 0, resolved_ins

    round_snps = 0
    round_indels = 0
    for s in current_scaffolds:
        pileup = pileups.get(s["name"])
        if pileup is None:
            continue
        shift = rot_shifts.get(s["name"], 0)
        new_seq, n_snp, n_indel = _select_and_apply_edits(
            pileup,
            min_depth=min_depth,
            min_alt_frac=min_alt_frac,
            rot_shift=shift,
        )
        if n_snp or n_indel:
            s["sequence"] = new_seq
            s["length"] = len(new_seq)
            round_snps += n_snp
            round_indels += n_indel
    return 0, round_snps, round_indels, resolved_ins


def _init_polypolish_scaffolds(scaffolds: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for idx, s in enumerate(scaffolds):
        item = dict(s)
        name = str(item.get("name") or item.get("id") or f"scaffold_{idx + 1}")
        seq = str(item.get("sequence") or "").upper()
        item["name"] = name
        item["sequence"] = seq
        item["length"] = len(seq)
        items.append(item)
    return items


def _prepare_round2_filtered_reads(
    cxx_cmd_prefix: List[str],
    *,
    edits_path: str,
    ref_path: str,
    pad_path: Optional[str],
    fq1_exec: str,
    fq2_exec: Optional[str],
    work_dir: str,
    use_wsl: bool,
    window_pad: int,
    total_genome_bp: int,
    n_edits_prev: int,
    n_threads: int,
    log: Callable[[str], None],
) -> Tuple[Optional[str], Optional[str], Optional[str], bool]:
    """第 2 轮基于编辑窗口 canonical 19-mer 预筛局部读段；返回 (sub_r1, sub_r2, win_tsv, is_empty)。"""
    if total_genome_bp <= 0 or n_edits_prev <= 0:
        return None, None, None, False
    # 估算窗口总长覆盖比 >= 25% 时直接走全量第 2 轮
    est_win_bp = n_edits_prev * (2 * window_pad + 1)
    if est_win_bp * 4 >= total_genome_bp:
        return None, None, None, False

    sub_r1 = f"{work_dir}/sub_r2_1.fq" if use_wsl else os.path.join(work_dir, "sub_r2_1.fq")
    sub_r2 = (
        (f"{work_dir}/sub_r2_2.fq" if use_wsl else os.path.join(work_dir, "sub_r2_2.fq"))
        if fq2_exec
        else None
    )
    win_tsv = f"{work_dir}/win_r2.tsv" if use_wsl else os.path.join(work_dir, "win_r2.tsv")
    fcmd = [
        *cxx_cmd_prefix,
        "--filter-fastq-regions",
        "--ref", ref_path,
        "--edits", edits_path,
        "--r1", fq1_exec,
        "--out-r1", sub_r1,
        "--out-windows", win_tsv,
        "--window-pad", str(window_pad),
        "--threads", str(n_threads),
    ]
    if fq2_exec and sub_r2:
        fcmd.extend(["--r2", fq2_exec, "--out-r2", sub_r2])
    if pad_path:
        fcmd.extend(["--circular-pad-file", pad_path])
    try:
        fp = popen_process(fcmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=False)
        _o, f_err = fp.communicate(timeout=300)
        if fp.returncode != 0:
            err_s = f_err.decode("utf-8", errors="ignore").strip()[-200:] if isinstance(f_err, (bytes, bytearray)) else ""
            log(f"[PolypolishLite] 局部窗口预筛失败 (rc={fp.returncode})，回退全量第 2 轮 {err_s}")
            return None, None, None, False
        if use_wsl:
            from src.assembly.ngcs.runtime import get_wsl_file_size
            r1_sz = get_wsl_file_size(sub_r1)
        else:
            r1_sz = os.path.getsize(sub_r1) if os.path.exists(sub_r1) else 0
        if r1_sz == 0:
            return sub_r1, sub_r2, win_tsv, True
        return sub_r1, sub_r2, win_tsv, False
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        log(f"[PolypolishLite] 局部窗口预筛异常，回退全量第 2 轮: {exc}")
        return None, None, None, False


def _build_round_plan(
    current_scaffolds: List[Dict[str, Any]],
    cxx_cmd_prefix: Optional[List[str]],
    *,
    round_idx: int,
    effective_rounds: int,
    use_cxx_circ_pad: bool,
    use_wsl: bool,
    cxx_use_wsl: bool,
    work_dir: str,
    cxx_work_dir: str,
    fq1_exec: str,
    fq2_exec: Optional[str],
    prev_edits_path: Optional[str],
    prev_round_edits: int,
    resolved_max_ins: int,
    total_genome_bp: int,
    n_threads: int,
    log: Callable[[str], None],
) -> Tuple[str, Dict[str, int], Dict[str, int], Dict[str, int], str, Optional[str], Optional[str], Optional[str], bool]:
    circ_pads: Dict[str, int] = {}
    orig_lens: Dict[str, int] = {}
    rot_shifts: Dict[str, int] = {}
    if use_cxx_circ_pad:
        for s in current_scaffolds:
            if s.get("circular") and s["length"] >= 400:
                circ_pads[s["name"]] = min(s["length"] // 2, 2000)
                orig_lens[s["name"]] = s["length"]
    else:
        rot_shifts = {
            s["name"]: s["length"] // 2
            for s in current_scaffolds
            if round_idx % 2 == 0 and s.get("circular") and s["length"] >= 2
        }
    ref_path = f"{work_dir}/ref_r{round_idx}.fasta" if use_wsl else os.path.join(work_dir, f"ref_r{round_idx}.fasta")
    _write_fasta(current_scaffolds, ref_path, use_wsl=use_wsl, rot_shifts=rot_shifts, circ_pads=circ_pads)

    round_fq1 = fq1_exec
    round_fq2 = fq2_exec
    cxx_win_path: Optional[str] = None
    cxx_edits_out_path: Optional[str] = None
    if use_cxx_circ_pad and cxx_use_wsl == use_wsl and round_idx < effective_rounds:
        cxx_edits_out_path = (
            f"{cxx_work_dir}/edits_r{round_idx}.tsv"
            if cxx_use_wsl
            else os.path.join(cxx_work_dir, f"edits_r{round_idx}.tsv")
        )
    if (
        use_cxx_circ_pad
        and cxx_cmd_prefix
        and cxx_use_wsl == use_wsl
        and round_idx >= 2
        and prev_edits_path
        and prev_round_edits > 0
    ):
        pad_arg: Optional[str] = None
        if circ_pads and orig_lens:
            pad_arg = (
                f"{cxx_work_dir}/pad_flt_r{round_idx}.tsv"
                if cxx_use_wsl
                else os.path.join(cxx_work_dir, f"pad_flt_r{round_idx}.tsv")
            )
            pad_txt = "".join(f"{nm}\t{orig_lens[nm]}\n" for nm in circ_pads if nm in orig_lens)
            if cxx_use_wsl:
                write_text_to_wsl(pad_txt, pad_arg)
            else:
                with open(pad_arg, "w", encoding="utf-8") as fp_p:
                    fp_p.write(pad_txt)
        win_pad = max(600, int(resolved_max_ins))
        s_r1, s_r2, s_win, is_empty = _prepare_round2_filtered_reads(
            cxx_cmd_prefix,
            edits_path=prev_edits_path,
            ref_path=ref_path,
            pad_path=pad_arg,
            fq1_exec=fq1_exec,
            fq2_exec=fq2_exec,
            work_dir=work_dir,
            use_wsl=use_wsl,
            window_pad=win_pad,
            total_genome_bp=total_genome_bp,
            n_edits_prev=prev_round_edits,
            n_threads=n_threads,
            log=log,
        )
        if is_empty:
            return ref_path, rot_shifts, circ_pads, orig_lens, round_fq1, round_fq2, cxx_edits_out_path, None, True
        if s_r1 and s_win:
            round_fq1 = s_r1
            round_fq2 = s_r2
            cxx_win_path = s_win
    return ref_path, rot_shifts, circ_pads, orig_lens, round_fq1, round_fq2, cxx_edits_out_path, cxx_win_path, False


def polish_scaffolds_polypolish(
    scaffolds: List[Dict[str, Any]],
    sr_r1: str,
    sr_r2: Optional[str] = None,
    threads: int = 8,
    max_secondary: int = 50,
    min_depth: int = 5,
    min_alt_frac: float = 0.65,
    max_rounds: int = 2,
    max_insert_size: Optional[int] = None,
    use_nm_weighting: bool = True,
    logger_fn: Optional[Callable[[str], None]] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    使用 Polypolish 风格防嵌合短读多映射抛光算法迭代修订 scaffold 序列。
    优先通过 OS 匿名管道对接 C++20 原生 --polypolish-sam 引擎，不可用时回退 Python 实现。
    """
    t0 = time.time()
    log: Callable[[str], None] = logger_fn if logger_fn is not None else logger.info

    if not scaffolds:
        return [], {
            "engine": "polypolish_lite",
            "rounds_run": 0,
            "snps_fixed": 0,
            "indels_fixed": 0,
            "total_edits": 0,
            "fallback_used": False,
            "elapsed_s": round(time.time() - t0, 3),
        }

    current_scaffolds = _init_polypolish_scaffolds(scaffolds)
    if not sr_r1 or not os.path.exists(sr_r1):
        return _run_bayesian_fallback(
            current_scaffolds, sr_r1, sr_r2, threads=threads, min_depth=min_depth,
            t0=t0, reason="sr_r1 不存在或为空", log=log,
        )

    mm2_cmd, use_wsl = resolve_tool_runner("minimap2")
    if not mm2_cmd:
        return _run_bayesian_fallback(
            current_scaffolds, sr_r1, sr_r2, threads=threads, min_depth=min_depth,
            t0=t0, reason="未检测到可用 minimap2", log=log,
        )

    cxx_cmd_prefix, _cxx_bin_path, cxx_use_wsl = build_native_engine_cmd("ngcs_cxx_engine")
    cxx_available = bool(cxx_cmd_prefix)
    is_paired = bool(sr_r2 and os.path.exists(sr_r2))
    if sr_r2 and not is_paired:
        log(f"[PolypolishLite] 未找到 sr_r2 ({sr_r2})，切换为单端模式")

    work_dir = ""
    cxx_work_dir = ""
    rounds_run = 0
    total_snps = 0
    total_indels = 0
    resolved_max_ins = _DEFAULT_MAX_INSERT if max_insert_size is None else max(1, int(max_insert_size))
    effective_rounds = max(1, int(max_rounds))
    n_threads = max(1, int(threads))
    n_secondary = max(1, int(max_secondary))
    engine_used = "polypolish_lite"
    has_circular = any(bool(s.get("circular")) and s["length"] >= 2 for s in current_scaffolds)

    try:
        work_dir = make_task_temp_dir("ngcs_polypolish", use_wsl=use_wsl)
        cxx_work_dir = (
            make_task_temp_dir("ngcs_polypolish_cxx", use_wsl=cxx_use_wsl)
            if (cxx_available and cxx_use_wsl != use_wsl)
            else work_dir
        )
        fq1_exec = _prepare_fastq_exec_path(sr_r1, work_dir, "sr_r1", use_wsl=use_wsl)
        fq2_exec = _prepare_fastq_exec_path(sr_r2, work_dir, "sr_r2", use_wsl=use_wsl) if (is_paired and sr_r2) else None

        cur_max_ins_opt = max_insert_size
        prev_edits_path: Optional[str] = None
        prev_round_edits = 0
        total_genome_bp = sum(s["length"] for s in current_scaffolds)
        for round_idx in range(1, effective_rounds + 1):
            use_cxx_circ_pad = bool(cxx_available and cxx_cmd_prefix)
            (
                ref_path, rot_shifts, circ_pads, orig_lens,
                round_fq1, round_fq2, cxx_edits_out_path, cxx_win_path, round_empty,
            ) = _build_round_plan(
                current_scaffolds, cxx_cmd_prefix,
                round_idx=round_idx, effective_rounds=effective_rounds,
                use_cxx_circ_pad=use_cxx_circ_pad, use_wsl=use_wsl, cxx_use_wsl=cxx_use_wsl,
                work_dir=work_dir, cxx_work_dir=cxx_work_dir,
                fq1_exec=fq1_exec, fq2_exec=fq2_exec,
                prev_edits_path=prev_edits_path, prev_round_edits=prev_round_edits,
                resolved_max_ins=resolved_max_ins, total_genome_bp=total_genome_bp,
                n_threads=n_threads, log=log,
            )
            if round_empty:
                rounds_run = round_idx
                log(f"[PolypolishLite] 第 {round_idx}/{effective_rounds} 轮局部窗口无候选读段，已收敛")
                break

            mm2_full_cmd = [
                *mm2_cmd, "-a", "-x", "sr", "--secondary=yes", "-N", str(n_secondary),
                "-p", "0.5", "-t", str(n_threads), ref_path, round_fq1,
            ]
            if round_fq2:
                mm2_full_cmd.append(round_fq2)

            cxx_out: Optional[Tuple[int, int, Optional[int]]] = None
            if cxx_available and cxx_cmd_prefix:
                cxx_out = _try_cxx_polypolish_round(
                    current_scaffolds, mm2_full_cmd, cxx_cmd_prefix,
                    round_idx=round_idx, ref_path=ref_path, use_wsl=use_wsl,
                    cxx_work_dir=cxx_work_dir, cxx_use_wsl=cxx_use_wsl,
                    rot_shifts=rot_shifts, circ_pads=circ_pads, orig_lens=orig_lens,
                    cxx_edits_out_path=cxx_edits_out_path,
                    cxx_edit_windows_path=cxx_win_path,
                    is_paired=is_paired, min_depth=min_depth,
                    min_alt_frac=min_alt_frac, max_insert_size=cur_max_ins_opt,
                    n_threads=n_threads, log=log,
                )
                if cxx_out is None:
                    cxx_available = False
                    log("[PolypolishLite] C++20 原生管道不可用或不支持 --polypolish-sam，回退 Python 实现")
                    if circ_pads:
                        _write_fasta(current_scaffolds, ref_path, use_wsl=use_wsl, rot_shifts=rot_shifts)
                    if cxx_win_path:
                        mm2_full_cmd = [
                            *mm2_cmd, "-a", "-x", "sr", "--secondary=yes", "-N", str(n_secondary),
                            "-p", "0.5", "-t", str(n_threads), ref_path, fq1_exec,
                        ]
                        if fq2_exec:
                            mm2_full_cmd.append(fq2_exec)

            if cxx_out is not None:
                round_snps, round_indels, ins_opt = cxx_out
                if ins_opt:
                    resolved_max_ins = ins_opt
                    if cur_max_ins_opt is None:
                        cur_max_ins_opt = ins_opt
                engine_used = "polypolish_cxx"
            else:
                rc, round_snps, round_indels, ins_opt = _run_python_polypolish_round(
                    current_scaffolds, mm2_full_cmd, rot_shifts=rot_shifts,
                    is_paired=is_paired, min_depth=min_depth, min_alt_frac=min_alt_frac,
                    max_insert_size=cur_max_ins_opt, use_nm_weighting=use_nm_weighting,
                )
                if ins_opt:
                    resolved_max_ins = ins_opt
                    if cur_max_ins_opt is None:
                        cur_max_ins_opt = ins_opt
                if rc != 0:
                    if round_idx == 1 and (total_snps + total_indels) == 0:
                        return _run_bayesian_fallback(
                            current_scaffolds, sr_r1, sr_r2, threads=threads, min_depth=min_depth,
                            t0=t0, reason=f"minimap2 第 1 轮异常退出 (rc={rc})", log=log,
                        )
                    log(f"[PolypolishLite] minimap2 第 {round_idx} 轮异常退出 (rc={rc})，保留上一轮结果")
                    break

            rounds_run = round_idx
            total_snps += round_snps
            total_indels += round_indels
            round_edits = round_snps + round_indels
            prev_edits_path = cxx_edits_out_path
            prev_round_edits = round_edits
            log(f"[PolypolishLite] 第 {round_idx}/{effective_rounds} 轮 ({engine_used}): SNP={round_snps}, Indel={round_indels}, 合计={round_edits}")
            # C++20 --circular-pad-file 已在第 1 轮单遍覆盖 0|L 闭环接缝，0 编辑时直接收敛无需白跑第 2 轮
            need_rot_pass2 = (engine_used != "polypolish_cxx") and has_circular and round_idx == 1 and effective_rounds >= 2
            if round_edits == 0 and not need_rot_pass2:
                break
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        if rounds_run == 0:
            return _run_bayesian_fallback(
                current_scaffolds, sr_r1, sr_r2, threads=threads, min_depth=min_depth,
                t0=t0, reason=f"执行异常: {exc}", log=log,
            )
        log(f"[PolypolishLite] 第 {rounds_run + 1} 轮异常，保留已有结果: {exc}")
    finally:
        if cxx_work_dir and cxx_work_dir != work_dir:
            remove_task_temp_dir(cxx_work_dir, use_wsl=cxx_use_wsl)
        if work_dir:
            remove_task_temp_dir(work_dir, use_wsl=use_wsl)

    return current_scaffolds, {
        "engine": engine_used,
        "rounds_run": rounds_run,
        "snps_fixed": total_snps,
        "indels_fixed": total_indels,
        "total_edits": total_snps + total_indels,
        "resolved_max_insert_size": resolved_max_ins,
        "fallback_used": False,
        "elapsed_s": round(time.time() - t0, 3),
    }
