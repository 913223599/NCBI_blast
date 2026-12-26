# -*- coding: utf-8 -*-
"""
W4.1 噬菌体组装后置精修模块

职责：
1. detect_dtr_itr: 检测直接末端重复 (DTR) 与反向末端重复 (ITR)；
2. verify_circularity_by_reads: 利用真实读段跨断点对齐校验环化闭环并裁剪冗余 DTR；
3. infer_packaging_strategy: PhageTerm 风格 5' 起始峰度比与末端覆盖分析，推断 cos / pac / DTR / headful / unknown；
4. locate_terl_start & reorient_genome_to_terl: 调用 dnaapler 或内置 Pyrodigal+TerL (HMM/基序) 将环状噬菌体起点标准化旋转至 TerL 起始。
"""
from __future__ import annotations

from collections import defaultdict
import json
import logging
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ...core.bio_runtime.wsl_paths import to_wsl_path
from ...core.resource_guard import get_safe_cpu_budget
from ..utils.contig_depth import _check_minimap2_available
from .preprocess import _normalize_read_base_id, iter_fastq_records

logger = logging.getLogger("Assembly.PhagePostprocess")

_COMPLEMENT_TRANS = str.maketrans("ACGTNacgtn", "TGCANtgcan")
_WALKER_A_RE = re.compile(r"[AG].{4}GK[ST]")
_WALKER_B_RE = re.compile(r"[VILMF]{3,5}D[DE]")
_NON_TERL_EXCLUDE_RE = re.compile(
    r"(?:\b(?:helicase|dna\s*polymerase|reca|primase|rna\s*polymerase|integrase|transposase|resolvase|recombinase|atpase)\b|aaa\+[\w\s-]{0,16}atpase|\baaa\+)",
    re.IGNORECASE,
)
_TERL_POSITIVE_RE = re.compile(r"\b(?:terminase|terl)\b", re.IGNORECASE)


def _rev_comp(seq: str) -> str:
    return seq.translate(_COMPLEMENT_TRANS)[::-1]


def _read_fasta(fasta_path: Path) -> List[Tuple[str, str, str]]:
    """流式读取 FASTA，返回 [(short_name, full_header, sequence_upper), ...]。"""
    records: List[Tuple[str, str, str]] = []
    if not fasta_path.is_file():
        return records
    cur_header = ""
    parts: List[str] = []
    with open(fasta_path, "r", encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            s = line.strip()
            if not s:
                continue
            if s.startswith(">"):
                if cur_header and parts:
                    short_name = cur_header.split()[0].lstrip(">")
                    records.append((short_name, cur_header.lstrip(">"), "".join(parts).upper()))
                cur_header = s
                parts = []
            else:
                parts.append(s)
        if cur_header and parts:
            short_name = cur_header.split()[0].lstrip(">")
            records.append((short_name, cur_header.lstrip(">"), "".join(parts).upper()))
    return records


def _format_fasta(records: Sequence[Tuple[str, str]]) -> str:
    lines: List[str] = []
    for header, seq in records:
        lines.append(f">{header}")
        for i in range(0, len(seq), 80):
            lines.append(seq[i : i + 80])
    return "\n".join(lines) + ("\n" if lines else "")


def _banded_hw_edit_distance(query: str, target: str, max_ed: int) -> Tuple[int, int, int]:
    """纯 Python 半全局 (HW) 编辑距离兜底：允许 target 首尾悬垂，超阈值早停。"""
    m = len(query)
    n = len(target)
    if m == 0:
        return 0, 0, -1
    if n == 0:
        return (m, 0, 0) if m <= max_ed else (-1, 0, 0)

    # 简单行滚动 DP：半全局允许 target 左侧零代价跳过（dp[0][j]=0）
    prev = [0] * (n + 1)
    start_prev = list(range(n + 1))
    for i in range(1, m + 1):
        qi = query[i - 1]
        cur = [i] + [0] * n
        start_cur = [0] * (n + 1)
        row_min = i
        for j in range(1, n + 1):
            cost = 0 if qi == target[j - 1] else 1
            sub = prev[j - 1] + cost
            ins = prev[j] + 1
            dele = cur[j - 1] + 1
            if sub <= ins and sub <= dele:
                cur[j] = sub
                start_cur[j] = start_prev[j - 1]
            elif ins <= dele:
                cur[j] = ins
                start_cur[j] = start_prev[j]
            else:
                cur[j] = dele
                start_cur[j] = start_cur[j - 1]
            if cur[j] < row_min:
                row_min = cur[j]
        if row_min > max_ed:
            return -1, 0, 0
        prev = cur
        start_prev = start_cur

    best_ed = max_ed + 1
    best_j = 0
    for j in range(1, n + 1):
        if prev[j] < best_ed:
            best_ed = prev[j]
            best_j = j
    if best_ed > max_ed:
        return -1, 0, 0
    return best_ed, start_prev[best_j], best_j - 1


def _align_hw_edit_distance(query: str, target: str, max_ed: int) -> Tuple[int, int, int]:
    """优先复用 edlib_compat，缺失或异常时回退纯 Python 半全局 DP。"""
    try:
        from ..ngcs.utils.edlib_compat import edlib

        res = edlib.align(query, target, mode="HW", task="locations", k=max_ed)
        ed = int(res.get("editDistance", -1))
        locs = res.get("locations")
        if ed < 0 or not locs:
            return -1, 0, 0
        t_start, t_end = locs[0]
        return ed, int(t_start), int(t_end)
    except Exception as exc:
        logger.debug("edlib_compat 不可用，回退纯 Python 编辑距离: %s", exc)
        return _banded_hw_edit_distance(query, target, max_ed)


def _longest_approx_prefix(
    a: str,
    b: str,
    *,
    min_len: int,
    max_mismatch_rate: float = 0.03,
) -> Tuple[int, int, int]:
    """在带状 Levenshtein DP 下查找 a 与 b 最长近似匹配前缀，返回 (a_len, b_len, edit_dist)。"""
    m = len(a)
    n = len(b)
    if m < min_len or n < min_len:
        return 0, 0, -1

    band = max(4, min(16, int(min(m, n) * max_mismatch_rate) + 3))
    inf = band + 100
    prev: Dict[int, int] = {j: j for j in range(min(n, band) + 1)}
    best_a = 0
    best_b = 0
    best_ed = -1
    bad_streak = 0

    for i in range(1, m + 1):
        j_lo = max(0, i - band)
        j_hi = min(n, i + band)
        cur: Dict[int, int] = {}
        row_min = inf
        row_j = j_lo
        ai = a[i - 1]
        for j in range(j_lo, j_hi + 1):
            cost_sub = prev.get(j - 1, inf) + (0 if (j > 0 and ai == b[j - 1]) else 1) if j > 0 else inf
            cost_ins = prev.get(j, inf) + 1
            cost_del = cur.get(j - 1, inf) + 1 if j > j_lo else inf
            val = cost_sub if (cost_sub <= cost_ins and cost_sub <= cost_del) else (
                cost_ins if cost_ins <= cost_del else cost_del
            )
            cur[j] = val
            if val < row_min:
                row_min = val
                row_j = j
        prev = cur
        allowed_here = max(1, int(max(i, row_j) * max_mismatch_rate))
        if i >= min_len and row_min <= allowed_here:
            best_a = i
            best_b = row_j
            best_ed = row_min
            bad_streak = 0
        else:
            max_tol = max(4, int(i * max_mismatch_rate) + 4)
            if row_min > max_tol:
                bad_streak += 1
                if bad_streak >= 8:
                    break
            else:
                bad_streak = 0
    return best_a, best_b, best_ed


def _find_approx_terminal_repeat_detail(
    clean: str,
    *,
    is_inverted: bool,
    min_len: int,
    max_allowed: int,
    max_mismatch_rate: float = 0.03,
    max_overhang: int = 30,
) -> Dict[str, Any]:
    """检测含 <=3% 错配/indel 且末端 <=30bp 悬垂的近似 DTR/ITR，并返回精确裁剪坐标。"""
    n = len(clean)
    empty_res: Dict[str, Any] = {
        "rep_len": 0,
        "identity": 0.0,
        "overhang_bp": 0,
        "head_overhang_bp": 0,
        "tail_overhang_bp": 0,
        "tail_trim_bp": 0,
    }
    if max_allowed < min_len or n < min_len * 2:
        return empty_res

    seed_len = min(14, max(10, min_len // 2))
    tail_search_start = max(min_len, n - max_allowed - max_overhang)
    head_search_end = min(n - min_len, max_allowed + max_overhang)
    seed_offsets = tuple(off for off in (0, 12, 24, 36, 48) if off + seed_len <= max_allowed)
    if not seed_offsets:
        return empty_res

    best_len = 0
    best_id = 0.0
    best_overhang = 0
    best_head_oh = 0
    best_tail_oh = 0
    best_tail_trim = 0

    def _eval_pair(
        a: str,
        b: str,
        fixed_overhang: int,
        *,
        compute_tail_oh: bool = False,
        tail_trim_override: Optional[int] = None,
        head_oh: int = 0,
        precomputed: Optional[Tuple[int, int, int]] = None,
    ) -> None:
        nonlocal best_len, best_id, best_overhang, best_head_oh, best_tail_oh, best_tail_trim
        if fixed_overhang > max_overhang or fixed_overhang < 0:
            return
        if precomputed is not None:
            la, lb, ed = precomputed
        else:
            la, lb, ed = _longest_approx_prefix(
                a, b, min_len=min_len, max_mismatch_rate=max_mismatch_rate
            )
        if ed < 0 or la < min_len:
            return
        # 用 edlib_compat (或纯 Python HW 兜底) 对命中的重复区再做一次精确编辑距离核验
        max_ed = max(1, int(max(la, lb) * max_mismatch_rate))
        v_ed, _ts, _te = _align_hw_edit_distance(a[:la], b[: min(len(b), lb + 2)], max_ed)
        if v_ed >= 0:
            ed = v_ed
        denom = max(la, lb, 1)
        if (ed / denom) > max_mismatch_rate:
            return
        tail_oh = max(0, len(b) - lb) if compute_tail_oh else 0
        total_oh = fixed_overhang + tail_oh
        if total_oh > max_overhang:
            return
        eff_tail_trim = tail_trim_override if tail_trim_override is not None else (lb + tail_oh)
        ident = round(1.0 - (ed / denom), 4)
        if la > best_len or (la == best_len and ident > best_id):
            best_len = la
            best_id = ident
            best_overhang = total_oh
            best_head_oh = head_oh
            best_tail_oh = tail_oh if compute_tail_oh else fixed_overhang if is_inverted and head_oh == 0 else 0
            best_tail_trim = max(0, eff_tail_trim)

    # 方向 1：用头部锚点在尾部定位（覆盖无悬垂及尾端悬垂）
    seen_t: set[int] = set()
    for off in seed_offsets:
        raw_seed = clean[off : off + seed_len]
        seed = _rev_comp(raw_seed) if is_inverted else raw_seed
        pos = clean.find(seed, tail_search_start)
        while pos != -1:
            if is_inverted:
                tail_end = pos + seed_len + off
                if tail_end <= n and tail_end not in seen_t:
                    seen_t.add(tail_end)
                    tail_oh = n - tail_end
                    if tail_oh <= max_overhang:
                        win_st = max(min_len, tail_end - max_allowed - max_overhang)
                        _eval_pair(
                            clean[:max_allowed],
                            _rev_comp(clean[win_st:tail_end]),
                            tail_oh,
                            head_oh=0,
                        )
            else:
                tail_st = pos - off
                if tail_st >= min_len and tail_st not in seen_t:
                    seen_t.add(tail_st)
                    # tail_trim_override = n - tail_st = lb + tail_oh，精确移除近似重复体与尾端悬垂
                    _eval_pair(
                        clean[:max_allowed],
                        clean[tail_st:n],
                        0,
                        compute_tail_oh=True,
                        tail_trim_override=n - tail_st,
                        head_oh=0,
                    )
            pos = clean.find(seed, pos + 1)

    # 方向 2：用尾部锚点在头部定位（覆盖头端悬垂）
    seen_h: set[int] = set()
    for off in seed_offsets:
        tail_slice = clean[n - off - seed_len : n - off]
        seed = _rev_comp(tail_slice) if is_inverted else tail_slice
        pos = clean.find(seed, 0, head_search_end)
        while pos != -1:
            if is_inverted:
                head_st = pos - off
                if 0 <= head_st <= max_overhang and head_st not in seen_h:
                    seen_h.add(head_st)
                    a = clean[head_st : min(n - min_len, head_st + max_allowed)]
                    tail_st = max(head_st + min_len, n - max_allowed - max_overhang)
                    b = _rev_comp(clean[tail_st:n])
                    _eval_pair(a, b, head_st, head_oh=head_st)
            else:
                head_end = pos + seed_len + off
                if min_len <= head_end <= max_allowed + max_overhang and head_end not in seen_h:
                    seen_h.add(head_end)
                    a_rev = clean[0:head_end][::-1]
                    tail_st = max(min_len, n - max_allowed - max_overhang)
                    b_rev = clean[tail_st:n][::-1]
                    # 反向前缀匹配得到尾锚起点的重复长度，头部悬垂即 head_end - la，尾部精确裁剪 lb
                    la, lb, ed = _longest_approx_prefix(
                        a_rev, b_rev, min_len=min_len, max_mismatch_rate=max_mismatch_rate
                    )
                    if ed >= 0 and la >= min_len:
                        head_oh = max(0, head_end - la)
                        _eval_pair(
                            a_rev,
                            b_rev,
                            head_oh,
                            tail_trim_override=lb,
                            head_oh=head_oh,
                            precomputed=(la, lb, ed),
                        )
            pos = clean.find(seed, pos + 1, head_search_end)

    return {
        "rep_len": best_len,
        "identity": best_id,
        "overhang_bp": best_overhang,
        "head_overhang_bp": best_head_oh,
        "tail_overhang_bp": best_tail_oh,
        "tail_trim_bp": best_tail_trim,
    }


def _find_approx_terminal_repeat(
    clean: str,
    *,
    is_inverted: bool,
    min_len: int,
    max_allowed: int,
    max_mismatch_rate: float = 0.03,
    max_overhang: int = 30,
) -> Tuple[int, float, int]:
    """检测含 <=3% 错配/indel 且末端 <=30bp 悬垂的近似 DTR/ITR，返回 (rep_len, identity, overhang_bp)。"""
    detail = _find_approx_terminal_repeat_detail(
        clean,
        is_inverted=is_inverted,
        min_len=min_len,
        max_allowed=max_allowed,
        max_mismatch_rate=max_mismatch_rate,
        max_overhang=max_overhang,
    )
    return int(detail["rep_len"]), float(detail["identity"]), int(detail["overhang_bp"])


def detect_dtr_itr(
    seq: str,
    min_len: int = 20,
    max_ratio: float = 0.25,
    max_mismatch_rate: float = 0.03,
    max_overhang: int = 30,
) -> Dict[str, Any]:
    """扫描基因组首尾直接重复 (DTR) 与反向互补末端重复 (ITR)，精确未命中时自动容错近似检测。"""
    clean = (seq or "").strip().upper()
    n = len(clean)
    if n < min_len * 2:
        return {
            "has_dtr": False,
            "dtr_len": 0,
            "dtr_exact": False,
            "dtr_identity": 0.0,
            "dtr_overhang_bp": 0,
            "dtr_head_overhang_bp": 0,
            "dtr_tail_trim_bp": 0,
            "has_itr": False,
            "itr_len": 0,
            "itr_exact": False,
            "itr_identity": 0.0,
            "itr_overhang_bp": 0,
        }

    max_allowed = int(n * max_ratio)
    dtr_len = 0
    dtr_exact = False
    dtr_identity = 0.0
    dtr_overhang = 0
    dtr_head_overhang = 0
    dtr_tail_trim = 0
    if max_allowed >= min_len:
        seed = clean[:min_len]
        tail_start = max(min_len, n - max_allowed)
        pos = clean.find(seed, tail_start)
        while pos != -1:
            cand_len = n - pos
            if min_len <= cand_len <= max_allowed and clean[:cand_len] == clean[pos:]:
                dtr_len = max(dtr_len, cand_len)
                dtr_exact = True
                dtr_identity = 1.0
                dtr_tail_trim = dtr_len
                break
            pos = clean.find(seed, pos + 1)

    if dtr_len == 0 and max_allowed >= min_len:
        dtr_detail = _find_approx_terminal_repeat_detail(
            clean,
            is_inverted=False,
            min_len=min_len,
            max_allowed=max_allowed,
            max_mismatch_rate=max_mismatch_rate,
            max_overhang=max_overhang,
        )
        dtr_len = int(dtr_detail["rep_len"])
        dtr_identity = float(dtr_detail["identity"])
        dtr_overhang = int(dtr_detail["overhang_bp"])
        dtr_head_overhang = int(dtr_detail["head_overhang_bp"])
        dtr_tail_trim = int(dtr_detail["tail_trim_bp"])

    itr_len = 0
    itr_exact = False
    itr_identity = 0.0
    itr_overhang = 0
    if max_allowed >= min_len:
        seed_rc = _rev_comp(clean[:min_len])
        tail_start = max(min_len, n - max_allowed)
        pos = clean.find(seed_rc, tail_start)
        while pos != -1:
            cand_len = n - pos
            if min_len <= cand_len <= max_allowed and _rev_comp(clean[:cand_len]) == clean[pos:]:
                itr_len = max(itr_len, cand_len)
                itr_exact = True
                itr_identity = 1.0
                break
            pos = clean.find(seed_rc, pos + 1)

    if itr_len == 0 and max_allowed >= min_len:
        itr_len, itr_identity, itr_overhang = _find_approx_terminal_repeat(
            clean,
            is_inverted=True,
            min_len=min_len,
            max_allowed=max_allowed,
            max_mismatch_rate=max_mismatch_rate,
            max_overhang=max_overhang,
        )

    return {
        "has_dtr": dtr_len >= min_len,
        "dtr_len": dtr_len,
        "dtr_exact": dtr_exact,
        "dtr_identity": dtr_identity,
        "dtr_overhang_bp": dtr_overhang,
        "dtr_head_overhang_bp": dtr_head_overhang,
        "dtr_tail_trim_bp": dtr_tail_trim,
        "has_itr": itr_len >= min_len,
        "itr_len": itr_len,
        "itr_exact": itr_exact,
        "itr_identity": itr_identity,
        "itr_overhang_bp": itr_overhang,
    }


def _collect_reads(
    r1: Optional[Path],
    r2: Optional[Path],
    long_reads: Optional[Path],
    max_reads: int = 25000,
) -> Tuple[List[Tuple[str, str]], List[Tuple[str, str]], List[Tuple[str, str]]]:
    sr1: List[Tuple[str, str]] = []
    sr2: List[Tuple[str, str]] = []
    lr: List[Tuple[str, str]] = []
    if r1 and r1.is_file():
        for idx, rec in enumerate(iter_fastq_records(r1)):
            if idx >= max_reads:
                break
            sr1.append((_normalize_read_base_id(rec[0]), rec[1].upper()))
    if r2 and r2.is_file():
        for idx, rec in enumerate(iter_fastq_records(r2)):
            if idx >= max_reads:
                break
            sr2.append((_normalize_read_base_id(rec[0]), rec[1].upper()))
    if long_reads and long_reads.is_file():
        for idx, rec in enumerate(iter_fastq_records(long_reads)):
            if idx >= max_reads:
                break
            lr.append((_normalize_read_base_id(rec[0]), rec[1].upper()))
    return sr1, sr2, lr


def _build_kmer_index(seq: str, k: int = 19) -> Dict[str, List[int]]:
    idx: Dict[str, List[int]] = defaultdict(list)
    for i in range(0, max(0, len(seq) - k + 1)):
        kmer = seq[i : i + k]
        if "N" not in kmer:
            idx[kmer].append(i)
    return idx


def _match_read_against_seq(
    read_seq: str,
    target_seq: str,
    kmer_index: Dict[str, List[int]],
    k: int = 19,
) -> Optional[Tuple[str, int, int]]:
    """使用首/尾种子在参考序列上精确匹配读段，返回 (strand, start_0based, end_0based)。"""
    rlen = len(read_seq)
    if rlen < k + 4 or len(target_seq) < rlen:
        return None

    for strand, q in (("+", read_seq), ("-", _rev_comp(read_seq))):
        offsets = (0, max(0, rlen // 2 - k // 2), max(0, rlen - k))
        candidate_starts: set[int] = set()
        for off in offsets:
            seed = q[off : off + k]
            for hit_pos in kmer_index.get(seed, ()):
                cand_start = hit_pos - off
                if 0 <= cand_start and cand_start + rlen <= len(target_seq):
                    candidate_starts.add(cand_start)
        for st in candidate_starts:
            ref_slice = target_seq[st : st + rlen]
            if ref_slice == q:
                return strand, st, st + rlen
            # 允许 <= 3% 测序碱基差异的近似精确对齐
            mismatches = sum(1 for a, b in zip(ref_slice, q) if a != b)
            if mismatches <= max(2, int(rlen * 0.03)):
                return strand, st, st + rlen
    return None


def _run_minimap2_paf_detailed(
    ref_fasta: Path,
    read_files: List[Path],
    preset: str,
    threads: int,
) -> Optional[List[Tuple[str, int, int, int, str, int, int, str]]]:
    """执行 minimap2 并返回包含查询端起止坐标 (qstart, qend) 的 PAF 元组，用于过滤软剪切。"""
    if not read_files:
        return []
    if os.name == "nt":
        cmd = [
            "wsl",
            "minimap2",
            "-x",
            preset,
            "-c",
            "-t",
            str(threads),
            "--secondary=no",
            to_wsl_path(str(ref_fasta)),
            *[to_wsl_path(str(p)) for p in read_files],
        ]
    else:
        cmd = [
            "minimap2",
            "-x",
            preset,
            "-c",
            "-t",
            str(threads),
            "--secondary=no",
            str(ref_fasta),
            *[str(p) for p in read_files],
        ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception as exc:
        logger.debug("minimap2 执行失败，返回 None: %s", exc)
        return None
    if proc.returncode != 0:
        return None

    alignments: List[Tuple[str, int, int, int, str, int, int, str]] = []
    for line in proc.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) < 11:
            continue
        try:
            qname = _normalize_read_base_id(parts[0])
            qlen = int(parts[1])
            qstart = int(parts[2])
            qend = int(parts[3])
            strand = parts[4]
            tname = parts[5]
            tstart = int(parts[7])
            tend = int(parts[8])
        except ValueError:
            continue
        alignments.append((qname, qlen, qstart, qend, strand, tstart, tend, tname))
    return alignments


def _run_minimap2_paf(
    ref_fasta: Path,
    read_files: List[Path],
    preset: str,
    threads: int,
) -> Optional[List[Tuple[str, int, str, int, int, str]]]:
    detailed = _run_minimap2_paf_detailed(ref_fasta, read_files, preset, threads)
    if detailed is None:
        return None
    return [(qn, ql, st, ts, te, tn) for qn, ql, _qs, _qe, st, ts, te, tn in detailed]


def _resolve_dtr_tail_trim(
    seq_len: int,
    *,
    dtr_len: int = 0,
    dtr_overhang_bp: int = 0,
    dtr_head_overhang_bp: int = 0,
    dtr_tail_trim_bp: int = 0,
) -> int:
    """统一计算安全的尾部 DTR 精确裁剪长度，兼容精确 DTR 与含 indel/悬垂的近似 DTR。"""
    if dtr_tail_trim_bp >= 20 and dtr_tail_trim_bp < seq_len // 2:
        return dtr_tail_trim_bp
    combined = dtr_len + max(0, dtr_overhang_bp) + max(0, dtr_head_overhang_bp)
    if dtr_len >= 20 and combined < seq_len // 2:
        return combined
    if 20 <= dtr_len < seq_len // 2:
        return dtr_len
    return 0


def _trim_dtr_tail(seq: str, trim_bp: int) -> str:
    if 20 <= trim_bp < len(seq) // 2:
        return seq[: len(seq) - trim_bp]
    return seq


def verify_circularity_by_reads(
    contig_seq: str,
    r1: Optional[Path],
    r2: Optional[Path],
    long_reads: Optional[Path],
    *,
    dtr_len: int = 0,
    dtr_overhang_bp: int = 0,
    dtr_head_overhang_bp: int = 0,
    dtr_tail_trim_bp: int = 0,
    threads: int = 0,
    prefer_minimap2: bool = True,
) -> Dict[str, Any]:
    """通过越过整段末端重复的跨断点读段与双端反向跨越对验证环化闭合。"""
    clean_seq = (contig_seq or "").strip().upper()
    trimmed = _resolve_dtr_tail_trim(
        len(clean_seq),
        dtr_len=dtr_len,
        dtr_overhang_bp=dtr_overhang_bp,
        dtr_head_overhang_bp=dtr_head_overhang_bp,
        dtr_tail_trim_bp=dtr_tail_trim_bp,
    )
    core_seq = _trim_dtr_tail(clean_seq, trimmed)
    core_len = len(core_seq)

    if core_len < 400 or (not r1 and not long_reads):
        return {
            "verified_circular": trimmed >= 50,
            "spanning_reads": 0,
            "spanning_pairs": 0,
            "dtr_trimmed_bp": trimmed,
            "core_length_bp": core_len,
            "method": "dtr_only" if trimmed >= 50 else "insufficient_data",
            "evidence_summary": f"检测到 {trimmed} bp DTR" if trimmed >= 50 else "缺少可回帖测序读段",
        }

    flank = min(1000, core_len // 3)
    # 存在末端 DTR 时，物理线性分子已天然携带 Body|DTR 交界；
    # 必须检验读段同时越过 Body 尾端与整段 DTR 进入左端 Body，才能证实真实环化。
    junc_right_need = min(core_len // 2, trimmed + flank) if trimmed >= 20 else flank
    junction_seq = core_seq[core_len - flank :] + core_seq[:junc_right_need]
    junc_left_cut = flank - 20
    junc_right_cut = (flank + trimmed + 20) if trimmed >= 20 else (flank + 20)
    body_start = trimmed if (trimmed >= 20 and trimmed < core_len // 3) else 0

    spanning_reads = 0
    spanning_pairs = 0
    direct_span_ids: set[str] = set()
    junc_bd_plus_ids: set[str] = set()
    bd_right_cut = flank + 20
    method = "kmer_builtin"

    safe_threads = get_safe_cpu_budget(requested=threads, reserve_cores=2)
    use_mm2 = prefer_minimap2 and _check_minimap2_available()

    if use_mm2:
        with tempfile.TemporaryDirectory(prefix="phage_circ_") as tmp_dir:
            tmp_path = Path(tmp_dir)
            # 拆分为独立参考 FASTA 分别比对，避免同库 --secondary=no 导致 junction 与 core 自抢比对
            junc_ref_fa = tmp_path / "junction_ref.fasta"
            core_ref_fa = tmp_path / "core_ref.fasta"
            junc_ref_fa.write_text(f">junction\n{junction_seq}\n", encoding="utf-8")
            core_ref_fa.write_text(f">core\n{core_seq}\n", encoding="utf-8")
            sr_files = [p for p in (r1, r2) if p and p.is_file()]
            junc_alns: List[Tuple[str, int, str, int, int, str]] = []
            core_alns: List[Tuple[str, int, str, int, int, str]] = []
            mm2_ok = True
            if sr_files:
                alns_j = _run_minimap2_paf(junc_ref_fa, sr_files, "sr", safe_threads)
                alns_c = _run_minimap2_paf(core_ref_fa, sr_files, "sr", safe_threads)
                if alns_j is None or alns_c is None:
                    mm2_ok = False
                else:
                    junc_alns.extend(alns_j)
                    core_alns.extend(alns_c)
            if mm2_ok and long_reads and long_reads.is_file():
                alns_jl = _run_minimap2_paf(junc_ref_fa, [long_reads], "map-ont", safe_threads)
                alns_cl = _run_minimap2_paf(core_ref_fa, [long_reads], "map-ont", safe_threads)
                if alns_jl is None or alns_cl is None:
                    mm2_ok = False
                else:
                    junc_alns.extend(alns_jl)
                    core_alns.extend(alns_cl)
            if mm2_ok:
                method = "minimap2"
                for qname, _qlen, strand, ts, te, _tname in junc_alns:
                    if ts <= junc_left_cut and te >= junc_right_cut:
                        spanning_reads += 1
                        direct_span_ids.add(qname)
                    elif trimmed >= 20 and strand == "+" and ts <= junc_left_cut and te >= bd_right_cut:
                        junc_bd_plus_ids.add(qname)
                per_pair_hits: Dict[str, List[Tuple[str, int, int]]] = defaultdict(list)
                for qname, _qlen, strand, ts, te, _tname in core_alns:
                    per_pair_hits[qname].append((strand, ts, te))
                for qname, hits in per_pair_hits.items():
                    has_tail_plus = any(s == "+" and te >= core_len - 1000 for s, _ts, te in hits)
                    has_head_minus = any(
                        s == "-" and ts >= body_start and ts <= body_start + 1000
                        for s, ts, _te in hits
                    )
                    if (has_tail_plus or qname in junc_bd_plus_ids) and has_head_minus:
                        spanning_pairs += 1
                        if qname in junc_bd_plus_ids and qname not in direct_span_ids:
                            spanning_reads += 1
            else:
                use_mm2 = False

    if not use_mm2:
        sr1, sr2, lr = _collect_reads(r1, r2, long_reads)
        junc_idx = _build_kmer_index(junction_seq, k=19)
        core_idx = _build_kmer_index(core_seq, k=19)
        pair_core_pos: Dict[str, List[Tuple[str, int, int]]] = defaultdict(list)

        for rid, seq in (*sr1, *sr2, *lr):
            m_junc = _match_read_against_seq(seq, junction_seq, junc_idx, k=19)
            if m_junc is not None:
                j_strand, js, je = m_junc
                if js <= junc_left_cut and je >= junc_right_cut:
                    spanning_reads += 1
                    direct_span_ids.add(rid)
                    continue
                if trimmed >= 20 and j_strand == "+" and js <= junc_left_cut and je >= bd_right_cut:
                    junc_bd_plus_ids.add(rid)
            m_core = _match_read_against_seq(seq, core_seq, core_idx, k=19)
            if m_core is not None:
                pair_core_pos[rid].append(m_core)

        for rid, hits in pair_core_pos.items():
            has_tail_plus = any(s == "+" and te >= core_len - 1000 for s, _ts, te in hits)
            has_head_minus = any(
                s == "-" and ts >= body_start and ts <= body_start + 1000
                for s, ts, _te in hits
            )
            if (has_tail_plus or rid in junc_bd_plus_ids) and has_head_minus:
                spanning_pairs += 1
                if rid in junc_bd_plus_ids and rid not in direct_span_ids:
                    spanning_reads += 1

    # 存在测序读段输入时，禁止在零跨断点支持下仅凭 DTR 强判环化闭环
    verified = (
        spanning_reads >= 3
        or (spanning_reads >= 1 and spanning_pairs >= 2)
        or (trimmed >= 50 and (spanning_reads >= 1 or spanning_pairs >= 1))
    )
    if trimmed >= 50 and spanning_reads == 0 and spanning_pairs == 0:
        method = "dtr_unverified"
        summary = f"存在测序读段但无跨断点读段或双端跨越对支持，{trimmed} bp DTR 环化未证实"
    else:
        summary = (
            f"跨断点直接读段 {spanning_reads} 条，双端跨越对 {spanning_pairs} 对"
            + (f"，识别并待裁剪 DTR {trimmed} bp" if trimmed else "")
        )
    return {
        "verified_circular": verified,
        "spanning_reads": spanning_reads,
        "spanning_pairs": spanning_pairs,
        "dtr_trimmed_bp": trimmed,
        "core_length_bp": core_len,
        "method": method,
        "evidence_summary": summary,
    }


def _compute_peak_stats(counts: List[int]) -> Tuple[int, Optional[int], float]:
    if not counts:
        return 0, None, 0.0
    max_val = max(counts)
    if max_val == 0:
        return 0, None, 0.0
    max_pos = counts.index(max_val)
    mean_val = sum(counts) / len(counts)
    tau = max_val / max(mean_val, 1e-6)
    return max_val, max_pos, round(tau, 2)


def _circular_distance(pos_a: int, pos_b: int, length: int) -> int:
    diff = abs(pos_a - pos_b)
    return min(diff, max(0, length - diff))


def _poisson_sf(k: int, lam: float) -> float:
    """计算单侧泊松上尾概率 P(X >= k | lambda)，使用对数域递推避免相减消元。"""
    if k <= 0:
        return 1.0
    if lam <= 0.0:
        return 0.0
    if k <= lam:
        return 1.0
    log_lam = math.log(lam)
    log_term = -lam + k * log_lam - math.lgamma(k + 1)
    if log_term < -745.0:
        return 0.0
    term = math.exp(log_term)
    total = term
    i = k + 1
    while i < k + 500:
        term *= lam / i
        total += term
        if term <= total * 1e-12:
            break
        i += 1
    return min(1.0, max(0.0, total))


def _bonferroni_poisson_sf(k: int, lam: float, num_tests: int) -> float:
    """对全基因组单碱基 5' 峰执行 Bonferroni 校正的泊松显著性 p 值。"""
    raw_p = _poisson_sf(k, lam)
    return min(1.0, raw_p * max(1, num_tests))


def _is_approx_dtr_tail(seq: str, tail_trim_bp: int) -> bool:
    """核验 seq 首尾确实存在 tail_trim_bp 对应的近似重复，防止误裁单倍体核心序列。"""
    n = len(seq)
    if not (20 <= tail_trim_bp < n // 2):
        return False
    check_len = min(40, tail_trim_bp)
    head = seq[:check_len]
    tail_st = n - tail_trim_bp
    tail_prefix = seq[tail_st : tail_st + check_len]
    if len(tail_prefix) < check_len:
        return False
    matches = sum(1 for a, b in zip(head, tail_prefix) if a == b)
    if (matches / check_len) >= 0.85:
        return True
    max_ed = max(3, int(check_len * 0.15))
    ed, _ts, _te = _align_hw_edit_distance(
        head,
        seq[tail_st : min(n, tail_st + check_len + 4)],
        max_ed,
    )
    return ed >= 0


def _compute_interval_cov_stats(cov: Sequence[int], start_pos: int, end_pos: int) -> Tuple[float, float, float]:
    """计算环状有向区间 [start_pos, end_pos] 的平均覆盖度、全基因组均值与比值。"""
    n = len(cov)
    if n == 0:
        return 0.0, 0.0, 0.0
    genome_sum = sum(cov)
    genome_mean = genome_sum / n
    if genome_mean <= 0.0:
        return 0.0, 0.0, 0.0
    s = start_pos % n
    e = end_pos % n
    if s <= e:
        span_sum = sum(cov[s : e + 1])
        span_len = e - s + 1
    else:
        span_sum = sum(cov[s:]) + sum(cov[: e + 1])
        span_len = (n - s) + (e + 1)
    dtr_mean = span_sum / max(1, span_len)
    return dtr_mean, genome_mean, dtr_mean / genome_mean


def _collect_packaging_signals(
    eval_seq: str,
    r1: Optional[Path],
    r2: Optional[Path],
    long_reads: Optional[Path],
    *,
    threads: int,
    prefer_minimap2: bool,
) -> Tuple[List[int], List[int], List[int], int]:
    """回帖读段并统计过滤软剪切后的正负链 5' 起始计数与单碱基覆盖度。"""
    eval_n = len(eval_seq)
    fwd_starts = [0] * eval_n
    rev_starts = [0] * eval_n
    cov_diff = [0] * (eval_n + 1)
    mapped_reads = 0

    safe_threads = get_safe_cpu_budget(requested=threads, reserve_cores=2)
    use_mm2 = prefer_minimap2 and _check_minimap2_available()

    if use_mm2:
        with tempfile.TemporaryDirectory(prefix="phage_pkg_") as tmp_dir:
            ref_fa = Path(tmp_dir) / "pkg_ref.fasta"
            ref_fa.write_text(f">phage\n{eval_seq}\n", encoding="utf-8")
            sr_files = [p for p in (r1, r2) if p and p.is_file()]
            all_alns: List[Tuple[str, int, int, int, str, int, int, str]] = []
            mm2_ok = True
            if sr_files:
                alns = _run_minimap2_paf_detailed(ref_fa, sr_files, "sr", safe_threads)
                if alns is None:
                    mm2_ok = False
                else:
                    all_alns.extend(alns)
            if mm2_ok and long_reads and long_reads.is_file():
                alns_lr = _run_minimap2_paf_detailed(ref_fa, [long_reads], "map-ont", safe_threads)
                if alns_lr is None:
                    mm2_ok = False
                else:
                    all_alns.extend(alns_lr)
            if mm2_ok:
                for _qname, qlen, qstart, qend, strand, ts, te, _tname in all_alns:
                    if te <= ts:
                        continue
                    mapped_reads += 1
                    c_lo = max(0, ts)
                    c_hi = min(eval_n, te)
                    if c_hi > c_lo:
                        cov_diff[c_lo] += 1
                        cov_diff[c_hi] -= 1
                    # 严格过滤软剪切：仅计入完整延伸至 5' 末端的真实物理起始点
                    if strand == "+" and qstart == 0 and 0 <= ts < eval_n:
                        fwd_starts[ts] += 1
                    elif strand == "-" and qend == qlen and 0 < te <= eval_n:
                        rev_starts[te - 1] += 1
            else:
                use_mm2 = False

    if not use_mm2:
        sr1, sr2, lr = _collect_reads(r1, r2, long_reads)
        core_idx = _build_kmer_index(eval_seq, k=19)
        for _rid, seq in (*sr1, *sr2, *lr):
            hit = _match_read_against_seq(seq, eval_seq, core_idx, k=19)
            if hit is None:
                continue
            strand, ts, te = hit
            mapped_reads += 1
            c_lo = max(0, ts)
            c_hi = min(eval_n, te)
            if c_hi > c_lo:
                cov_diff[c_lo] += 1
                cov_diff[c_hi] -= 1
            # k-mer 全长精确/低错配匹配无软剪切，首尾即为真实 5' 端
            if strand == "+" and 0 <= ts < eval_n:
                fwd_starts[ts] += 1
            elif strand == "-" and 0 < te <= eval_n:
                rev_starts[te - 1] += 1

    cov = [0] * eval_n
    running = 0
    for i in range(eval_n):
        running += cov_diff[i]
        cov[i] = running
    return fwd_starts, rev_starts, cov, mapped_reads


def _build_unknown_packaging(
    *,
    dtr_len: int,
    itr_len: int,
    mapped_reads: int,
    rationale: str,
    tau_fwd: float = 0.0,
    tau_rev: float = 0.0,
    p_fwd_adj: float = 1.0,
    p_rev_adj: float = 1.0,
    fwd_peak_pos: Optional[int] = None,
    rev_peak_pos: Optional[int] = None,
    peak_distance: Optional[int] = None,
    dtr_cov_ratio: float = 0.0,
) -> Dict[str, Any]:
    return {
        "strategy": "unknown",
        "confidence": "low",
        "tau_fwd": tau_fwd,
        "tau_rev": tau_rev,
        "p_fwd_adj": round(p_fwd_adj, 6),
        "p_rev_adj": round(p_rev_adj, 6),
        "fwd_peak_pos": fwd_peak_pos,
        "rev_peak_pos": rev_peak_pos,
        "peak_distance": peak_distance,
        "dtr_len": dtr_len,
        "dtr_cov_ratio": round(dtr_cov_ratio, 2),
        "itr_len": itr_len,
        "mapped_reads": mapped_reads,
        "rationale": rationale,
    }


def infer_packaging_strategy(
    contig_seq: str,
    r1: Optional[Path],
    r2: Optional[Path],
    long_reads: Optional[Path],
    *,
    dtr_info: Dict[str, Any],
    circular_info: Dict[str, Any],
    threads: int = 0,
    prefer_minimap2: bool = True,
) -> Dict[str, Any]:
    """基于 PhageTerm 物理读段 5' 起始峰与局部泊松检验，区分真实 DTR / cos / pac / headful / unknown。"""
    clean_seq = (contig_seq or "").strip().upper()
    n = len(clean_seq)
    dtr_len = int(dtr_info.get("dtr_len") or 0)
    itr_len = int(dtr_info.get("itr_len") or 0)

    if n < 200 or (not r1 and not long_reads):
        rationale = (
            f"检测到 {dtr_len} bp 末端重复但缺少可用测序读段证据，无法排除组装伪重叠"
            if dtr_len >= 50
            else "缺少可用原始读段，无法统计 5' 起始端峰度分布"
        )
        return _build_unknown_packaging(
            dtr_len=dtr_len,
            itr_len=itr_len,
            mapped_reads=0,
            rationale=rationale,
        )

    # 若传入序列自身仍携带实测尾部重复，先在去冗余单倍体核心上回帖以还原真实 DTR 2x 覆盖信号
    cand_trim = _resolve_dtr_tail_trim(
        n,
        dtr_len=dtr_len,
        dtr_overhang_bp=int(dtr_info.get("dtr_overhang_bp") or 0),
        dtr_tail_trim_bp=int(circular_info.get("dtr_trimmed_bp") or dtr_info.get("dtr_tail_trim_bp") or 0),
    )
    eval_seq = _trim_dtr_tail(clean_seq, cand_trim) if _is_approx_dtr_tail(clean_seq, cand_trim) else clean_seq
    eval_n = len(eval_seq)

    # 中点循环旋转参考后再回帖，使原位于线形边界 0 与 L-1 的 DTR/cos 末端移至参考中段，
    # 防止负链 5' 起始峰与 DTR 2x 覆盖平台被参考边界截断归零。
    rot_shift = eval_n // 2
    rot_seq = eval_seq[rot_shift:] + eval_seq[:rot_shift]
    rot_fwd, rot_rev, rot_cov, mapped_reads = _collect_packaging_signals(
        rot_seq,
        r1,
        r2,
        long_reads,
        threads=threads,
        prefer_minimap2=prefer_minimap2,
    )
    tail_len = eval_n - rot_shift
    fwd_starts = rot_fwd[tail_len:] + rot_fwd[:tail_len]
    rev_starts = rot_rev[tail_len:] + rot_rev[:tail_len]
    cov = rot_cov[tail_len:] + rot_cov[:tail_len]

    if mapped_reads < 10:
        rationale = (
            f"有效回帖读段仅 {mapped_reads} 条 (<10)，虽有 {dtr_len} bp 末端重复但统计效力不足"
            if dtr_len >= 50
            else f"有效回帖读段仅 {mapped_reads} 条 (<10)，统计效力不足"
        )
        return _build_unknown_packaging(
            dtr_len=dtr_len,
            itr_len=itr_len,
            mapped_reads=mapped_reads,
            rationale=rationale,
        )

    f_max, f_pos, tau_fwd = _compute_peak_stats(fwd_starts)
    r_max, r_pos, tau_rev = _compute_peak_stats(rev_starts)
    fwd_lam = sum(fwd_starts) / eval_n
    rev_lam = sum(rev_starts) / eval_n
    p_fwd_adj = _bonferroni_poisson_sf(f_max, fwd_lam, eval_n)
    p_rev_adj = _bonferroni_poisson_sf(r_max, rev_lam, eval_n)
    peak_dist = _circular_distance(f_pos, r_pos, eval_n) if (f_pos is not None and r_pos is not None) else None

    has_fwd_peak = f_max >= 5 and tau_fwd >= 5.0 and p_fwd_adj < 0.01
    has_rev_peak = r_max >= 5 and tau_rev >= 5.0 and p_rev_adj < 0.01

    if has_fwd_peak and has_rev_peak and f_pos is not None and r_pos is not None and peak_dist is not None:
        if peak_dist <= 25:
            return {
                "strategy": "cos",
                "confidence": "high",
                "tau_fwd": tau_fwd,
                "tau_rev": tau_rev,
                "p_fwd_adj": round(p_fwd_adj, 6),
                "p_rev_adj": round(p_rev_adj, 6),
                "fwd_peak_pos": f_pos,
                "rev_peak_pos": r_pos,
                "peak_distance": peak_dist,
                "dtr_len": dtr_len,
                "dtr_cov_ratio": 0.0,
                "itr_len": itr_len,
                "mapped_reads": mapped_reads,
                "rationale": (
                    f"正负链 5' 均检出泊松显著起始峰 (tau_fwd={tau_fwd}, tau_rev={tau_rev}) "
                    f"且峰距 {peak_dist} bp <= 25 bp"
                ),
            }

        # 沿正方向 f_pos -> r_pos 评估物理 DTR 区间是否呈约 2x (>=1.6x 全基因组均值) 覆盖富集
        dtr_span = ((r_pos - f_pos) % eval_n) + 1
        dtr_cov_mean, genome_cov_mean, dtr_cov_ratio = _compute_interval_cov_stats(cov, f_pos, r_pos)
        if 25 < dtr_span <= eval_n // 2 and genome_cov_mean > 0.0 and dtr_cov_ratio >= 1.6:
            return {
                "strategy": "DTR",
                "confidence": "high",
                "tau_fwd": tau_fwd,
                "tau_rev": tau_rev,
                "p_fwd_adj": round(p_fwd_adj, 6),
                "p_rev_adj": round(p_rev_adj, 6),
                "fwd_peak_pos": f_pos,
                "rev_peak_pos": r_pos,
                "peak_distance": peak_dist,
                "dtr_len": dtr_len,
                "inferred_dtr_len": dtr_span,
                "dtr_cov_mean": round(dtr_cov_mean, 2),
                "genome_cov_mean": round(genome_cov_mean, 2),
                "dtr_cov_ratio": round(dtr_cov_ratio, 2),
                "itr_len": itr_len,
                "mapped_reads": mapped_reads,
                "rationale": (
                    f"双链 5' 显著起始峰相距 {dtr_span} bp (>25 bp) 且区间覆盖度为全基因组均值 "
                    f"{dtr_cov_ratio:.2f}x (>=1.6x)，证实真实 DTR 包装"
                ),
            }

        return {
            "strategy": "unknown",
            "confidence": "low",
            "tau_fwd": tau_fwd,
            "tau_rev": tau_rev,
            "p_fwd_adj": round(p_fwd_adj, 6),
            "p_rev_adj": round(p_rev_adj, 6),
            "fwd_peak_pos": f_pos,
            "rev_peak_pos": r_pos,
            "peak_distance": peak_dist,
            "dtr_len": dtr_len,
            "dtr_cov_ratio": round(dtr_cov_ratio, 2),
            "itr_len": itr_len,
            "mapped_reads": mapped_reads,
            "rationale": (
                f"双链 5' 峰相距 {peak_dist} bp (>25 bp) 但区间覆盖度倍比仅 {dtr_cov_ratio:.2f}x (<1.6x)，"
                "未能证实真实 DTR"
            ),
        }

    fwd_only_pac = has_fwd_peak and (not has_rev_peak) and (r_max < 5 or p_rev_adj >= 0.05)
    rev_only_pac = has_rev_peak and (not has_fwd_peak) and (f_max < 5 or p_fwd_adj >= 0.05)
    if fwd_only_pac or rev_only_pac:
        return {
            "strategy": "pac",
            "confidence": "high",
            "tau_fwd": tau_fwd,
            "tau_rev": tau_rev,
            "p_fwd_adj": round(p_fwd_adj, 6),
            "p_rev_adj": round(p_rev_adj, 6),
            "fwd_peak_pos": f_pos,
            "rev_peak_pos": r_pos,
            "peak_distance": peak_dist,
            "dtr_len": dtr_len,
            "dtr_cov_ratio": 0.0,
            "itr_len": itr_len,
            "mapped_reads": mapped_reads,
            "rationale": (
                f"仅单链存在泊松显著 5' 起始切割峰 (f_max={f_max}, tau_fwd={tau_fwd}; "
                f"r_max={r_max}, tau_rev={tau_rev})，符合 pac 位点特异性切入特征"
            ),
        }

    is_circ = bool(circular_info.get("verified_circular", False))
    no_sharp_peak = (not has_fwd_peak) and (not has_rev_peak)
    if no_sharp_peak and (max(tau_fwd, tau_rev) < 5.0 or max(f_max, r_max) < 5) and mapped_reads >= 20 and is_circ:
        return {
            "strategy": "headful",
            "confidence": "medium",
            "tau_fwd": tau_fwd,
            "tau_rev": tau_rev,
            "p_fwd_adj": round(p_fwd_adj, 6),
            "p_rev_adj": round(p_rev_adj, 6),
            "fwd_peak_pos": f_pos,
            "rev_peak_pos": r_pos,
            "peak_distance": peak_dist,
            "dtr_len": dtr_len,
            "dtr_cov_ratio": 0.0,
            "itr_len": itr_len,
            "mapped_reads": mapped_reads,
            "rationale": (
                f"环状闭环验证通过且 5' 起始端分布均匀平坦 (max_tau={max(tau_fwd, tau_rev)})，"
                "符合满头 (headful) 随机切割包装"
            ),
        }

    return {
        "strategy": "unknown",
        "confidence": "low",
        "tau_fwd": tau_fwd,
        "tau_rev": tau_rev,
        "p_fwd_adj": round(p_fwd_adj, 6),
        "p_rev_adj": round(p_rev_adj, 6),
        "fwd_peak_pos": f_pos,
        "rev_peak_pos": r_pos,
        "peak_distance": peak_dist,
        "dtr_len": dtr_len,
        "dtr_cov_ratio": 0.0,
        "itr_len": itr_len,
        "mapped_reads": mapped_reads,
        "rationale": f"未达到明确包装分型阈值 (tau_fwd={tau_fwd}, tau_rev={tau_rev}, circ={is_circ})",
    }


def _find_wsl_or_native_bin(bin_name: str) -> Optional[str]:
    found = shutil.which(bin_name)
    if found:
        return found
    if os.name == "nt":
        try:
            res = subprocess.run(
                ["wsl", "which", bin_name],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if res.returncode == 0 and res.stdout.strip():
                return f"wsl:{res.stdout.strip()}"
        except Exception as exc:
            logger.debug("探测 WSL 工具 %s 失败: %s", bin_name, exc)
            return None
    return None


def _score_terl_orfs_by_motif(orfs: Sequence[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """离线正则兜底打分：排除 Helicase/AAA+ ATPase 等非 TerL 注解，结合典型长度与 Walker A/B 间距评分。"""
    best_score = -1.0
    best_orf: Optional[Dict[str, Any]] = None
    for orf in orfs:
        ann = str(orf.get("annotation") or "")
        has_terl_pos = bool(ann and _TERL_POSITIVE_RE.search(ann))
        if ann and _NON_TERL_EXCLUDE_RE.search(ann) and not has_terl_pos:
            continue
        aa_len = int(orf.get("aa_len") or len(str(orf.get("aa") or "")))
        if not (350 <= aa_len <= 850):
            continue
        aa_seq = str(orf.get("aa") or "")
        # Walker A 典型位于 N 端 ATPase 结构域
        wa = _WALKER_A_RE.search(aa_seq[: int(aa_len * 0.55)])
        if not wa:
            continue
        wb = _WALKER_B_RE.search(aa_seq[wa.end() : min(aa_len, wa.end() + 250)])
        if not wb:
            continue
        wb_gap = wb.start()
        if wb_gap < 40:
            continue

        score = 0.0
        if 450 <= aa_len <= 680:
            score += 2.0
        elif 400 <= aa_len <= 750:
            score += 1.0
        else:
            score += 0.5

        if wa.start() <= int(aa_len * 0.45):
            score += 2.0
        else:
            score += 1.0

        if 70 <= wb_gap <= 180:
            score += 3.0
        elif 40 <= wb_gap <= 240:
            score += 1.5

        if has_terl_pos:
            score += 3.0

        if score > best_score:
            best_score = score
            cand = dict(orf)
            cand["score"] = round(score, 2)
            best_orf = cand
    return best_orf


def locate_terl_start(
    contig_seq: str,
    *,
    project_root: Optional[Path] = None,
    threads: int = 0,
    orf_annotations: Optional[Dict[str, str]] = None,
    circular: bool = True,
) -> Optional[Dict[str, Any]]:
    """通过 Pyrodigal + TerL PHROG HMM (优先) 或 Walker A/B 基序识别 TerL，环状序列采用双相位扫描防止跨起点 0 漏检。"""
    clean_seq = (contig_seq or "").strip().upper()
    core_len = len(clean_seq)
    if core_len < 1200:
        return None

    try:
        import pyrodigal
    except ImportError:
        return None

    wrap_len = min(3000, core_len) if circular else 0
    scan_seq = (clean_seq + clean_seq[:wrap_len]) if wrap_len > 0 else clean_seq

    finder = pyrodigal.GeneFinder(meta=True)
    genes = finder.find_genes(scan_seq.encode("ascii", errors="ignore"))
    orfs: List[Dict[str, Any]] = []
    for idx, g in enumerate(genes, start=1):
        raw_start = max(0, g.begin - 1)
        raw_end = min(len(scan_seq), g.end)
        # 跳过完全落在附加双相位副本区的镜像 ORF，保留跨越线性起点 0 的完整 ORF
        if raw_start >= core_len:
            continue
        aa = g.translate().rstrip("*")
        if not aa:
            continue
        oid = f"orf_{idx}"
        wraps_origin = raw_end > core_len
        mapped_start = raw_start % core_len
        mapped_end = raw_end % core_len if wraps_origin else min(core_len, raw_end)
        orfs.append({
            "id": oid,
            "start": mapped_start,
            "end": mapped_end,
            "strand": "+" if g.strand == 1 else "-",
            "aa": aa,
            "aa_len": len(aa),
            "annotation": (orf_annotations or {}).get(oid, ""),
            "wraps_origin": wraps_origin,
        })

    if not orfs:
        return None

    root = project_root or Path(__file__).resolve().parents[3]
    terl_hmm = root / "results" / "phylo" / "cache" / "terl_phrogs.hmm"
    hmmsearch_bin = _find_wsl_or_native_bin("hmmsearch")
    safe_threads = get_safe_cpu_budget(requested=threads, reserve_cores=2)

    if terl_hmm.is_file() and hmmsearch_bin:
        with tempfile.TemporaryDirectory(prefix="terl_scan_") as tmp_dir:
            tp = Path(tmp_dir)
            faa_path = tp / "orfs.faa"
            tbl_path = tp / "terl_hits.tbl"
            faa_path.write_text(
                "".join(f">{o['id']}\n{o['aa']}\n" for o in orfs),
                encoding="utf-8",
            )
            if hmmsearch_bin.startswith("wsl:"):
                cmd = [
                    "wsl",
                    "hmmsearch",
                    "--cpu",
                    str(safe_threads),
                    "-E",
                    "1e-5",
                    "--tblout",
                    to_wsl_path(str(tbl_path)),
                    to_wsl_path(str(terl_hmm)),
                    to_wsl_path(str(faa_path)),
                ]
            else:
                cmd = [
                    hmmsearch_bin,
                    "--cpu",
                    str(safe_threads),
                    "-E",
                    "1e-5",
                    "--tblout",
                    str(tbl_path),
                    str(terl_hmm),
                    str(faa_path),
                ]
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=60,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if proc.returncode == 0 and tbl_path.is_file():
                    orf_map = {o["id"]: o for o in orfs}
                    best_hit: Optional[Tuple[float, Dict[str, Any]]] = None
                    for line in tbl_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                        if not line or line.startswith("#"):
                            continue
                        parts = line.split()
                        if len(parts) < 6:
                            continue
                        tid = parts[0]
                        try:
                            score = float(parts[5])
                        except ValueError:
                            continue
                        cand = orf_map.get(tid)
                        if cand and (best_hit is None or score > best_hit[0]):
                            best_hit = (score, cand)
                    if best_hit is not None:
                        _, hit_orf = best_hit
                        return {
                            "start": hit_orf["start"],
                            "end": hit_orf["end"],
                            "strand": hit_orf["strand"],
                            "method": "terl_phrog_hmm",
                            "score": best_hit[0],
                            "wraps_origin": bool(hit_orf.get("wraps_origin", False)),
                        }
            except Exception as exc:
                logger.debug("hmmsearch TerL 扫描异常，回退保守基序探测: %s", exc)

    best_motif = _score_terl_orfs_by_motif(orfs)
    if best_motif is not None:
        return {
            "start": best_motif["start"],
            "end": best_motif["end"],
            "strand": best_motif["strand"],
            "method": "walker_motif_fallback",
            "score": float(best_motif["score"]),
            "wraps_origin": bool(best_motif.get("wraps_origin", False)),
        }
    return None


def _run_dnaapler_cli(
    input_fasta: Path,
    output_fasta: Path,
    threads: int,
) -> bool:
    dnaapler_bin = _find_wsl_or_native_bin("dnaapler")
    if not dnaapler_bin:
        return False
    safe_threads = get_safe_cpu_budget(requested=threads, reserve_cores=2)
    with tempfile.TemporaryDirectory(prefix="dnaapler_run_") as tmp_dir:
        out_dir = Path(tmp_dir) / "out"
        if dnaapler_bin.startswith("wsl:"):
            cmd = [
                "wsl",
                "dnaapler",
                "phage",
                "-i",
                to_wsl_path(str(input_fasta)),
                "-o",
                to_wsl_path(str(out_dir)),
                "-p",
                "phage",
                "-t",
                str(safe_threads),
                "-f",
            ]
        else:
            cmd = [
                dnaapler_bin,
                "phage",
                "-i",
                str(input_fasta),
                "-o",
                str(out_dir),
                "-p",
                "phage",
                "-t",
                str(safe_threads),
                "-f",
            ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=240,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            cand_fa = out_dir / "phage_reoriented.fasta"
            if proc.returncode == 0 and cand_fa.is_file() and cand_fa.stat().st_size > 0:
                shutil.copyfile(cand_fa, output_fasta)
                return True
        except Exception as exc:
            logger.debug("dnaapler 执行失败，回退内置 TerL 旋转器: %s", exc)
    return False


def reorient_genome_to_terl(
    input_fasta: Path,
    output_fasta: Path,
    *,
    circular_flags: Optional[Dict[str, bool]] = None,
    dtr_lengths: Optional[Dict[str, int]] = None,
    dtr_overhangs: Optional[Dict[str, int]] = None,
    packaging_info: Optional[Dict[str, Any]] = None,
    packaging_by_contig: Optional[Dict[str, Dict[str, Any]]] = None,
    prefer_dnaapler: bool = True,
    threads: int = 0,
    project_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """将验证为环状的噬菌体 Contig 先精确裁剪 DTR 再调用 dnaapler 或内置 TerL 旋转至规范起点 1。"""
    records = _read_fasta(input_fasta)
    circular_flags = circular_flags or {}
    dtr_lengths = dtr_lengths or {}
    dtr_overhangs = dtr_overhangs or {}
    packaging_by_contig = packaging_by_contig or {}
    output_fasta.parent.mkdir(parents=True, exist_ok=True)

    if not records:
        output_fasta.write_text("", encoding="utf-8")
        return {"rotated_contigs": 0, "method": "none", "details": []}

    def _get_trimmed_core(cid: str, seq: str) -> Tuple[str, int]:
        trim_bp = _resolve_dtr_tail_trim(
            len(seq),
            dtr_len=int(dtr_lengths.get(cid, 0) or 0),
            dtr_overhang_bp=int(dtr_overhangs.get(cid, 0) or 0),
        )
        return _trim_dtr_tail(seq, trim_bp), trim_bp

    # 严格过滤：仅将闭环 contig 送入 dnaapler；先完成 DTR 精确裁剪再旋转，避免互斥跳过 dnaapler
    circular_trimmed: List[Tuple[str, str, str, int]] = []
    for cid, h, s in records:
        if circular_flags.get(cid, False):
            core, trim_bp = _get_trimmed_core(cid, s)
            circular_trimmed.append((cid, h, core, trim_bp))

    if prefer_dnaapler and circular_trimmed:
        with tempfile.TemporaryDirectory(prefix="dnaapler_circ_") as tmp_dir:
            tp = Path(tmp_dir)
            circ_in = tp / "circular_only.fasta"
            circ_out = tp / "circular_reoriented.fasta"
            circ_in.write_text(_format_fasta([(h, core) for _cid, h, core, _tb in circular_trimmed]), encoding="utf-8")
            if _run_dnaapler_cli(circ_in, circ_out, threads):
                reor_map = {cid: (h, s) for cid, h, s in _read_fasta(circ_out)}
                trim_map = {cid: tb for cid, _h, _core, tb in circular_trimmed}
                out_records: List[Tuple[str, str]] = []
                details: List[Dict[str, Any]] = []
                rotated_count = 0
                for cid, full_header, seq in records:
                    if circular_flags.get(cid, False) and cid in reor_map:
                        nh, ns = reor_map[cid]
                        out_records.append((nh, ns))
                        rotated_count += 1
                        details.append({
                            "contig": cid,
                            "rotated": True,
                            "method": "dnaapler",
                            "status": "dnaapler_reoriented",
                            "dtr_trimmed_bp": trim_map.get(cid, 0),
                        })
                    else:
                        # 未证实环化的线性 contig 原样输出完整序列，不得擅自裁尾物理 DTR
                        out_records.append((full_header, seq))
                        details.append({
                            "contig": cid,
                            "rotated": False,
                            "reason": "non_circular",
                            "dtr_trimmed_bp": 0,
                        })
                tmp_out = output_fasta.with_name(f"{output_fasta.name}.tmp.{os.getpid()}")
                tmp_out.write_text(_format_fasta(out_records), encoding="utf-8")
                os.replace(tmp_out, output_fasta)
                return {
                    "rotated_contigs": rotated_count,
                    "method": "dnaapler",
                    "details": details,
                }

    out_records = []
    details = []
    rotated_count = 0

    for cid, full_header, seq in records:
        core, dtr_trim = _get_trimmed_core(cid, seq)
        is_circ = circular_flags.get(cid, False)

        if not is_circ:
            out_records.append((full_header, seq))
            details.append({"contig": cid, "rotated": False, "reason": "non_circular", "dtr_trimmed_bp": 0})
            continue

        terl = locate_terl_start(core, project_root=project_root, threads=threads, circular=True)
        if terl is not None:
            st = int(terl["start"]) % len(core)
            en = int(terl["end"]) % len(core)
            strand = str(terl["strand"])
            if strand == "-":
                rc_core = _rev_comp(core)
                new_st = (len(core) - en) % len(core)
                rotated_seq = rc_core[new_st:] + rc_core[:new_st]
                tag = "reoriented=terl_minus_rc"
            else:
                rotated_seq = core[st:] + core[:st]
                tag = "reoriented=terl_plus"
            new_header = f"{full_header} {tag}"
            out_records.append((new_header, rotated_seq))
            rotated_count += 1
            details.append({
                "contig": cid,
                "rotated": True,
                "method": terl.get("method", "terl"),
                "strand": strand,
                "offset_bp": st,
                "dtr_trimmed_bp": dtr_trim,
            })
            continue

        # 多 contig 传入 packaging_by_contig 时严格按 contig 隔离，禁止串用主 contig 包装信息
        if packaging_by_contig:
            pkg_dict = packaging_by_contig.get(cid) or {}
        elif len(records) == 1:
            pkg_dict = packaging_info or {}
        else:
            pkg_dict = {}
        pkg_strategy = pkg_dict.get("strategy")
        fwd_peak = pkg_dict.get("fwd_peak_pos")
        rev_peak = pkg_dict.get("rev_peak_pos")
        tau_fwd = float(pkg_dict.get("tau_fwd") or 0.0)
        tau_rev = float(pkg_dict.get("tau_rev") or 0.0)
        use_rev_peak = (
            pkg_strategy == "pac"
            and isinstance(rev_peak, int)
            and 0 <= rev_peak < len(core)
            and (fwd_peak is None or tau_rev > tau_fwd)
        )
        if use_rev_peak and isinstance(rev_peak, int):
            rc_core = _rev_comp(core)
            rc_start = (len(core) - 1 - rev_peak) % len(core)
            rotated_seq = rc_core[rc_start:] + rc_core[:rc_start]
            out_records.append((f"{full_header} reoriented=packaging_rev_peak_{rev_peak}", rotated_seq))
            rotated_count += 1
            details.append({
                "contig": cid,
                "rotated": True,
                "method": "packaging_peak",
                "strand": "-",
                "offset_bp": rev_peak,
                "dtr_trimmed_bp": dtr_trim,
            })
            continue
        if pkg_strategy in ("cos", "pac") and isinstance(fwd_peak, int) and 0 < fwd_peak < len(core):
            rotated_seq = core[fwd_peak:] + core[:fwd_peak]
            out_records.append((f"{full_header} reoriented=packaging_peak_{fwd_peak}", rotated_seq))
            rotated_count += 1
            details.append({
                "contig": cid,
                "rotated": True,
                "method": "packaging_peak",
                "strand": "+",
                "offset_bp": fwd_peak,
                "dtr_trimmed_bp": dtr_trim,
            })
            continue

        out_records.append((full_header, core))
        details.append({
            "contig": cid,
            "rotated": False,
            "reason": "terl_not_detected",
            "dtr_trimmed_bp": dtr_trim,
        })

    tmp_out = output_fasta.with_name(f"{output_fasta.name}.tmp.{os.getpid()}")
    tmp_out.write_text(_format_fasta(out_records), encoding="utf-8")
    os.replace(tmp_out, output_fasta)

    return {
        "rotated_contigs": rotated_count,
        "method": details[0].get("method", "none") if rotated_count > 0 else "none",
        "details": details,
    }


def run_phage_assembly_postprocess(
    assembly_fasta: Path,
    task_dir: Path,
    r1: Optional[Path] = None,
    r2: Optional[Path] = None,
    long_reads: Optional[Path] = None,
    *,
    threads: int = 0,
    prefer_minimap2: bool = True,
    prefer_dnaapler: bool = True,
    project_root: Optional[Path] = None,
    min_candidate_length_bp: int = 10_000,
) -> Dict[str, Any]:
    """编排 W4.1 噬菌体组装后置精修：对主 Contig 及所有 >=10 kb 候选分别执行环化、包装与 TerL 标准化。"""
    records = _read_fasta(assembly_fasta)
    if not records:
        return {"enabled": True, "skipped": True, "reason": "assembly.fasta 为空"}

    sorted_records = sorted(records, key=lambda x: len(x[2]), reverse=True)
    primary_id, _primary_header, primary_seq = sorted_records[0]

    candidate_records = [
        rec for idx, rec in enumerate(sorted_records)
        if idx == 0 or len(rec[2]) >= min_candidate_length_bp
    ]

    circular_flags: Dict[str, bool] = {}
    dtr_lengths: Dict[str, int] = {}
    packaging_by_contig: Dict[str, Dict[str, Any]] = {}
    candidate_reports: List[Dict[str, Any]] = []

    primary_dtr_info: Dict[str, Any] = {}
    primary_circ_info: Dict[str, Any] = {}
    primary_pkg_info: Dict[str, Any] = {}

    for idx, (cid, cheader, cseq) in enumerate(candidate_records):
        dtr_info = detect_dtr_itr(cseq)
        circ_info = verify_circularity_by_reads(
            cseq,
            r1,
            r2,
            long_reads,
            dtr_len=int(dtr_info["dtr_len"]),
            dtr_overhang_bp=int(dtr_info.get("dtr_overhang_bp") or 0),
            dtr_tail_trim_bp=int(dtr_info.get("dtr_tail_trim_bp") or 0),
            threads=threads,
            prefer_minimap2=prefer_minimap2,
        )
        core_seq = _trim_dtr_tail(cseq, int(circ_info["dtr_trimmed_bp"]))
        pkg_info = infer_packaging_strategy(
            core_seq,
            r1,
            r2,
            long_reads,
            dtr_info=dtr_info,
            circular_info=circ_info,
            threads=threads,
            prefer_minimap2=prefer_minimap2,
        )

        header_circular = any(
            kw in cheader.lower()
            for kw in ("circular=true", "circular=y", "topology=circular", "_circular")
        )
        # 只要读段核验或 DTR 校验已运行，禁止用 header_circular 强行推翻零跨接否决结论
        read_check_ran = circ_info.get("method") not in ("insufficient_data",)
        is_contig_circular = (
            bool(circ_info["verified_circular"])
            if read_check_ran
            else bool(circ_info["verified_circular"] or header_circular)
        )

        circular_flags[cid] = is_contig_circular
        dtr_lengths[cid] = int(circ_info["dtr_trimmed_bp"])
        packaging_by_contig[cid] = pkg_info
        candidate_reports.append({
            "contig_id": cid,
            "length_bp": len(cseq),
            "header_circular_hint": header_circular,
            "is_circular": is_contig_circular,
            "dtr_itr": dtr_info,
            "circularity": circ_info,
            "packaging": pkg_info,
        })
        if idx == 0:
            primary_dtr_info = dtr_info
            primary_circ_info = circ_info
            primary_pkg_info = pkg_info

    std_fasta = task_dir / "assembly_phage_standardized.fasta"
    reor_info = reorient_genome_to_terl(
        assembly_fasta,
        std_fasta,
        circular_flags=circular_flags,
        dtr_lengths=dtr_lengths,
        packaging_info=primary_pkg_info,
        packaging_by_contig=packaging_by_contig,
        prefer_dnaapler=prefer_dnaapler,
        threads=threads,
        project_root=project_root,
    )

    report = {
        "enabled": True,
        "primary_contig": primary_id,
        "primary_length_bp": len(primary_seq),
        "dtr_itr": primary_dtr_info,
        "circularity": primary_circ_info,
        "packaging": primary_pkg_info,
        "reorientation": reor_info,
        "standardized_fasta": str(std_fasta) if std_fasta.is_file() else None,
        "candidate_contigs": candidate_reports,
    }
    report_path = task_dir / "phage_assembly_report.json"
    tmp_path = report_path.with_name(f"{report_path.name}.tmp.{os.getpid()}")
    tmp_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_path, report_path)
    return report
