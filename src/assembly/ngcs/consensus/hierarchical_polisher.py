# -*- coding: utf-8 -*-
# NGCS Consensus Module: Targeted Per-Contig Multi-Pass Racon Polisher & Strand-Concordant Homopolymer Calibration

import array
import bisect
import collections
import logging
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from src.assembly.ngcs.consensus.poa import polish_genomic_contig
from src.assembly.ngcs.runtime import (
    build_wsl_prefix,
    copy_to_wsl,
    get_wsl_file_size,
    make_task_temp_dir,
    popen_process,
    read_text_from_wsl,
    remove_task_temp_dir,
    resolve_tool_runner,
    run_process,
    write_text_to_wsl,
)
from src.assembly.ngcs.storage import ReadStore
from src.assembly.ngcs.utils.edlib_compat import edlib

logger = logging.getLogger("Assembly.NGCS.Polisher")
_CIGAR_OP_RE = re.compile(r"(\d+)([MIDNSHP=X])")
_SAFE_CONTIG_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_VALID_BASES = frozenset("ACGT")
_BASE_TO_IDX: Dict[str, int] = {"A": 0, "C": 1, "G": 2, "T": 3}
_IDX_TO_BASE: Tuple[str, str, str, str] = ("A", "C", "G", "T")
_QUAL_WEIGHT_LUT: Tuple[float, ...] = tuple(
    0.25 if (i - 33) / 20.0 < 0.25 else (2.0 if (i - 33) / 20.0 > 2.0 else (i - 33) / 20.0)
    for i in range(128)
)
_WSL_FAST_SPLIT_SCRIPT = r"""
import collections
import os
import sys

fq_path, assign_path, work_root, cap_str = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
out_cap = max(1, int(cap_str))
read_to_contigs = {}
with open(assign_path, "r", encoding="utf-8", errors="ignore") as f_as:
    for ln in f_as:
        ln = ln.rstrip("\r\n")
        if not ln:
            continue
        parts = ln.split("\t", 1)
        if len(parts) != 2 or not parts[0] or not parts[1]:
            continue
        c_list = [c for c in parts[1].split(",") if c]
        if c_list:
            read_to_contigs[parts[0]] = c_list

if not read_to_contigs:
    sys.exit(0)

open_handles = collections.OrderedDict()
buffers = collections.defaultdict(list)
written = set()
buffered_total = 0

def _target_path(c_name):
    return os.path.join(work_root, f"reads_{c_name}.fastq")

def _get_handle(c_name):
    fh = open_handles.get(c_name)
    if fh is not None:
        open_handles.move_to_end(c_name)
        return fh
    if len(open_handles) >= out_cap:
        _old_name, old_fh = open_handles.popitem(last=False)
        old_fh.close()
    dst = _target_path(c_name)
    mode = "a" if c_name in written else "w"
    fh = open(dst, mode, encoding="utf-8")
    open_handles[c_name] = fh
    return fh

def _flush_one(c_name):
    chunks = buffers.get(c_name)
    if not chunks:
        return
    fh = _get_handle(c_name)
    fh.write("".join(chunks))
    chunks.clear()
    written.add(c_name)

def _flush_all():
    global buffered_total
    for c_name in list(buffers.keys()):
        _flush_one(c_name)
    buffered_total = 0

try:
    with open(fq_path, "r", encoding="utf-8", errors="ignore") as f_in:
        buf = []
        cur_id = ""
        for idx, line in enumerate(f_in):
            m = idx & 3
            if m == 0:
                tok = line.strip().split()
                cur_id = tok[0][1:] if tok and tok[0].startswith("@") else (tok[0] if tok else "")
                buf = [line]
            else:
                buf.append(line)
                if m == 3 and cur_id in read_to_contigs:
                    rec = "".join(buf)
                    for c_name in read_to_contigs[cur_id]:
                        buffers[c_name].append(rec)
                        buffered_total += 1
                        if len(buffers[c_name]) >= 64:
                            _flush_one(c_name)
                    if buffered_total >= 4096:
                        _flush_all()
    _flush_all()
finally:
    for fh in open_handles.values():
        fh.close()
    open_handles.clear()

for c_name in sorted(written):
    sys.stdout.write(c_name + "\n")
"""


def _to_rle(seq: str) -> Tuple[str, List[int]]:
    if not seq:
        return "", []
    bases: List[str] = []
    lens: List[int] = []
    cur_b = seq[0].upper()
    cur_l = 1
    for b in seq[1:]:
        b_up = b.upper()
        if b_up == cur_b:
            cur_l += 1
        else:
            bases.append(cur_b)
            lens.append(cur_l)
            cur_b = b_up
            cur_l = 1
    bases.append(cur_b)
    lens.append(cur_l)
    return "".join(bases), lens


def _from_rle(bases: str, lens: List[int]) -> str:
    return "".join(b * run_len for b, run_len in zip(bases, lens))


def _get_tool_runner(tool_name: str) -> Tuple[Optional[List[str]], bool]:
    return resolve_tool_runner(tool_name)


def _run_cmd_to_file(cmd: List[str], out_path_native: Optional[str] = None, out_path_wsl: Optional[str] = None, is_wsl: bool = False) -> int:
    """
    安全执行外部命令（严禁 shell=True）。
    WSL 模式下通过双 Popen 管道将 stdout 写入 Linux 原生 /tmp；本地模式直接写入句柄。
    """
    if out_path_wsl and is_wsl:
        p_cmd = popen_process(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=False)
        p_tee = popen_process(
            [*build_wsl_prefix(), "tee", out_path_wsl],
            stdin=p_cmd.stdout,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=False,
        )
        if p_cmd.stdout is not None:
            p_cmd.stdout.close()
        rc_cmd = p_cmd.wait()
        rc_tee = p_tee.wait()
        return rc_cmd if rc_cmd != 0 else rc_tee
    if out_path_native:
        with open(out_path_native, "wb") as f_out:
            res = run_process(cmd, stdout=f_out, stderr=subprocess.DEVNULL, text=False)
        return res.returncode
    res = run_process(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=False)
    return res.returncode


def _write_text_to_target(content: str, target_path: str, is_wsl: bool) -> None:
    if is_wsl:
        write_text_to_wsl(content, target_path)
    else:
        with open(target_path, "w", encoding="utf-8") as f_out:
            f_out.write(content)


def _read_fasta_single(target_path: str, is_wsl: bool) -> str:
    if is_wsl:
        raw = read_text_from_wsl(target_path)
        if not raw:
            return ""
        lines = raw.splitlines()
    else:
        if not os.path.exists(target_path):
            return ""
        with open(target_path, "r", encoding="utf-8", errors="ignore") as f_in:
            lines = f_in.readlines()
    return "".join(ln.strip() for ln in lines if ln.strip() and not ln.startswith(">")).upper()


def _parse_homopolymer_runs(seq: str, min_len: int = 3) -> Tuple[List[Tuple[int, int, str, int]], Dict[int, int]]:
    """
    扫描参考序列中所有长度 >= min_len 的同聚物 run: (start, end, base, length)。
    同时建立 start -> run_idx 的索引字典便于快速区间定位。
    """
    runs: List[Tuple[int, int, str, int]] = []
    start_map: Dict[int, int] = {}
    n = len(seq)
    i = 0
    while i < n:
        b = seq[i]
        if b in ("A", "C", "G", "T"):
            j = i + 1
            while j < n and seq[j] == b:
                j += 1
            rlen = j - i
            if rlen >= min_len:
                idx = len(runs)
                runs.append((i, j, b, rlen))
                start_map[i] = idx
            i = j
        else:
            i += 1
    return runs, start_map


def _qual_char_weight(ch: str) -> float:
    code = ord(ch)
    if code < 128:
        return _QUAL_WEIGHT_LUT[code]
    return 2.0


def _mean_qual_weight(q_qual: str, start: int, end: int) -> float:
    """计算 query 区间 [start, end) 的平均 Phred 权重；长区间等距采样以控制开销。"""
    if not q_qual or end <= start:
        return 1.0
    q_len = len(q_qual)
    if start < 0:
        start = 0
    if end > q_len:
        end = q_len
    span = end - start
    if span <= 0:
        return 1.0
    if span <= 32:
        total = 0.0
        for i in range(start, end):
            total += _qual_char_weight(q_qual[i])
        return total / float(span)
    step = span / 32.0
    total = 0.0
    for k in range(32):
        idx = start + int(k * step)
        if idx >= end:
            idx = end - 1
        total += _qual_char_weight(q_qual[idx])
    return total / 32.0


def _build_hp_mask(runs: List[Tuple[int, int, str, int]], seq_len: int) -> bytearray:
    mask = bytearray(seq_len)
    for rs, re_pos, _rbase, _rlen in runs:
        for p in range(rs, min(seq_len, re_pos)):
            mask[p] = 1
    return mask


def _is_hp_adjacent_indel(
    draft_seq: str,
    hp_mask: bytearray,
    pos: int,
    end_pos: int,
    ins_seq: str,
) -> bool:
    """判断短 Indel 是否落在或紧邻同聚物区，避免与同聚物校准冲突。"""
    n_ref = len(draft_seq)
    if end_pos > pos:
        # 缺失：区间内任意位点位于同聚物区则跳过
        hi = min(n_ref, end_pos)
        for p in range(max(0, pos), hi):
            if hp_mask[p]:
                return True
        return False
    # 插入：检查两侧是否紧邻同碱基同聚物或落在同聚物内部
    if 0 < pos < n_ref and hp_mask[pos - 1] and hp_mask[pos] and draft_seq[pos - 1] == draft_seq[pos]:
        return True
    if ins_seq:
        if pos > 0 and hp_mask[pos - 1] and draft_seq[pos - 1] == ins_seq[0]:
            return True
        if pos < n_ref and hp_mask[pos] and draft_seq[pos] == ins_seq[-1]:
            return True
    return False


def _intervals_overlap(a_start: int, a_end: int, b_start: int, b_end: int) -> bool:
    """兼容插入点（start == end）与替换/缺失半开区间 [start, end) 的重叠判断。"""
    if a_start == a_end and b_start == b_end:
        return a_start == b_start
    if a_start == a_end:
        return b_start <= a_start <= b_end
    if b_start == b_end:
        return a_start <= b_start <= a_end
    return a_start < b_end and b_start < a_end


def _count_hp_bases_in_cigar(
    ops: List[Tuple[str, str]],
    ref_pos: int,
    q_upper: str,
    runs: List[Tuple[int, int, str, int]],
    lo_idx: int,
    hi_idx: int,
    aln_start: int,
    aln_end: int,
    flank: int,
) -> Dict[int, int]:
    """双指针扫描 CIGAR 操作，统计覆盖各同聚物 run 的目标碱基观测长度。"""
    r_ptr = lo_idx
    cur_ref = ref_pos
    cur_q = 0
    active_counts: Dict[int, int] = {}

    for cnt_s, op in ops:
        cnt = int(cnt_s)
        if op == "S":
            cur_q += cnt
            continue
        if op in ("H", "P"):
            continue

        while r_ptr < hi_idx and runs[r_ptr][1] + flank <= cur_ref:
            r_ptr += 1

        if op in ("=", "X", "M"):
            op_ref_end = cur_ref + cnt
            k = r_ptr
            while k < hi_idx and runs[k][0] < op_ref_end:
                rs, re_pos, rbase, _rlen = runs[k]
                if re_pos > cur_ref and rs >= aln_start + flank and re_pos <= aln_end - flank:
                    qs = cur_q + (max(rs, cur_ref) - cur_ref)
                    qe = cur_q + (min(re_pos, op_ref_end) - cur_ref)
                    seg = q_upper[qs:qe]
                    if seg:
                        active_counts[k] = active_counts.get(k, 0) + seg.count(rbase)
                k += 1
            cur_ref = op_ref_end
            cur_q += cnt
        elif op == "I":
            ins_seg = q_upper[cur_q:cur_q + cnt]
            k = r_ptr
            while k < hi_idx and runs[k][0] <= cur_ref:
                rs, re_pos, rbase, _rlen = runs[k]
                if rs <= cur_ref <= re_pos and rs >= aln_start + flank and re_pos <= aln_end - flank:
                    if ins_seg and ins_seg.count(rbase) == len(ins_seg):
                        active_counts[k] = active_counts.get(k, 0) + cnt
                    break
                k += 1
            cur_q += cnt
        elif op in ("D", "N"):
            cur_ref += cnt
    return active_counts


def _left_align_indel(ref_seq: str, pos: int, seq: str, is_del: bool) -> Tuple[int, str]:
    """
    将插入或缺失左移至最左等价参考坐标，使正负链错位报告的等价短 Indel 精确合并。
    - 插入 (is_del=False)：当待插序列末碱基等于参考前一位碱基时，循环右旋并左移坐标。
    - 缺失 (is_del=True)：当待删参考区末碱基等于其前一位碱基时，左移坐标并同步更新缺失序列。
    """
    n_ref = len(ref_seq)
    if not seq or n_ref == 0:
        return pos, seq
    if not is_del:
        cur_pos = pos
        cur_seq = seq
        while cur_pos > 0 and cur_pos <= n_ref and cur_seq[-1] == ref_seq[cur_pos - 1]:
            cur_seq = cur_seq[-1] + cur_seq[:-1]
            cur_pos -= 1
        return cur_pos, cur_seq
    del_len = len(seq)
    cur_pos = pos
    while cur_pos > 0 and cur_pos + del_len - 1 < n_ref and ref_seq[cur_pos + del_len - 1] == ref_seq[cur_pos - 1]:
        cur_pos -= 1
    return cur_pos, ref_seq[cur_pos:cur_pos + del_len]


def _record_hp_in_match_op(
    runs: List[Tuple[int, int, str, int]],
    r_ptr: int,
    hi_idx: int,
    cur_ref: int,
    op_ref_end: int,
    cur_q: int,
    inner_lo: int,
    inner_hi: int,
    q_upper: str,
    q_qual: str,
    has_qual: bool,
    active_counts: Dict[int, int],
    active_w_sum: Dict[int, float],
    active_w_n: Dict[int, int],
    active_has_sub: Optional[Set[int]] = None,
) -> None:
    k = r_ptr
    while k < hi_idx and runs[k][0] < op_ref_end:
        rs, re_pos, rbase, _rlen = runs[k]
        if re_pos > cur_ref and rs >= inner_lo and re_pos <= inner_hi:
            qs = cur_q + (max(rs, cur_ref) - cur_ref)
            qe = cur_q + (min(re_pos, op_ref_end) - cur_ref)
            seg = q_upper[qs:qe]
            if seg:
                rbase_cnt = seg.count(rbase)
                if rbase_cnt < len(seg):
                    # 比对段内出现非目标碱基属于替换（SNP），不得误计为同聚物缩短
                    if active_has_sub is not None:
                        active_has_sub.add(k)
                else:
                    active_counts[k] = active_counts.get(k, 0) + rbase_cnt
                    if has_qual:
                        qw = _mean_qual_weight(q_qual, qs, qe)
                        active_w_sum[k] = active_w_sum.get(k, 0.0) + qw
                        active_w_n[k] = active_w_n.get(k, 0) + 1
        k += 1


def _record_snp_in_match_op(
    op: str,
    draft_seq: str,
    q_upper: str,
    q_qual: str,
    has_qual: bool,
    cur_ref: int,
    op_ref_end: int,
    cur_q: int,
    eff_cnt: int,
    inner_lo: int,
    inner_hi: int,
    hp_mask: Optional[bytearray],
    snp_obs: Dict[int, List[float]],
) -> None:
    if op == "M" and q_upper[cur_q:cur_q + eff_cnt] == draft_seq[cur_ref:op_ref_end]:
        return
    del hp_mask
    s_off = max(0, inner_lo - cur_ref)
    e_off = min(eff_cnt, inner_hi - cur_ref)
    q_len = len(q_upper)
    for off in range(s_off, e_off):
        if cur_q + off >= q_len:
            break
        pos = cur_ref + off
        qb = q_upper[cur_q + off]
        rb = draft_seq[pos]
        if qb == rb or rb not in _VALID_BASES:
            continue
        q_idx = _BASE_TO_IDX.get(qb)
        if q_idx is None:
            continue
        bw = _qual_char_weight(q_qual[cur_q + off]) if has_qual else 1.0
        slot = snp_obs.get(pos)
        if slot is None:
            slot = [0.0, 0.0, 0.0, 0.0]
            snp_obs[pos] = slot
        slot[q_idx] += bw


def _record_ins_op(
    cnt: int,
    cur_ref: int,
    cur_q: int,
    inner_lo: int,
    inner_hi: int,
    draft_seq: str,
    q_upper: str,
    q_qual: str,
    has_qual: bool,
    runs: List[Tuple[int, int, str, int]],
    r_ptr: int,
    hi_idx: int,
    hp_mask: Optional[bytearray],
    enable_short_indel: bool,
    max_short_indel_len: int,
    indel_obs: Optional[Dict[Tuple[int, int, str], List[float]]],
    active_counts: Dict[int, int],
    active_w_sum: Dict[int, float],
    active_w_n: Dict[int, int],
) -> None:
    del hp_mask
    ins_seg = q_upper[cur_q:cur_q + cnt]
    k = r_ptr
    while k < hi_idx and runs[k][0] <= cur_ref:
        rs, re_pos, rbase, _rlen = runs[k]
        if rs <= cur_ref <= re_pos and rs >= inner_lo and re_pos <= inner_hi:
            if ins_seg and ins_seg.count(rbase) == len(ins_seg):
                active_counts[k] = active_counts.get(k, 0) + cnt
                if has_qual:
                    qw = _mean_qual_weight(q_qual, cur_q, cur_q + cnt)
                    active_w_sum[k] = active_w_sum.get(k, 0.0) + qw
                    active_w_n[k] = active_w_n.get(k, 0) + 1
            break
        k += 1

    if not (enable_short_indel and indel_obs is not None):
        return
    if not (1 <= cnt <= max_short_indel_len and inner_lo <= cur_ref <= inner_hi and 0 <= cur_ref < len(draft_seq)):
        return
    if not ins_seg or not all(b in _VALID_BASES for b in ins_seg):
        return
    norm_pos, norm_ins = _left_align_indel(draft_seq, cur_ref, ins_seg, is_del=False)
    iw = _mean_qual_weight(q_qual, cur_q, cur_q + cnt) if has_qual else 1.0
    key = (norm_pos, norm_pos, norm_ins)
    rec = indel_obs.get(key)
    if rec is None:
        indel_obs[key] = [1.0, iw]
    else:
        rec[0] += 1.0
        rec[1] += iw


def _record_del_op(
    cnt: int,
    cur_ref: int,
    cur_q: int,
    inner_lo: int,
    inner_hi: int,
    draft_seq: str,
    q_qual: str,
    has_qual: bool,
    hp_mask: Optional[bytearray],
    max_short_indel_len: int,
    indel_obs: Optional[Dict[Tuple[int, int, str], List[float]]],
    del_site_cnt: Optional[Dict[int, int]],
    del_site_w: Optional[Dict[int, float]],
) -> None:
    del hp_mask
    if indel_obs is None or del_site_cnt is None or del_site_w is None:
        return
    if not (1 <= cnt <= max_short_indel_len and cur_ref >= inner_lo and cur_ref + cnt <= inner_hi):
        # 对超出短 Indel 阈值的缺失 (>=6 bp) 仍须计入位点覆盖分母，避免低深噪声 SNP 反杀真实长缺失
        if cnt > max_short_indel_len and cur_ref >= inner_lo and cur_ref + cnt <= inner_hi:
            if 0 <= cur_ref and cur_ref + cnt <= len(draft_seq):
                dw_l = _mean_qual_weight(q_qual, max(0, cur_q - 1), min(len(q_qual), cur_q + 1)) if has_qual else 1.0
                for p in range(cur_ref, cur_ref + cnt):
                    del_site_cnt[p] = del_site_cnt.get(p, 0) + 1
                    del_site_w[p] = del_site_w.get(p, 0.0) + dw_l
        return
    if not (0 <= cur_ref and cur_ref + cnt <= len(draft_seq)):
        return
    norm_pos, norm_del = _left_align_indel(draft_seq, cur_ref, draft_seq[cur_ref:cur_ref + cnt], is_del=True)
    norm_len = len(norm_del)
    if has_qual:
        dw = _mean_qual_weight(q_qual, max(0, cur_q - 1), min(len(q_qual), cur_q + 1))
    else:
        dw = 1.0
    key = (norm_pos, norm_pos + norm_len, "")
    rec = indel_obs.get(key)
    if rec is None:
        indel_obs[key] = [1.0, dw]
    else:
        rec[0] += 1.0
        rec[1] += dw
    for p in range(norm_pos, norm_pos + norm_len):
        del_site_cnt[p] = del_site_cnt.get(p, 0) + 1
        del_site_w[p] = del_site_w.get(p, 0.0) + dw


def _accumulate_read_cigar_stats(
    ops: List[Tuple[str, str]],
    ref_pos: int,
    draft_seq: str,
    q_upper: str,
    q_qual: str,
    runs: List[Tuple[int, int, str, int]],
    lo_idx: int,
    hi_idx: int,
    aln_start: int,
    aln_end: int,
    flank: int,
    hp_mask: Optional[bytearray],
    enable_snp: bool,
    enable_short_indel: bool,
    max_short_indel_len: int,
    diff_cnt: Optional[array.array],
    diff_w: Optional[array.array],
    snp_obs: Optional[Dict[int, List[float]]],
    indel_obs: Optional[Dict[Tuple[int, int, str], List[float]]],
    del_site_cnt: Optional[Dict[int, int]],
    del_site_w: Optional[Dict[int, float]],
) -> Tuple[Dict[int, int], Dict[int, float], Dict[int, int]]:
    """
    单遍扫描一条读段的 CIGAR 操作，同步收集：
    - 同聚物观测长度与权重累计（含完整跨越缺失的 0 长度观测）
    - 逐位覆盖差分（O(1)/op）
    - 稀疏 SNP 错配权重与最左对齐短 Indel 观测
    """
    n_ref = len(draft_seq)
    has_qual = bool(q_qual) and q_qual != "*" and len(q_qual) == len(q_upper)
    r_ptr = lo_idx
    cur_ref = ref_pos
    cur_q = 0
    active_counts: Dict[int, int] = {}
    active_w_sum: Dict[int, float] = {}
    active_w_n: Dict[int, int] = {}
    active_has_sub: Set[int] = set()
    track_sites = (enable_snp or enable_short_indel) and diff_cnt is not None and diff_w is not None
    inner_lo = aln_start + flank
    inner_hi = aln_end - flank

    for cnt_s, op in ops:
        cnt = int(cnt_s)
        if op == "S":
            cur_q += cnt
            continue
        if op in ("H", "P"):
            continue
        while r_ptr < hi_idx and runs[r_ptr][1] + flank <= cur_ref:
            r_ptr += 1

        if op in ("=", "X", "M"):
            op_ref_end = min(n_ref, cur_ref + cnt)
            eff_cnt = op_ref_end - cur_ref
            if eff_cnt > 0:
                if track_sites and diff_cnt is not None and diff_w is not None:
                    seg_w = _mean_qual_weight(q_qual, cur_q, cur_q + eff_cnt) if has_qual else 1.0
                    diff_cnt[cur_ref] += 1
                    diff_cnt[op_ref_end] -= 1
                    diff_w[cur_ref] += seg_w
                    diff_w[op_ref_end] -= seg_w
                if r_ptr < hi_idx:
                    _record_hp_in_match_op(
                        runs, r_ptr, hi_idx, cur_ref, op_ref_end, cur_q, inner_lo, inner_hi,
                        q_upper, q_qual, has_qual, active_counts, active_w_sum, active_w_n,
                        active_has_sub=active_has_sub,
                    )
                if enable_snp and snp_obs is not None and op in ("X", "M"):
                    _record_snp_in_match_op(
                        op, draft_seq, q_upper, q_qual, has_qual, cur_ref, op_ref_end, cur_q,
                        eff_cnt, inner_lo, inner_hi, hp_mask, snp_obs,
                    )
            cur_ref += cnt
            cur_q += cnt
        elif op == "I":
            _record_ins_op(
                cnt, cur_ref, cur_q, inner_lo, inner_hi, draft_seq, q_upper, q_qual, has_qual,
                runs, r_ptr, hi_idx, hp_mask, enable_short_indel, max_short_indel_len,
                indel_obs, active_counts, active_w_sum, active_w_n,
            )
            cur_q += cnt
        elif op in ("D", "N"):
            if op == "D":
                op_ref_end = min(n_ref, cur_ref + cnt)
                if r_ptr < hi_idx:
                    k = r_ptr
                    while k < hi_idx and runs[k][0] < op_ref_end:
                        rs, re_pos, _rbase, _rlen = runs[k]
                        # 缺失完整跨越整个同聚物 run 时显式记入长度 0 观测，修复分母缺失导致的假插入偏倚
                        if cur_ref <= rs and re_pos <= op_ref_end and rs >= inner_lo and re_pos <= inner_hi:
                            if k not in active_counts:
                                active_counts[k] = 0
                                if has_qual:
                                    qw = _mean_qual_weight(q_qual, max(0, cur_q - 1), min(len(q_qual), cur_q + 1))
                                    active_w_sum[k] = active_w_sum.get(k, 0.0) + qw
                                    active_w_n[k] = active_w_n.get(k, 0) + 1
                        k += 1
                if enable_short_indel:
                    _record_del_op(
                        cnt, cur_ref, cur_q, inner_lo, inner_hi, draft_seq, q_qual, has_qual,
                        hp_mask, max_short_indel_len, indel_obs, del_site_cnt, del_site_w,
                    )
            cur_ref += cnt

    if active_has_sub:
        for r_idx in active_has_sub:
            active_counts.pop(r_idx, None)
            active_w_sum.pop(r_idx, None)
            active_w_n.pop(r_idx, None)

    return active_counts, active_w_sum, active_w_n


def _counter_best_key(cnt_map: Any) -> Tuple[int, float]:
    best_k = -1
    best_v = -1.0
    for k, v in cnt_map.items():
        fv = float(v)
        ik = int(k)
        if fv > best_v or (fv == best_v and ik < best_k):
            best_k = ik
            best_v = fv
    return best_k, best_v


_EDIT_KIND_PRIORITY: Dict[str, int] = {"snp": 2, "indel": 1, "hp": 0}


def _select_hp_edits_scored(
    runs: List[Tuple[int, int, str, int]],
    fwd_obs: List[Any],
    rev_obs: List[Any],
    min_total_cov: int,
    min_strand_cov: int,
    min_majority_ratio: float,
    min_margin: int,
    fwd_cnts: Optional[List[collections.Counter]] = None,
    rev_cnts: Optional[List[collections.Counter]] = None,
) -> List[Tuple[int, int, str, float, float, str]]:
    edits: List[Tuple[int, int, str, float, float, str]] = []
    use_separate_cnts = fwd_cnts is not None and rev_cnts is not None
    for r_idx, (rs, re_pos, rbase, rlen) in enumerate(runs):
        fw, rw = fwd_obs[r_idx], rev_obs[r_idx]
        if use_separate_cnts and fwd_cnts is not None and rev_cnts is not None:
            fc, rc = fwd_cnts[r_idx], rev_cnts[r_idx]
        else:
            fc, rc = fw, rw

        n_fwd, n_rev = int(sum(fc.values())), int(sum(rc.values()))
        total_cnt = n_fwd + n_rev
        is_low_cov_rescue = (6 <= total_cnt < min_total_cov and n_fwd >= 2 and n_rev >= 2)
        if total_cnt < min_total_cov and not is_low_cov_rescue:
            continue

        total_w = float(sum(fw.values()) + sum(rw.values()))
        if total_w <= 0.0:
            continue

        merged_w: Dict[int, float] = {}
        for k, v in fw.items():
            merged_w[k] = merged_w.get(k, 0.0) + float(v)
        for k, v in rw.items():
            merged_w[k] = merged_w.get(k, 0.0) + float(v)
        best_len, best_w = _counter_best_key(merged_w)
        if best_len < 0 or best_len == rlen:
            continue
        if best_len > 0 and abs(best_len - rlen) > max(2, rlen // 2):
            continue

        merged_cnt_best = int(fc.get(best_len, 0) + rc.get(best_len, 0))
        merged_cnt_ref = int(fc.get(rlen, 0) + rc.get(rlen, 0))
        if merged_cnt_best < merged_cnt_ref + min_margin:
            continue

        ratio = best_w / total_w
        eff_ratio_req = max(min_majority_ratio, 0.85) if is_low_cov_rescue else min_majority_ratio
        if ratio < eff_ratio_req:
            continue

        fwd_best, _ = _counter_best_key(fw)
        rev_best, _ = _counter_best_key(rw)
        if best_len == 0:
            # 完整删除整个同聚物 run 须具备双链一致高置信支持，防止局部比对抖动误删
            if n_fwd < min_strand_cov or n_rev < min_strand_cov:
                continue
            if fwd_best != 0 or rev_best != 0 or ratio < 0.75:
                continue
        elif rlen == 2:
            # 短同聚物（2-mer）要求更严格的双链一致支持以压低误报
            req_strand = max(min_strand_cov, 3)
            if n_fwd < req_strand or n_rev < req_strand:
                continue
            if fwd_best != best_len or rev_best != best_len or ratio < 0.72:
                continue
        elif n_fwd >= min_strand_cov and n_rev >= min_strand_cov:
            if (fwd_best != best_len or rev_best != best_len) and ratio < 0.72:
                continue
        elif total_cnt < 15 or ratio < 0.75:
            continue
        edits.append((rs, re_pos, rbase * best_len, best_w, ratio, "hp"))
    return edits


def _select_hp_edits(
    runs: List[Tuple[int, int, str, int]],
    fwd_obs: List[collections.Counter],
    rev_obs: List[collections.Counter],
    min_total_cov: int,
    min_strand_cov: int,
    min_majority_ratio: float,
    min_margin: int,
    fwd_cnts: Optional[List[collections.Counter]] = None,
    rev_cnts: Optional[List[collections.Counter]] = None,
) -> List[Tuple[int, int, str]]:
    scored = _select_hp_edits_scored(
        runs, fwd_obs, rev_obs, min_total_cov, min_strand_cov,
        min_majority_ratio, min_margin, fwd_cnts=fwd_cnts, rev_cnts=rev_cnts,
    )
    return [(s, e, repl) for s, e, repl, _w, _r, _k in scored]


def _select_snp_edits_scored(
    draft_seq: str,
    fwd_cov_cnt: array.array,
    rev_cov_cnt: array.array,
    fwd_cov_w: array.array,
    rev_cov_w: array.array,
    snp_fwd: Dict[int, List[float]],
    snp_rev: Dict[int, List[float]],
    min_strand_cov: int,
    min_total_cov: int,
    min_ratio: float,
    del_fwd_cnt: Optional[Dict[int, int]] = None,
    del_rev_cnt: Optional[Dict[int, int]] = None,
    del_fwd_w: Optional[Dict[int, float]] = None,
    del_rev_w: Optional[Dict[int, float]] = None,
) -> List[Tuple[int, int, str, float, float, str]]:
    edits: List[Tuple[int, int, str, float, float, str]] = []
    candidate_positions = sorted(set(snp_fwd.keys()) | set(snp_rev.keys()))
    n_ref = len(draft_seq)
    for pos in candidate_positions:
        if pos < 0 or pos >= n_ref:
            continue
        fc = fwd_cov_cnt[pos] + (del_fwd_cnt.get(pos, 0) if del_fwd_cnt else 0)
        rc = rev_cov_cnt[pos] + (del_rev_cnt.get(pos, 0) if del_rev_cnt else 0)
        tot_cov = fc + rc
        is_low_cov_rescue = (6 <= tot_cov < min_total_cov and fc >= 2 and rc >= 2)
        if not is_low_cov_rescue and (fc < min_strand_cov or rc < min_strand_cov or tot_cov < min_total_cov):
            continue
        rb_idx = _BASE_TO_IDX.get(draft_seq[pos])
        if rb_idx is None:
            continue
        f_alts = snp_fwd.get(pos)
        r_alts = snp_rev.get(pos)
        if not f_alts or not r_alts:
            continue

        fw_tot = max(0.0, float(fwd_cov_w[pos])) + (del_fwd_w.get(pos, 0.0) if del_fwd_w else 0.0)
        rw_tot = max(0.0, float(rev_cov_w[pos])) + (del_rev_w.get(pos, 0.0) if del_rev_w else 0.0)
        tot_w = fw_tot + rw_tot
        if tot_w <= 0.0:
            continue

        f_ref_w = max(0.0, fw_tot - sum(f_alts))
        r_ref_w = max(0.0, rw_tot - sum(r_alts))

        best_idx = -1
        best_alt_w = 0.0
        for b_idx in range(4):
            if b_idx == rb_idx:
                continue
            cand_w = f_alts[b_idx] + r_alts[b_idx]
            if cand_w > best_alt_w:
                best_alt_w = cand_w
                best_idx = b_idx
        if best_idx < 0:
            continue
        ratio = best_alt_w / tot_w
        eff_ratio = max(min_ratio, 0.85) if is_low_cov_rescue else min_ratio
        if ratio < eff_ratio:
            continue

        # 正负链主碱基均须严格指向同一个替换碱基
        f_best_w = f_alts[best_idx]
        r_best_w = r_alts[best_idx]
        if f_best_w <= f_ref_w or f_best_w < max(f_alts):
            continue
        if r_best_w <= r_ref_w or r_best_w < max(r_alts):
            continue
        edits.append((pos, pos + 1, _IDX_TO_BASE[best_idx], best_alt_w, ratio, "snp"))
    return edits


def _select_snp_edits(
    draft_seq: str,
    fwd_cov_cnt: array.array,
    rev_cov_cnt: array.array,
    fwd_cov_w: array.array,
    rev_cov_w: array.array,
    snp_fwd: Dict[int, List[float]],
    snp_rev: Dict[int, List[float]],
    min_strand_cov: int,
    min_total_cov: int,
    min_ratio: float,
) -> List[Tuple[int, int, str]]:
    scored = _select_snp_edits_scored(
        draft_seq, fwd_cov_cnt, rev_cov_cnt, fwd_cov_w, rev_cov_w,
        snp_fwd, snp_rev, min_strand_cov, min_total_cov, min_ratio,
    )
    return [(s, e, repl) for s, e, repl, _w, _r, _k in scored]


def _select_short_indel_edits_scored(
    draft_len: int,
    fwd_cov_cnt: array.array,
    rev_cov_cnt: array.array,
    fwd_cov_w: array.array,
    rev_cov_w: array.array,
    indel_fwd: Dict[Tuple[int, int, str], List[float]],
    indel_rev: Dict[Tuple[int, int, str], List[float]],
    del_fwd_cnt: Dict[int, int],
    del_rev_cnt: Dict[int, int],
    del_fwd_w: Dict[int, float],
    del_rev_w: Dict[int, float],
    min_strand_cov: int,
    min_total_cov: int,
    min_ratio: float,
) -> List[Tuple[int, int, str, float, float, str]]:
    if not indel_fwd or not indel_rev:
        return []
    out: List[Tuple[int, int, str, float, float, str]] = []
    common_keys = set(indel_fwd.keys()) & set(indel_rev.keys())
    for key in common_keys:
        s_pos, e_pos, repl = key
        fc_obs, fw_obs = indel_fwd[key]
        rc_obs, rw_obs = indel_rev[key]
        if fc_obs < min_strand_cov or rc_obs < min_strand_cov:
            continue
        anchor = min(max(0, s_pos), max(0, draft_len - 1))
        if e_pos > s_pos:
            # 缺失锚点叠加跨越缺失读段的计数与权重，避免低估总覆盖
            f_cov = fwd_cov_cnt[anchor] + del_fwd_cnt.get(anchor, 0)
            r_cov = rev_cov_cnt[anchor] + del_rev_cnt.get(anchor, 0)
            f_w_tot = max(0.0, float(fwd_cov_w[anchor])) + del_fwd_w.get(anchor, 0.0)
            r_w_tot = max(0.0, float(rev_cov_w[anchor])) + del_rev_w.get(anchor, 0.0)
        else:
            f_cov = fwd_cov_cnt[anchor]
            r_cov = rev_cov_cnt[anchor]
            f_w_tot = max(0.0, float(fwd_cov_w[anchor]))
            r_w_tot = max(0.0, float(rev_cov_w[anchor]))

        tot_cov_i = f_cov + r_cov
        is_low_cov_rescue = (6 <= tot_cov_i < min_total_cov and fc_obs >= 2 and rc_obs >= 2)
        if not is_low_cov_rescue and (fc_obs < min_strand_cov or rc_obs < min_strand_cov or tot_cov_i < min_total_cov):
            continue
        f_den = max(f_w_tot, fw_obs)
        r_den = max(r_w_tot, rw_obs)
        tot_den = f_den + r_den
        if tot_den <= 0.0:
            continue
        tot_w = fw_obs + rw_obs
        ratio = tot_w / tot_den
        eff_ratio = max(min_ratio, 0.85) if is_low_cov_rescue else min_ratio
        if ratio < eff_ratio:
            continue
        # 双链均须为该 Indel 提供过半加权一致性支持
        if (fw_obs / f_den) < 0.50 or (rw_obs / r_den) < 0.50:
            continue
        out.append((s_pos, e_pos, repl, tot_w, ratio, "indel"))
    return out


def _select_short_indel_edits(
    draft_len: int,
    fwd_cov_cnt: array.array,
    rev_cov_cnt: array.array,
    fwd_cov_w: array.array,
    rev_cov_w: array.array,
    indel_fwd: Dict[Tuple[int, int, str], List[float]],
    indel_rev: Dict[Tuple[int, int, str], List[float]],
    del_fwd_cnt: Dict[int, int],
    del_rev_cnt: Dict[int, int],
    del_fwd_w: Dict[int, float],
    del_rev_w: Dict[int, float],
    min_strand_cov: int,
    min_total_cov: int,
    min_ratio: float,
    reserved_edits: List[Tuple[int, int, str]],
) -> List[Tuple[int, int, str]]:
    scored = _select_short_indel_edits_scored(
        draft_len, fwd_cov_cnt, rev_cov_cnt, fwd_cov_w, rev_cov_w,
        indel_fwd, indel_rev, del_fwd_cnt, del_rev_cnt, del_fwd_w, del_rev_w,
        min_strand_cov, min_total_cov, min_ratio,
    )
    if not scored:
        return []
    scored.sort(key=lambda item: (-item[3], item[0], item[1], item[2]))
    accepted: List[Tuple[int, int, str]] = []
    occupied: List[Tuple[int, int]] = [(s, e) for s, e, _ in reserved_edits]
    for s_pos, e_pos, repl, _w, _r, _k in scored:
        if any(_intervals_overlap(s_pos, e_pos, os_, oe_) for os_, oe_ in occupied):
            continue
        accepted.append((s_pos, e_pos, repl))
        occupied.append((s_pos, e_pos))
    return accepted


def _resolve_conflicting_edits(
    scored_edits: List[Tuple[int, int, str, float, float, str]],
) -> List[Tuple[int, int, str]]:
    """
    统一按区间解冲突：对所有同聚物、SNP 与短 Indel 候选按置信度（占比分桶）、
    加权支持度与编辑类型优先级择优应用，防止同聚物伸缩误伤重叠真实 SNP。
    """
    if not scored_edits:
        return []
    # 将占比按 0.05 分桶以在相近置信度下由加权支持度与类型优先级裁决
    ranked = sorted(
        scored_edits,
        key=lambda item: (
            -round(item[4] / 0.05),
            -item[3],
            -_EDIT_KIND_PRIORITY.get(item[5], 0),
            item[0],
            item[1],
            item[2],
        ),
    )
    accepted: List[Tuple[int, int, str]] = []
    occupied: List[Tuple[int, int]] = []
    for s_pos, e_pos, repl, _w, _r, _k in ranked:
        if any(_intervals_overlap(s_pos, e_pos, os_, oe_) for os_, oe_ in occupied):
            continue
        accepted.append((s_pos, e_pos, repl))
        occupied.append((s_pos, e_pos))
    accepted.sort(key=lambda item: (item[0], item[1]))
    return accepted


def _merge_non_overlapping_edits(edit_groups: List[List[Tuple[int, int, str]]]) -> List[Tuple[int, int, str]]:
    """按优先级合并不重叠编辑并按参考坐标升序输出。"""
    accepted: List[Tuple[int, int, str]] = []
    occupied: List[Tuple[int, int]] = []
    for group in edit_groups:
        for s_pos, e_pos, repl in group:
            if any(_intervals_overlap(s_pos, e_pos, os_, oe_) for os_, oe_ in occupied):
                continue
            accepted.append((s_pos, e_pos, repl))
            occupied.append((s_pos, e_pos))
    accepted.sort(key=lambda item: (item[0], item[1]))
    return accepted


def _calibrate_homopolymers_from_sam_stream(
    draft_seq: str,
    sam_proc_stdout: Any,
    min_hp_len: int = 3,
    min_total_cov: int = 10,
    min_strand_cov: int = 2,
    min_majority_ratio: float = 0.60,
    min_margin: int = 3,
    enable_snp: bool = False,
    enable_short_indel: bool = False,
    snp_min_strand_cov: int = 3,
    snp_min_total_cov: int = 10,
    snp_min_ratio: float = 0.72,
    indel_min_strand_cov: int = 3,
    indel_min_total_cov: int = 10,
    indel_min_ratio: float = 0.70,
    max_short_indel_len: int = 5,
    circular_orig_len: int = 0,
) -> Tuple[str, int]:
    """
    基于 minimap2 -a -x map-ont --eqx 真实比对流执行 Phred 加权双链一致堆叠校准。
    默认参数保持向后兼容（仅同聚物 >=3 bp 校准）；开启 enable_snp/enable_short_indel
    并配合 min_hp_len=2 时同步执行同聚物、非同聚物单碱基 SNP 与 1-5 bp 短 Indel 校准。
    绝不修改无读段证据支持的位点。
    """
    n_ref = len(draft_seq)
    if n_ref == 0:
        return draft_seq, 0

    runs, _ = _parse_homopolymer_runs(draft_seq, min_len=min_hp_len)
    if not runs and not enable_snp and not enable_short_indel:
        return draft_seq, 0

    run_starts = [r[0] for r in runs]
    n_runs = len(runs)
    fwd_obs: List[Any] = [collections.defaultdict(float) for _ in range(n_runs)]
    rev_obs: List[Any] = [collections.defaultdict(float) for _ in range(n_runs)]
    fwd_cnts: List[collections.Counter] = [collections.Counter() for _ in range(n_runs)]
    rev_cnts: List[collections.Counter] = [collections.Counter() for _ in range(n_runs)]
    flank = 2

    track_sites = enable_snp or enable_short_indel
    hp_mask: Optional[bytearray] = _build_hp_mask(runs, n_ref) if track_sites else None
    fwd_diff_cnt: Optional[array.array] = array.array("i", [0]) * (n_ref + 1) if track_sites else None
    rev_diff_cnt: Optional[array.array] = array.array("i", [0]) * (n_ref + 1) if track_sites else None
    fwd_diff_w: Optional[array.array] = array.array("d", [0.0]) * (n_ref + 1) if track_sites else None
    rev_diff_w: Optional[array.array] = array.array("d", [0.0]) * (n_ref + 1) if track_sites else None

    snp_fwd: Dict[int, List[float]] = {}
    snp_rev: Dict[int, List[float]] = {}
    indel_fwd: Dict[Tuple[int, int, str], List[float]] = {}
    indel_rev: Dict[Tuple[int, int, str], List[float]] = {}
    del_fwd_cnt: Dict[int, int] = {}
    del_rev_cnt: Dict[int, int] = {}
    del_fwd_w: Dict[int, float] = {}
    del_rev_w: Dict[int, float] = {}

    seen_circ_alns: Set[Tuple[str, int, bool]] = set()
    skip_flag_mask = (4 | 2048) if circular_orig_len > 0 else (4 | 256 | 2048)
    for line in sam_proc_stdout:
        if not line or line[0] == "@":
            continue
        parts = line.rstrip("\r\n").split("\t")
        if len(parts) < 11:
            continue
        flag = int(parts[1])
        if flag & skip_flag_mask:
            continue
        cigar, q_seq, q_qual = parts[5], parts[9], parts[10]
        if cigar == "*" or q_seq == "*":
            continue
        ops = _CIGAR_OP_RE.findall(cigar)
        if not ops:
            continue
        ref_pos = int(parts[3]) - 1
        is_rev = bool(flag & 16)
        if circular_orig_len > 0:
            dedup_key = (parts[0], ref_pos % circular_orig_len, is_rev)
            if dedup_key in seen_circ_alns:
                continue
            seen_circ_alns.add(dedup_key)
        ref_span = sum(int(cnt) for cnt, op in ops if op in ("=", "X", "M", "D", "N"))
        aln_start, aln_end = ref_pos, ref_pos + ref_span
        lo_idx = bisect.bisect_left(run_starts, aln_start + flank) if n_runs else 0
        hi_idx = bisect.bisect_right(run_starts, aln_end - flank - min_hp_len) if n_runs else 0
        if lo_idx >= hi_idx and not track_sites:
            continue
        active_counts, active_w_sum, active_w_n = _accumulate_read_cigar_stats(
            ops=ops,
            ref_pos=ref_pos,
            draft_seq=draft_seq,
            q_upper=q_seq.upper(),
            q_qual=q_qual,
            runs=runs,
            lo_idx=lo_idx,
            hi_idx=hi_idx,
            aln_start=aln_start,
            aln_end=aln_end,
            flank=flank,
            hp_mask=hp_mask,
            enable_snp=enable_snp,
            enable_short_indel=enable_short_indel,
            max_short_indel_len=max_short_indel_len,
            diff_cnt=(rev_diff_cnt if is_rev else fwd_diff_cnt),
            diff_w=(rev_diff_w if is_rev else fwd_diff_w),
            snp_obs=(snp_rev if is_rev else snp_fwd),
            indel_obs=(indel_rev if is_rev else indel_fwd),
            del_site_cnt=(del_rev_cnt if is_rev else del_fwd_cnt),
            del_site_w=(del_rev_w if is_rev else del_fwd_w),
        )
        target_w = rev_obs if is_rev else fwd_obs
        target_c = rev_cnts if is_rev else fwd_cnts
        for r_idx, b_cnt in active_counts.items():
            rlen = runs[r_idx][3]
            if b_cnt <= max(rlen + 4, rlen * 2):
                wn = active_w_n.get(r_idx, 0)
                obs_w = (active_w_sum[r_idx] / float(wn)) if wn > 0 else 1.0
                target_w[r_idx][b_cnt] += obs_w
                target_c[r_idx][b_cnt] += 1

    scored_edits: List[Tuple[int, int, str, float, float, str]] = _select_hp_edits_scored(
        runs,
        fwd_obs,
        rev_obs,
        min_total_cov,
        min_strand_cov,
        min_majority_ratio,
        min_margin,
        fwd_cnts=fwd_cnts,
        rev_cnts=rev_cnts,
    )

    if track_sites and fwd_diff_cnt is not None and rev_diff_cnt is not None and fwd_diff_w is not None and rev_diff_w is not None:
        # 原地前缀和转换差分数组为逐位覆盖，避免拷贝额外大数组
        acc_fc = 0
        acc_rc = 0
        acc_fw = 0.0
        acc_rw = 0.0
        for p in range(n_ref):
            acc_fc += fwd_diff_cnt[p]
            acc_rc += rev_diff_cnt[p]
            acc_fw += fwd_diff_w[p]
            acc_rw += rev_diff_w[p]
            fwd_diff_cnt[p] = acc_fc
            rev_diff_cnt[p] = acc_rc
            fwd_diff_w[p] = acc_fw
            rev_diff_w[p] = acc_rw

        if enable_snp and (snp_fwd or snp_rev):
            scored_edits.extend(
                _select_snp_edits_scored(
                    draft_seq=draft_seq,
                    fwd_cov_cnt=fwd_diff_cnt,
                    rev_cov_cnt=rev_diff_cnt,
                    fwd_cov_w=fwd_diff_w,
                    rev_cov_w=rev_diff_w,
                    snp_fwd=snp_fwd,
                    snp_rev=snp_rev,
                    min_strand_cov=snp_min_strand_cov,
                    min_total_cov=snp_min_total_cov,
                    min_ratio=snp_min_ratio,
                    del_fwd_cnt=del_fwd_cnt,
                    del_rev_cnt=del_rev_cnt,
                    del_fwd_w=del_fwd_w,
                    del_rev_w=del_rev_w,
                )
            )

        if enable_short_indel and (indel_fwd or indel_rev):
            scored_edits.extend(
                _select_short_indel_edits_scored(
                    draft_len=n_ref,
                    fwd_cov_cnt=fwd_diff_cnt,
                    rev_cov_cnt=rev_diff_cnt,
                    fwd_cov_w=fwd_diff_w,
                    rev_cov_w=rev_diff_w,
                    indel_fwd=indel_fwd,
                    indel_rev=indel_rev,
                    del_fwd_cnt=del_fwd_cnt,
                    del_rev_cnt=del_rev_cnt,
                    del_fwd_w=del_fwd_w,
                    del_rev_w=del_rev_w,
                    min_strand_cov=indel_min_strand_cov,
                    min_total_cov=indel_min_total_cov,
                    min_ratio=indel_min_ratio,
                )
            )

    edits = _resolve_conflicting_edits(scored_edits)
    if not edits:
        return draft_seq, 0

    parts_out: List[str] = []
    prev_pos = 0
    for rs, re_pos, repl in edits:
        parts_out.append(draft_seq[prev_pos:rs])
        parts_out.append(repl)
        prev_pos = re_pos
    parts_out.append(draft_seq[prev_pos:])
    calibrated = "".join(parts_out)
    if n_ref >= 500 and len(calibrated) < 500:
        return draft_seq, 0
    return calibrated, len(edits)


def _extract_interior_circular_monomer(
    pol_ext: str,
    overhang_bp: int,
    orig_len: int,
    fallback_orig_seq: Optional[str] = None,
) -> str:
    """
    从带双倍接缝缓冲的环状打磨序列 pol_ext (draft + draft[:overhang_bp]) 中，
    使用 3 个在安全内部区间等距分布的 200 bp 多锚点探针共线投票定位单体周期，
    防止单探针落入长重复区（如 rRNA）导致切错位置。
    """
    L_pol = len(pol_ext)
    if L_pol < orig_len + 200 or overhang_bp < 1000:
        return pol_ext[:orig_len]

    probe_sz = 200
    left_safe = min(4000, max(200, overhang_bp // 4))
    right_safe = overhang_bp - min(1000, max(200, overhang_bp // 4))
    if right_safe - left_safe < probe_sz:
        left_safe = max(100, (overhang_bp - probe_sz) // 2)
        right_safe = left_safe + probe_sz

    span = right_safe - left_safe - probe_sz
    if span >= 2 * probe_sz:
        anchor_starts = [left_safe, left_safe + span // 2, left_safe + span]
    elif span >= probe_sz // 2:
        anchor_starts = [left_safe, left_safe + span]
    else:
        anchor_starts = [left_safe]

    search_slack = max(4000, int(orig_len * 0.03))
    min_mono = int(orig_len * 0.85)
    max_mono = int(orig_len * 1.15)
    k_max = max(5, int(probe_sz * 0.12))

    # 每个锚点收集合法周期候选: (anchor_idx, anchor_start, hit_pos, monomer_len, edit_dist)
    candidates: List[Tuple[int, int, int, int, int]] = []
    for a_idx, a_st in enumerate(anchor_starts):
        probe = pol_ext[a_st:a_st + probe_sz]
        if len(probe) < probe_sz:
            continue
        expected_hit = a_st + orig_len
        search_start = max(a_st + min_mono, expected_hit - search_slack)
        search_end = min(L_pol, expected_hit + search_slack + probe_sz)
        if search_start >= search_end - probe_sz:
            continue
        region = pol_ext[search_start:search_end]
        aln = edlib.align(probe, region, mode="HW", task="locations", k=k_max)
        if not isinstance(aln, dict):
            continue
        ed = aln.get("editDistance", -1)
        locs = aln.get("locations")
        if ed == -1 or not isinstance(locs, list) or not locs:
            continue
        for loc in locs:
            if isinstance(loc, (tuple, list)) and len(loc) == 2:
                hit = search_start + int(loc[0])
                monomer_len = hit - a_st
                if min_mono <= monomer_len <= max_mono:
                    candidates.append((a_idx, a_st, hit, monomer_len, int(ed)))

    if candidates:
        tol = max(50, int(orig_len * 0.005))
        best_cluster_key: Optional[Tuple[int, float, int]] = None
        best_cut: Optional[Tuple[int, int]] = None
        for _a_idx, _a_st, _hit, ref_len, _ed in candidates:
            # 每个锚点至多贡献 1 票（选择最接近 ref_len 的命中）
            by_anchor: Dict[int, Tuple[int, int, int, int]] = {}
            for c_idx, c_st, c_hit, c_len, c_ed in candidates:
                diff = abs(c_len - ref_len)
                if diff <= tol:
                    prev = by_anchor.get(c_idx)
                    if prev is None or (diff, c_ed) < (abs(prev[2] - ref_len), prev[3]):
                        by_anchor[c_idx] = (c_st, c_hit, c_len, c_ed)
            votes = len(by_anchor)
            mean_ed = sum(v[3] for v in by_anchor.values()) / float(max(1, votes))
            lens_sorted = sorted(v[2] for v in by_anchor.values())
            med_len = lens_sorted[len(lens_sorted) // 2]
            key = (votes, -mean_ed, -abs(med_len - orig_len))
            if best_cluster_key is None or key > best_cluster_key:
                best_cluster_key = key
                first_anchor = by_anchor[min(by_anchor.keys())]
                best_cut = (first_anchor[0], first_anchor[1])
        if best_cut is not None:
            return pol_ext[best_cut[0]:best_cut[1]]

    # 全部锚点探针失配时优先回退原始序列，防止静默硬截断引入移码
    if fallback_orig_seq is not None:
        return fallback_orig_seq
    # 回退: 从安全内部起点截取 orig_len，避开最左端欠打磨区
    mid = anchor_starts[0]
    end_cut = min(L_pol, mid + orig_len)
    return pol_ext[mid:end_cut]


class HierarchicalPolisher:
    """
    Production-grade Hierarchical Multi-Pass Genomic Polisher:
    - Single-pass minimap2 read assignment across all contigs (no global read_ids[:300] broadcast!)
    - Per-contig stratified read sampling (~80x cap; 100% kept for <=80x replicons/phages/low-abundance species)
    - Multi-round SIMD-POA racon polishing in Linux native /tmp with circular overhang buffer protection
    - Evidence-based strand-concordant homopolymer calibration using minimap2 --eqx CIGAR observations
    """

    def __init__(
        self,
        passes: int = 3,
        enable_pore_inversion: bool = True,
        enable_pileup_refinement: bool = True,
        max_workers: Optional[int] = None,
        target_coverage: float = 80.0,
        enable_medaka: bool = False,
    ):
        self.passes = max(1, min(6, int(passes)))
        self.enable_pore_inversion = enable_pore_inversion
        self.enable_pileup_refinement = enable_pileup_refinement
        self.target_coverage = float(target_coverage)
        self.enable_medaka = bool(enable_medaka)
        from src.core.resource_guard import get_safe_cpu_budget

        if max_workers is None:
            self.max_workers = get_safe_cpu_budget(reserve_cores=2, max_cap=12)
        else:
            self.max_workers = max(1, min(16, int(max_workers)))

    def _run_racon_passes(
        self,
        draft_seq: str,
        reads_target: str,
        work_slot: str,
        is_circular: bool,
        mm2_cmd: List[str],
        racon_cmd: List[str],
        use_wsl: bool,
        threads: int,
        logger_fn: Optional[Callable[[str], None]] = None,
        contig_label: str = "contig",
    ) -> str:
        def _log(msg: str) -> None:
            if logger_fn:
                logger_fn(msg)

        orig_len = len(draft_seq)
        use_circ_rotate = is_circular and orig_len >= 3000
        tmp_draft = f"{work_slot}/draft.fasta"
        tmp_paf = f"{work_slot}/align.paf"
        tmp_pol = f"{work_slot}/polished.fasta"
        t_str = str(max(1, threads))

        tier_configs = [
            {"w": 500, "m": 8, "x": -6, "g": -8},
            {"w": 500, "m": 8, "x": -6, "g": -8},
            {"w": 300, "m": 8, "x": -6, "g": -8},
        ]

        cur_seq = draft_seq
        for p_idx in range(self.passes):
            t_pass = time.time()
            cfg = tier_configs[min(p_idx, len(tier_configs) - 1)]
            cur_len = len(cur_seq)

            if use_circ_rotate:
                # 每一轮都挂上充足的头尾缓冲，打磨后完全丢弃两端边缘欠打磨区并截取绝对内部 1.0x 单倍体
                overhang_bp = min(20000, max(6000, cur_len // 3))
                if overhang_bp >= cur_len:
                    overhang_bp = cur_len // 2
                # 第二轮起先旋转半圈，确保任何接缝都在中心充分打磨
                if p_idx > 0:
                    rot_shift = cur_len // 2
                    pass_input_base = cur_seq[rot_shift:] + cur_seq[:rot_shift]
                else:
                    pass_input_base = cur_seq
                pass_ext = pass_input_base + pass_input_base[:overhang_bp]
            else:
                overhang_bp = 0
                pass_input_base = cur_seq
                pass_ext = cur_seq

            _write_text_to_target(f">{contig_label}\n{pass_ext}\n", tmp_draft, use_wsl)

            rc_map = _run_cmd_to_file(
                mm2_cmd + ["-x", "map-ont", "--secondary=no", "-t", t_str, tmp_draft, reads_target],
                out_path_native=(None if use_wsl else tmp_paf),
                out_path_wsl=(tmp_paf if use_wsl else None),
                is_wsl=use_wsl,
            )
            if rc_map != 0:
                break

            paf_sz = get_wsl_file_size(tmp_paf) if use_wsl else (os.path.getsize(tmp_paf) if os.path.exists(tmp_paf) else 0)
            if paf_sz < 80:
                break

            rc_rac = _run_cmd_to_file(
                racon_cmd + [
                    "-t", t_str,
                    "-m", str(cfg["m"]),
                    "-x", str(cfg["x"]),
                    "-g", str(cfg["g"]),
                    "-w", str(cfg["w"]),
                    reads_target, tmp_paf, tmp_draft,
                ],
                out_path_native=(None if use_wsl else tmp_pol),
                out_path_wsl=(tmp_pol if use_wsl else None),
                is_wsl=use_wsl,
            )
            if rc_rac != 0:
                break

            p_seq = _read_fasta_single(tmp_pol, use_wsl)
            if p_seq and len(p_seq) >= max(500, int(len(pass_ext) * 0.5)):
                delta = len(p_seq) - len(pass_ext)
                prev_seq = cur_seq
                if use_circ_rotate:
                    cur_seq = _extract_interior_circular_monomer(
                        p_seq, overhang_bp, cur_len, fallback_orig_seq=cur_seq
                    )
                    converged = p_seq == pass_ext
                else:
                    cur_seq = p_seq
                    converged = cur_seq == prev_seq
                _log(
                    f"          -> [{contig_label} racon Pass {p_idx + 1}/{self.passes} w={cfg['w']}] "
                    f"({time.time() - t_pass:.2f}s, len={len(cur_seq):,}, delta={delta:+d} bp)"
                )
                if converged:
                    _log(f"          -> [{contig_label} racon] Zero base change at Pass {p_idx + 1}; converged.")
                    break
            else:
                break

        # 真实双链 Phred 加权全位点堆叠校准 (同聚物 >=2 bp + 非同聚物 SNP + 1-5 bp 短 Indel，支持环状接缝无盲区旋转)
        if self.enable_pileup_refinement and len(cur_seq) >= 500:
            cur_seq, n_hp_fixed = self._calibrate_homopolymers_with_reads(
                cur_seq, reads_target, work_slot, mm2_cmd, use_wsl, threads, contig_label, is_circular=is_circular
            )
            if n_hp_fixed > 0:
                _log(f"          -> [{contig_label} Pileup-Cal] Verified & calibrated {n_hp_fixed} site(s).")

        # 可选 medaka 探测钩子（默认关闭；工具不可用时零报错静默跳过）
        if self.enable_medaka and len(cur_seq) >= 500:
            cur_seq = self._run_medaka_if_available(
                cur_seq, reads_target, work_slot, threads, logger_fn, contig_label
            )

        return cur_seq

    def _run_medaka_if_available(
        self,
        draft_seq: str,
        reads_target: str,
        work_slot: str,
        threads: int,
        logger_fn: Optional[Callable[[str], None]],
        contig_label: str,
    ) -> str:
        medaka_cmd, _medaka_wsl = _get_tool_runner("medaka_consensus")
        if not medaka_cmd:
            return draft_seq
        tmp_draft = f"{work_slot}/medaka_draft.fasta"
        out_dir = f"{work_slot}/medaka_out"
        _write_text_to_target(f">{contig_label}\n{draft_seq}\n", tmp_draft, _medaka_wsl)
        cmd = medaka_cmd + [
            "-i", reads_target,
            "-d", tmp_draft,
            "-o", out_dir,
            "-t", str(max(1, threads)),
        ]
        try:
            res = run_process(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=False)
            if res.returncode != 0:
                logger.debug("medaka_consensus 退出码非零 (%s): rc=%s", contig_label, res.returncode)
                return draft_seq
            pol_path = f"{out_dir}/consensus.fasta"
            m_seq = _read_fasta_single(pol_path, _medaka_wsl)
            if m_seq and len(m_seq) >= max(500, int(len(draft_seq) * 0.5)):
                if logger_fn:
                    logger_fn(f"          -> [{contig_label} medaka] Refined sequence len={len(m_seq):,} bp.")
                return m_seq
        except (OSError, subprocess.SubprocessError) as exc:
            logger.debug("调用 medaka_consensus 失败 (%s): %s", contig_label, exc)
        return draft_seq

    def _calibrate_homopolymers_with_reads(
        self,
        draft_seq: str,
        reads_target: str,
        work_slot: str,
        mm2_cmd: List[str],
        use_wsl: bool,
        threads: int,
        contig_label: str,
        is_circular: bool = False,
    ) -> Tuple[str, int]:
        orig_len = len(draft_seq)
        use_circ_wrap = is_circular and orig_len >= 2000
        if use_circ_wrap:
            rot_shift = orig_len // 2
            rot_base = draft_seq[rot_shift:] + draft_seq[:rot_shift]
            overhang_bp = min(12000, max(1200, orig_len // 3))
            if overhang_bp >= orig_len:
                overhang_bp = orig_len // 2
            ref_work = rot_base + rot_base[:overhang_bp]
        else:
            overhang_bp = 0
            ref_work = draft_seq

        tmp_ref = f"{work_slot}/hp_ref.fasta"
        _write_text_to_target(f">{contig_label}\n{ref_work}\n", tmp_ref, use_wsl)
        sec_args = ["--secondary=yes", "-N", "2"] if use_circ_wrap else ["--secondary=no"]
        cmd = mm2_cmd + ["-a", "-x", "map-ont", "--eqx", *sec_args, "-t", str(max(1, threads)), tmp_ref, reads_target]
        proc = popen_process(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1048576,
        )
        try:
            if proc.stdout is None:
                return draft_seq, 0
            calibrated, n_fixed = _calibrate_homopolymers_from_sam_stream(
                ref_work,
                proc.stdout,
                min_hp_len=2,
                enable_snp=True,
                enable_short_indel=True,
                circular_orig_len=(orig_len if use_circ_wrap else 0),
            )
        finally:
            if proc.stdout is not None:
                proc.stdout.close()
            proc.wait()
        if use_circ_wrap and len(calibrated) >= max(500, int(orig_len * 0.7)):
            if n_fixed == 0:
                return draft_seq, 0
            mono = _extract_interior_circular_monomer(
                calibrated, overhang_bp, orig_len, fallback_orig_seq=draft_seq
            )
            return (mono if len(mono) >= 500 else draft_seq), n_fixed
        return (calibrated if len(calibrated) >= 500 else draft_seq), n_fixed

    @staticmethod
    def _parse_paf_divergence(tags: List[str], n_match: int, aln_len: int) -> float:
        dv_val: Optional[float] = None
        de_val: Optional[float] = None
        for tag in tags:
            if tag.startswith("dv:f:"):
                try:
                    dv_val = float(tag[5:])
                    break
                except ValueError:
                    dv_val = None
            elif tag.startswith("de:f:") and de_val is None:
                try:
                    de_val = float(tag[5:])
                except ValueError:
                    de_val = None
        if dv_val is None:
            dv_val = de_val if de_val is not None else (1.0 - n_match / float(max(1, aln_len)))
        return max(0.0, min(1.0, dv_val))

    def _collect_best_paf_hits(
        self,
        paf_path: str,
        contig_set: Set[str],
        use_wsl: bool,
    ) -> Dict[str, Tuple[Tuple[float, int, int, int], str, int, int, str, int]]:
        best_by_read: Dict[str, Tuple[Tuple[float, int, int, int], str, int, int, str, int]] = {}
        if use_wsl:
            proc = popen_process(
                [*build_wsl_prefix(), "cat", paf_path],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1048576,
            )
            line_iter: Any = proc.stdout if proc.stdout is not None else []
        else:
            proc = None
            line_iter = open(paf_path, "r", encoding="utf-8", errors="ignore")

        try:
            for line in line_iter:
                parts = line.rstrip("\r\n").split("\t")
                if len(parts) < 12:
                    continue
                t_id = parts[5]
                if t_id not in contig_set:
                    continue
                aln_len = int(parts[10])
                t_start = int(parts[7])
                t_end = int(parts[8])
                if aln_len < 300 or t_end <= t_start:
                    continue
                q_id = parts[0]
                strand = "-" if parts[4] == "-" else "+"
                n_match = int(parts[9])
                mapq = int(parts[11])
                dv_val = self._parse_paf_divergence(parts[12:], n_match, aln_len)
                rank = (dv_val, -mapq, -n_match, -aln_len)
                prev = best_by_read.get(q_id)
                if prev is None or rank < prev[0]:
                    best_by_read[q_id] = (rank, t_id, t_start, t_end, strand, aln_len)
        finally:
            if proc is not None:
                if proc.stdout is not None:
                    proc.stdout.close()
                proc.wait()
            else:
                line_iter.close()
        return best_by_read

    @staticmethod
    def _sample_contig_reads_binned(
        entries: List[Tuple[Tuple[float, int, int, int], str, int, int, str, int]],
        c_len: int,
        bin_size: int,
        total_cap: int,
        half_cap: int,
    ) -> List[str]:
        if not entries:
            return []
        n_bins = max(1, (c_len + bin_size - 1) // bin_size)
        has_fwd_bin = bytearray(n_bins)
        has_rev_bin = bytearray(n_bins)
        for _rk, _qid, t_s, t_e, strand, _al in entries:
            b_lo = max(0, min(n_bins - 1, t_s // bin_size))
            b_hi = max(b_lo, min(n_bins - 1, (t_e - 1) // bin_size))
            target_has = has_rev_bin if strand == "-" else has_fwd_bin
            for b in range(b_lo, b_hi + 1):
                target_has[b] = 1

        fwd_bin_cov = array.array("I", [0]) * n_bins
        rev_bin_cov = array.array("I", [0]) * n_bins
        fwd_cap = array.array("I", [half_cap if has_rev_bin[b] else total_cap for b in range(n_bins)])
        rev_cap = array.array("I", [half_cap if has_fwd_bin[b] else total_cap for b in range(n_bins)])
        open_bins = sum(1 for b in range(n_bins) if has_fwd_bin[b] or has_rev_bin[b])

        # 优先按 (-mapq, dv, -n_match, -aln_len, read_id) 排序：
        # 兼容既有元组格式 (dv, -mapq, -n_match, -aln_len)，确保唯一侧翼高 MAPQ 读段不被重复区短读挤掉
        entries.sort(key=lambda item: (item[0][1], item[0][0], item[0][2], item[0][3], item[1]))
        chosen: List[str] = []
        for _rk, q_id, t_s, t_e, strand, _al in entries:
            if open_bins <= 0:
                break
            b_lo = max(0, min(n_bins - 1, t_s // bin_size))
            b_hi = max(b_lo, min(n_bins - 1, (t_e - 1) // bin_size))
            if strand == "-":
                need_read = any(rev_bin_cov[b] < rev_cap[b] for b in range(b_lo, b_hi + 1))
            else:
                need_read = any(fwd_bin_cov[b] < fwd_cap[b] for b in range(b_lo, b_hi + 1))
            if not need_read:
                continue
            chosen.append(q_id)
            for b in range(b_lo, b_hi + 1):
                was_open = (
                    (has_fwd_bin[b] and fwd_bin_cov[b] < fwd_cap[b])
                    or (has_rev_bin[b] and rev_bin_cov[b] < rev_cap[b])
                )
                if strand == "-":
                    rev_bin_cov[b] += 1
                else:
                    fwd_bin_cov[b] += 1
                still_open = (
                    (has_fwd_bin[b] and fwd_bin_cov[b] < fwd_cap[b])
                    or (has_rev_bin[b] and rev_bin_cov[b] < rev_cap[b])
                )
                if was_open and not still_open:
                    open_bins -= 1
        return chosen

    def _assign_reads_single_pass(
        self,
        contigs: List[Tuple[str, str, bool]],
        fq_target: str,
        work_root: str,
        mm2_cmd: List[str],
        use_wsl: bool,
        threads: int,
    ) -> Tuple[Dict[str, List[str]], Dict[str, float]]:
        """
        单次 minimap2 -x map-ont --secondary=no 将全量读段比对到全部草图 contig：
        1. 按 read_id 执行全局单倍型唯一归属（优先低 dv/de、高 MAPQ、高 n_match、长 aln_len），
           防止近缘菌株/单倍型抛光串扰产生嵌合；
        2. 对每条 contig 按 1 kb 空间分窗均匀抽样（上限 self.target_coverage，正负链各占一半配额，
           对方链完全空缺时不饿死单链读段）。
        """
        drafts_path = f"{work_root}/all_drafts.fasta"
        paf_path = f"{work_root}/global_assign.paf"
        _write_text_to_target("".join(f">{name}\n{seq}\n" for name, seq, _ in contigs), drafts_path, use_wsl)

        rc = _run_cmd_to_file(
            mm2_cmd + ["-x", "map-ont", "--secondary=no", "-t", str(max(1, threads)), drafts_path, fq_target],
            out_path_native=(None if use_wsl else paf_path),
            out_path_wsl=(paf_path if use_wsl else None),
            is_wsl=use_wsl,
        )
        contig_lens = {name: len(seq) for name, seq, _ in contigs}
        best_by_read = self._collect_best_paf_hits(paf_path, set(contig_lens.keys()), use_wsl) if rc == 0 else {}

        buckets: Dict[str, List[Tuple[Tuple[float, int, int, int], str, int, int, str, int]]] = {
            name: [] for name, _, _ in contigs
        }
        aligned_bp: Dict[str, int] = {name: 0 for name, _, _ in contigs}
        for q_id, (rank, t_id, t_start, t_end, strand, aln_len) in best_by_read.items():
            buckets[t_id].append((rank, q_id, t_start, t_end, strand, aln_len))
            aligned_bp[t_id] += aln_len

        total_cap = max(1, int(math.ceil(max(1.0, self.target_coverage))))
        half_cap = max(1, int(math.ceil(max(1.0, self.target_coverage) / 2.0)))
        assigned_ids: Dict[str, List[str]] = {}
        depths: Dict[str, float] = {}
        for name, _seq, _ in contigs:
            c_len = max(1, contig_lens[name])
            depths[name] = round(aligned_bp[name] / float(c_len), 1)
            assigned_ids[name] = self._sample_contig_reads_binned(buckets[name], c_len, 1000, total_cap, half_cap)
        return assigned_ids, depths

    def _try_split_fastq_wsl(
        self,
        read_to_contigs: Dict[str, List[str]],
        active_contigs: List[str],
        fq_target_wsl: str,
        work_root: str,
        out_handle_cap: int,
    ) -> Optional[Dict[str, str]]:
        assign_tsv_wsl = f"{work_root}/assign.tsv"
        assign_content = "".join(f"{rid}\t{','.join(c_list)}\n" for rid, c_list in read_to_contigs.items())
        try:
            write_text_to_wsl(assign_content, assign_tsv_wsl)
            res = run_process(
                [
                    *build_wsl_prefix(),
                    "python3",
                    "-c",
                    _WSL_FAST_SPLIT_SCRIPT,
                    fq_target_wsl,
                    assign_tsv_wsl,
                    work_root,
                    str(out_handle_cap),
                ],
                capture_output=True,
                text=True,
            )
            if res.returncode != 0:
                logger.warning("WSL 单次 FASTQ 切分失败 (rc=%s)，回退本地 LRU 切分", res.returncode)
                return None
            active_set = set(active_contigs)
            written_names = [
                ln.strip() for ln in (res.stdout or "").splitlines() if ln.strip() in active_set
            ]
            if written_names:
                return {c_name: f"{work_root}/reads_{c_name}.fastq" for c_name in written_names}
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            logger.warning("WSL 单次 FASTQ 切分异常，回退本地 LRU 切分: %s", exc)
        return None

    def _split_fastq_by_assignment(
        self,
        fq_source_local: str,
        assigned_ids: Dict[str, List[str]],
        work_root: str,
        use_wsl: bool,
        max_open_handles: int = 64,
        fq_target_wsl: Optional[str] = None,
    ) -> Dict[str, str]:
        """
        单次流式扫描原始 FASTQ，将专属读段分发写入每条 contig 独立的 FASTQ 文件，
        完整保留原始碱基质量值。
        - WSL 模式且提供 fq_target_wsl 时，将 assign.tsv 一次传入 WSL，由单次 python3
          进程直接流式切分输出至 {work_root}/reads_{c_name}.fastq，消除 N 次 copy_to_wsl；
        - 本地模式或 WSL 快路径不可用时，回退至活跃句柄 LRU 池 + 分组缓冲刷盘策略，
          同时打开的文件句柄数严格 <= max_open_handles。
        """
        read_to_contigs: Dict[str, List[str]] = collections.defaultdict(list)
        active_contigs: List[str] = []
        for c_name, rids in assigned_ids.items():
            if not rids:
                continue
            active_contigs.append(c_name)
            for rid in rids:
                read_to_contigs[rid].append(c_name)

        if not active_contigs:
            return {}

        out_handle_cap = max(1, int(max_open_handles) - 1)
        if use_wsl and fq_target_wsl and all(_SAFE_CONTIG_RE.fullmatch(c_name) for c_name in active_contigs):
            fast_res = self._try_split_fastq_wsl(
                read_to_contigs, active_contigs, fq_target_wsl, work_root, out_handle_cap
            )
            if fast_res is not None:
                return fast_res

        contig_fq_paths: Dict[str, str] = {}
        local_stage = tempfile.mkdtemp(prefix="ngcs_split_")
        open_handles: collections.OrderedDict[str, Any] = collections.OrderedDict()
        local_files: Dict[str, str] = {
            c_name: os.path.join(local_stage, f"c_{idx:05d}.fastq")
            for idx, c_name in enumerate(active_contigs)
        }
        buffers: Dict[str, List[str]] = collections.defaultdict(list)
        written_contigs: Set[str] = set()
        buffered_total = 0

        def _get_handle(c_name: str) -> Any:
            fh = open_handles.get(c_name)
            if fh is not None:
                open_handles.move_to_end(c_name)
                return fh
            if len(open_handles) >= out_handle_cap:
                _old_name, old_fh = open_handles.popitem(last=False)
                old_fh.close()
            fh = open(local_files[c_name], "a", encoding="utf-8")
            open_handles[c_name] = fh
            return fh

        def _flush_one(c_name: str) -> None:
            chunks = buffers.get(c_name)
            if not chunks:
                return
            fh = _get_handle(c_name)
            fh.write("".join(chunks))
            chunks.clear()
            written_contigs.add(c_name)

        def _flush_all() -> None:
            nonlocal buffered_total
            for c_name in list(buffers.keys()):
                _flush_one(c_name)
            buffered_total = 0

        try:
            with open(fq_source_local, "r", encoding="utf-8", errors="ignore") as f_in:
                buf: List[str] = []
                cur_id = ""
                for idx, line in enumerate(f_in):
                    m = idx % 4
                    if m == 0:
                        tok = line.strip().split()
                        cur_id = tok[0][1:] if tok and tok[0].startswith("@") else (tok[0] if tok else "")
                        buf = [line]
                    else:
                        buf.append(line)
                        if m == 3 and cur_id in read_to_contigs:
                            rec = "".join(buf)
                            for c_name in read_to_contigs[cur_id]:
                                buffers[c_name].append(rec)
                                buffered_total += 1
                                if len(buffers[c_name]) >= 64:
                                    _flush_one(c_name)
                            if buffered_total >= 4096:
                                _flush_all()
            _flush_all()
            for fh in open_handles.values():
                fh.close()
            open_handles.clear()
            contig_fq_paths = self._publish_split_fastq_files(
                active_contigs, written_contigs, local_files, work_root, use_wsl
            )
        finally:
            for c_name, fh in open_handles.items():
                try:
                    fh.close()
                except OSError as exc:
                    logger.debug("关闭临时 FASTQ 句柄失败 (%s): %s", c_name, exc)
            open_handles.clear()
            shutil.rmtree(local_stage, ignore_errors=True)

        return contig_fq_paths

    @staticmethod
    def _publish_split_fastq_files(
        active_contigs: List[str],
        written_contigs: Set[str],
        local_files: Dict[str, str],
        work_root: str,
        use_wsl: bool,
    ) -> Dict[str, str]:
        contig_fq_paths: Dict[str, str] = {}
        for c_name in active_contigs:
            if c_name not in written_contigs:
                continue
            p_local = local_files[c_name]
            if not os.path.exists(p_local):
                continue
            if use_wsl:
                dst = f"{work_root}/reads_{c_name}.fastq"
                copy_to_wsl(p_local, dst)
            else:
                dst = os.path.join(work_root, f"reads_{c_name}.fastq")
                shutil.copy2(p_local, dst)
            contig_fq_paths[c_name] = dst
        return contig_fq_paths

    def polish_contigs_targeted(
        self,
        contigs: List[Tuple[str, str, bool]],
        fastq_path: str,
        logger_fn: Optional[Callable[[str], None]] = None,
    ) -> Tuple[List[Tuple[str, str, bool]], Dict[str, float]]:
        """
        面向多染色体/宿主+噬菌体/宏基因组的定向打磨入口:
        1. 单次全量 minimap2 分配每条 contig 的专属读段并计算精确深度;
        2. 并行执行每条 contig 的独立多轮 racon（含 circular overhang 保护）;
        3. 执行真实双链同聚物贝叶斯校准（--eqx CIGAR 证据驱动）。
        """
        def _log(msg: str) -> None:
            if logger_fn:
                logger_fn(msg)

        if not contigs:
            return [], {}

        mm2_cmd, mm2_wsl = _get_tool_runner("minimap2")
        racon_cmd, racon_wsl = _get_tool_runner("racon")
        if not mm2_cmd or not racon_cmd or not fastq_path or not os.path.exists(fastq_path):
            _log("      >>> [Targeted Polisher] minimap2/racon unavailable; returning draft sequences.")
            return list(contigs), {}

        use_wsl = mm2_wsl or racon_wsl
        slot = make_task_temp_dir("ngcs_pol", use_wsl=use_wsl)
        if use_wsl:
            fq_target = f"{slot}/all_polish_reads.fastq"
            copy_to_wsl(fastq_path, fq_target)
        else:
            fq_target = os.path.join(slot, "all_polish_reads.fastq")
            shutil.copy2(fastq_path, fq_target)

        try:
            t0 = time.time()
            assigned_ids, depth_map = self._assign_reads_single_pass(
                contigs, fq_target, slot, mm2_cmd, use_wsl, self.max_workers
            )
            _log(
                f"      >>> [Targeted Read Assignment] Mapped full read pool to {len(contigs)} contig(s) "
                f"in {time.time() - t0:.2f}s."
            )
            for c_name, c_seq, _ in contigs:
                _log(
                    f"          * {c_name}: len={len(c_seq):,} bp | depth={depth_map.get(c_name, 0.0):.1f}x "
                    f"| assigned_reads={len(assigned_ids.get(c_name, [])):,}"
                )

            contig_fq_map = self._split_fastq_by_assignment(
                fastq_path,
                assigned_ids,
                slot,
                use_wsl,
                fq_target_wsl=(fq_target if use_wsl else None),
            )

            n_active = max(1, len(contigs))
            par_workers = max(1, min(n_active, self.max_workers, 6))
            threads_per_worker = max(1, self.max_workers // par_workers)

            def _polish_one(item: Tuple[int, str, str, bool]) -> Tuple[int, str, str, bool]:
                idx, c_name, c_seq, is_circ = item
                c_fq = contig_fq_map.get(c_name)
                if not c_fq or len(c_seq) < 500:
                    return idx, c_name, c_seq, is_circ
                c_slot = f"{slot}/c_{idx:04d}"
                if use_wsl:
                    run_process([*build_wsl_prefix(), "mkdir", "-p", c_slot], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                else:
                    os.makedirs(c_slot, exist_ok=True)
                polished = self._run_racon_passes(
                    draft_seq=c_seq,
                    reads_target=c_fq,
                    work_slot=c_slot,
                    is_circular=is_circ,
                    mm2_cmd=mm2_cmd,
                    racon_cmd=racon_cmd,
                    use_wsl=use_wsl,
                    threads=threads_per_worker,
                    logger_fn=logger_fn,
                    contig_label=c_name,
                )
                return idx, c_name, polished, is_circ

            items = [(i, name, seq, circ) for i, (name, seq, circ) in enumerate(contigs)]
            if par_workers > 1 and len(items) > 1:
                with ThreadPoolExecutor(max_workers=par_workers) as pool:
                    done = list(pool.map(_polish_one, items))
            else:
                done = [_polish_one(it) for it in items]

            done.sort(key=lambda x: x[0])
            polished_contigs = [(name, seq, circ) for _, name, seq, circ in done]
            return polished_contigs, depth_map
        finally:
            remove_task_temp_dir(slot, use_wsl=use_wsl)

    def polish(
        self,
        draft_seq: str,
        read_ids: List[str],
        read_store: ReadStore,
        fastq_path: Optional[str] = None,
        is_circular: bool = True,
        circular_overhang_bp: int = 20000,
        logger_fn=None,
    ) -> str:
        """
        Backward-compatible single-contig polishing interface.
        When fastq_path and racon/minimap2 are available, runs targeted polishing on the full read pool
        (or provided read_ids if read_store has substantial coverage).
        """
        def _log(msg: str) -> None:
            if logger_fn:
                logger_fn(msg)

        cur_seq = draft_seq
        if len(cur_seq) < 500:
            return cur_seq

        mm2_cmd, mm2_wsl = _get_tool_runner("minimap2")
        racon_cmd, racon_wsl = _get_tool_runner("racon")
        if mm2_cmd and racon_cmd and fastq_path and os.path.exists(fastq_path):
            polished_list, _ = self.polish_contigs_targeted(
                [("contig_1", cur_seq, is_circular)],
                fastq_path=fastq_path,
                logger_fn=logger_fn,
            )
            if polished_list:
                return polished_list[0][1]
            return cur_seq

        # Fallback: pure-Python DAG-POA engine
        pass_configs = [
            (1200, 150, 30),
            (1000, 100, 35),
            (800, 80, 40),
        ]
        for p_idx in range(min(self.passes, len(pass_configs))):
            w_len, ovlp, d_max = pass_configs[p_idx]
            t0 = time.time()
            _log(f"      >>> [Hierarchical Polish Pass {p_idx + 1}/{self.passes}] Window={w_len}bp, Depth={d_max}X ({len(cur_seq):,} bp)...")
            polished_pass = polish_genomic_contig(
                cur_seq,
                read_ids,
                read_store,
                window_size=w_len,
                overlap=ovlp,
                max_depth=d_max,
            )
            delta_shift = abs(len(polished_pass) - len(cur_seq))
            _log(f"          -> Pass {p_idx + 1} Done ({time.time() - t0:.2f} s, Net Shift = {delta_shift} bp, Len = {len(polished_pass):,} bp)")
            cur_seq = polished_pass

        return cur_seq
