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
    copy_to_wsl,
    make_task_temp_dir,
    popen_process,
    remove_task_temp_dir,
    resolve_tool_runner,
    to_exec_path,
    write_text_to_wsl,
)

logger = logging.getLogger("Assembly.NGCS.ShortRead.PolypolishLite")

_CIGAR_RE = re.compile(r"(\d+)([MIDNSHP=X])")
_DEFAULT_MAX_INSERT = 1500
_FR_OVERLAP_TOLERANCE = 10
_END_TRIM_BP = 3
_MIN_BASE_QUAL = 15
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


class _ScaffoldPileup:
    """单条 scaffold 的内存紧凑稀疏统计器（array('f') 深度 + 稀疏变异字典）。"""

    __slots__ = ("ref_seq", "length", "eff_depth", "snp_votes", "indel_votes")

    def __init__(self, ref_seq: str) -> None:
        self.ref_seq = ref_seq.upper()
        self.length = len(self.ref_seq)
        self.eff_depth = array("f", [0.0]) * self.length
        self.snp_votes: Dict[int, Dict[str, float]] = {}
        self.indel_votes: Dict[Tuple[int, int, str], float] = defaultdict(float)


def _parse_cigar_ops(cigar: str) -> List[Tuple[int, str]]:
    """解析 CIGAR 字符串为 (长度, 操作符) 列表。"""
    if not cigar or cigar == "*":
        return []
    return [(int(length), op) for length, op in _CIGAR_RE.findall(cigar)]


def _cigar_ref_span(ops: List[Tuple[int, str]]) -> int:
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
    """判定两条命中是否构成合法同 scaffold 内向 FR 配对且插入片段长度 <= max_insert_size。"""
    if h1.rname != h2.rname or h1.is_rev == h2.is_rev:
        return False
    fwd, rev = (h1, h2) if not h1.is_rev else (h2, h1)
    if fwd.pos > rev.pos + _FR_OVERLAP_TOLERANCE:
        return False
    if rev.ref_end < fwd.pos:
        return False
    frag_len = max(fwd.ref_end, rev.ref_end) - min(fwd.pos, rev.pos)
    return 0 < frag_len <= max_insert_size


def _filter_pair_alignments_fr(
    r1_hits: List[_SamHit],
    r2_hits: List[_SamHit],
    max_insert_size: int = _DEFAULT_MAX_INSERT,
) -> Tuple[List[_SamHit], List[_SamHit]]:
    """
    双端 FR 插入片段方向与距离过滤：
    若存在至少一对合法 FR 配对，则仅保留参与合法 FR 配对的命中，剔除嵌合/异常距离/错误方向记录。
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

    return u1, u2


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


def _accumulate_hit(pileup: _ScaffoldPileup, hit: _SamHit, weight: float) -> None:
    """解析单条比对 CIGAR 并按等权 weight 累加高质量碱基深度、SNP 与 1–15 bp Indel。"""
    if weight <= 0.0:
        return
    ops = _parse_cigar_ops(hit.cigar)
    if not ops:
        return

    ref_seq = pileup.ref_seq
    ref_len = pileup.length
    eff_depth = pileup.eff_depth
    q_seq = hit.seq.upper()
    q_len = len(q_seq)
    qual = hit.qual
    has_qual = bool(qual) and qual != "*" and len(qual) == q_len
    qual_thr = _MIN_BASE_QUAL + 33
    min_q_pos = _END_TRIM_BP
    max_q_pos = q_len - _END_TRIM_BP

    r_pos = hit.pos
    q_pos = 0

    for op_len, op in ops:
        if op in ("M", "=", "X"):
            for i in range(op_len):
                rp = r_pos + i
                qp = q_pos + i
                if rp < 0 or rp >= ref_len or qp >= q_len:
                    continue
                if qp < min_q_pos or qp >= max_q_pos:
                    continue
                if has_qual and ord(qual[qp]) < qual_thr:
                    continue
                qb = q_seq[qp]
                if qb not in _VALID_BASES:
                    continue
                eff_depth[rp] += weight
                rb = ref_seq[rp]
                if qb != rb:
                    entry = pileup.snp_votes.get(rp)
                    if entry is None:
                        pileup.snp_votes[rp] = {qb: weight}
                    else:
                        entry[qb] = entry.get(qb, 0.0) + weight
            r_pos += op_len
            q_pos += op_len
        elif op == "I":
            if 1 <= op_len <= _MAX_INDEL_LEN and q_pos >= min_q_pos and (q_pos + op_len) <= max_q_pos:
                if _has_sufficient_qual(qual if has_qual else "*", q_pos, q_pos + op_len):
                    ins_seq = q_seq[q_pos : q_pos + op_len]
                    if "N" not in ins_seq and 0 <= r_pos <= ref_len:
                        n_pos, n_del, n_alt = _left_normalize_indel(ref_seq, r_pos, 0, ins_seq)
                        pileup.indel_votes[(n_pos, n_pos + n_del, n_alt)] += weight
            q_pos += op_len
        elif op == "D":
            if 1 <= op_len <= _MAX_INDEL_LEN and q_pos >= min_q_pos and q_pos <= max_q_pos:
                if r_pos >= 0 and r_pos + op_len <= ref_len:
                    # 原始缺失坐标补记跨越深度，避免同聚物左对齐后双倍计入
                    for dp in range(r_pos, r_pos + op_len):
                        eff_depth[dp] += weight
                    n_pos, n_del, n_alt = _left_normalize_indel(ref_seq, r_pos, op_len, "")
                    pileup.indel_votes[(n_pos, n_pos + n_del, n_alt)] += weight
            r_pos += op_len
        elif op == "N":
            r_pos += op_len
        elif op == "S":
            q_pos += op_len
        # H 与 P 不消耗参考或 SEQ 坐标


def _flush_read_group(
    pileups: Dict[str, _ScaffoldPileup],
    r1_hits: List[_SamHit],
    r2_hits: List[_SamHit],
    *,
    is_paired: bool,
    max_insert_size: int,
) -> None:
    """对当前读段（或读段对）执行 FR 过滤与 1/n 等权分摊后累加至 pileup。"""
    if is_paired:
        kept_r1, kept_r2 = _filter_pair_alignments_fr(r1_hits, r2_hits, max_insert_size=max_insert_size)
    else:
        kept_r1 = _dedup_hits(r1_hits)
        kept_r2 = []

    if kept_r1:
        w1 = 1.0 / float(len(kept_r1))
        for h in kept_r1:
            pileup = pileups.get(h.rname)
            if pileup is not None:
                _accumulate_hit(pileup, h, w1)

    if kept_r2:
        w2 = 1.0 / float(len(kept_r2))
        for h in kept_r2:
            pileup = pileups.get(h.rname)
            if pileup is not None:
                _accumulate_hit(pileup, h, w2)


def _ingest_sam_stream(
    sam_lines: Iterable[str],
    pileups: Dict[str, _ScaffoldPileup],
    *,
    is_paired: bool,
    max_insert_size: int = _DEFAULT_MAX_INSERT,
) -> int:
    """流式解析 SAM 行迭代器并按读段名即时聚合 flush，返回处理读段对/组数。"""
    cur_key: Optional[str] = None
    cur_r1: List[_SamHit] = []
    cur_r2: List[_SamHit] = []
    groups_processed = 0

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

        ops = _parse_cigar_ops(cigar)
        if not ops:
            continue
        try:
            pos0 = int(parts[3]) - 1
        except ValueError:
            continue
        ref_end = pos0 + _cigar_ref_span(ops)
        is_rev = bool(flag & 16)
        is_read2 = is_paired and bool(flag & 128)
        key = _normalize_qname(qname, is_paired)

        if cur_key is not None and key != cur_key:
            _flush_read_group(pileups, cur_r1, cur_r2, is_paired=is_paired, max_insert_size=max_insert_size)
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
            seq=seq,
            qual=qual,
        )
        if is_read2:
            cur_r2.append(hit)
        else:
            cur_r1.append(hit)

    if cur_key is not None and (cur_r1 or cur_r2):
        _flush_read_group(pileups, cur_r1, cur_r2, is_paired=is_paired, max_insert_size=max_insert_size)
        groups_processed += 1

    return groups_processed


def _apply_pileup_edits(
    pileup: _ScaffoldPileup,
    *,
    min_depth: int,
    min_alt_frac: float,
) -> Tuple[str, int, int]:
    """根据严格门槛筛选 SNP 与 1–15 bp 短 Indel，去重防重叠并一次性重建序列。"""
    ref_seq = pileup.ref_seq
    ref_len = pileup.length
    eff_depth = pileup.eff_depth

    # 候选元素: (start, end, alt_seq, kind, frac, weight)
    candidates: List[Tuple[int, int, str, str, float, float]] = []

    for pos, alt_map in pileup.snp_votes.items():
        if pos < 0 or pos >= ref_len:
            continue
        depth = float(eff_depth[pos])
        if depth < min_depth:
            continue
        best_base, best_w = max(alt_map.items(), key=lambda item: item[1])
        total_alt_w = sum(alt_map.values())
        ref_w = max(0.0, depth - total_alt_w)
        frac = best_w / depth
        if frac >= min_alt_frac and best_w > ref_w:
            candidates.append((pos, pos + 1, best_base, "snp", frac, best_w))

    for (start, end, alt_seq), indel_w in pileup.indel_votes.items():
        if start < 0 or end > ref_len or start > end:
            continue
        if start == end:
            # 插入点分母取左右相邻参考碱基的保守最小深度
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
            candidates.append((start, end, alt_seq, "indel", frac, indel_w))

    if not candidates:
        return ref_seq, 0, 0

    candidates.sort(key=lambda item: (-item[4], -item[5], 0 if item[3] == "indel" else 1, item[0]))

    sel_starts: List[int] = []
    sel_ends: List[int] = []
    sel_edits: List[Tuple[int, int, str, str]] = []

    for start, end, alt_seq, kind, _frac, _weight in candidates:
        idx = bisect.bisect_left(sel_starts, start)
        conflict = False
        for check_idx in (idx - 1, idx):
            if 0 <= check_idx < len(sel_starts):
                s2 = sel_starts[check_idx]
                e2 = sel_ends[check_idx]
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
        sel_starts.insert(idx, start)
        sel_ends.insert(idx, end)
        sel_edits.insert(idx, (start, end, alt_seq, kind))

    if not sel_edits:
        return ref_seq, 0, 0

    snps_fixed = 0
    indels_fixed = 0
    chunks: List[str] = []
    cursor = 0
    for start, end, alt_seq, kind in sel_edits:
        chunks.append(ref_seq[cursor:start])
        chunks.append(alt_seq)
        cursor = end
        if kind == "snp":
            snps_fixed += 1
        else:
            indels_fixed += 1
    chunks.append(ref_seq[cursor:])
    return "".join(chunks), snps_fixed, indels_fixed


def _write_fasta(scaffolds: List[Dict[str, Any]], target_path: str, *, use_wsl: bool) -> None:
    """将当前参考序列集合写入本地或 WSL 临时目录 FASTA。"""
    chunks: List[str] = []
    for idx, s in enumerate(scaffolds):
        name = str(s.get("name") or s.get("id") or f"scaffold_{idx + 1}")
        seq = str(s.get("sequence") or "").upper()
        chunks.append(f">{name}\n{seq}\n")
    content = "".join(chunks)
    if use_wsl:
        write_text_to_wsl(content, target_path)
    else:
        with open(target_path, "w", encoding="utf-8") as fh:
            fh.write(content)


def _prepare_fastq_exec_path(local_path: str, work_dir: str, tag: str, *, use_wsl: bool) -> str:
    """准备 FASTQ 执行路径；WSL 下仅对中小型文件拷入 /tmp 提速，避免超大文件撑爆临时分区。"""
    if not use_wsl:
        return to_exec_path(local_path, use_wsl=False)
    try:
        file_size = os.path.getsize(local_path)
    except OSError:
        file_size = _WSL_COPY_FASTQ_LIMIT_BYTES + 1
    if file_size <= _WSL_COPY_FASTQ_LIMIT_BYTES:
        ext = ".fastq.gz" if local_path.endswith(".gz") else ".fastq"
        wsl_dst = f"{work_dir}/{tag}{ext}"
        copy_to_wsl(local_path, wsl_dst)
        return wsl_dst
    return to_exec_path(local_path, use_wsl=True)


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


def polish_scaffolds_polypolish(
    scaffolds: List[Dict[str, Any]],
    sr_r1: str,
    sr_r2: Optional[str] = None,
    threads: int = 8,
    max_secondary: int = 50,
    min_depth: int = 5,
    min_alt_frac: float = 0.65,
    max_rounds: int = 2,
    logger_fn: Optional[Callable[[str], None]] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    使用 Polypolish 风格防嵌合短读多映射抛光算法迭代修订 scaffold 序列。

    参数:
        scaffolds: 每项含 "name" 与 "sequence" 的字典列表（输出同步更新 "length"）。
        sr_r1: 短读 R1 FASTQ（支持 .gz）。
        sr_r2: 可选短读 R2 FASTQ（支持 .gz），为空时按单端模式运行。
        threads: minimap2 线程数。
        max_secondary: minimap2 -N 次级比对上限。
        min_depth: 修订最小有效加权深度。
        min_alt_frac: 修订最小等位支持占比。
        max_rounds: 最大抛光轮次（某轮编辑数为 0 时提前收敛）。
        logger_fn: 可选日志回调。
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

    current_scaffolds: List[Dict[str, Any]] = []
    for idx, s in enumerate(scaffolds):
        item = dict(s)
        name = str(item.get("name") or item.get("id") or f"scaffold_{idx + 1}")
        seq = str(item.get("sequence") or "").upper()
        item["name"] = name
        item["sequence"] = seq
        item["length"] = len(seq)
        current_scaffolds.append(item)

    if not sr_r1 or not os.path.exists(sr_r1):
        return _run_bayesian_fallback(
            current_scaffolds,
            sr_r1,
            sr_r2,
            threads=threads,
            min_depth=min_depth,
            t0=t0,
            reason="sr_r1 不存在或为空",
            log=log,
        )

    mm2_cmd, use_wsl = resolve_tool_runner("minimap2")
    if not mm2_cmd:
        return _run_bayesian_fallback(
            current_scaffolds,
            sr_r1,
            sr_r2,
            threads=threads,
            min_depth=min_depth,
            t0=t0,
            reason="未检测到可用 minimap2",
            log=log,
        )

    is_paired = bool(sr_r2 and os.path.exists(sr_r2))
    if sr_r2 and not is_paired:
        log(f"[PolypolishLite] 未找到 sr_r2 ({sr_r2})，切换为单端模式")

    work_dir = ""
    rounds_run = 0
    total_snps = 0
    total_indels = 0
    effective_rounds = max(1, int(max_rounds))
    n_threads = max(1, int(threads))
    n_secondary = max(1, int(max_secondary))

    try:
        work_dir = make_task_temp_dir("ngcs_polypolish", use_wsl=use_wsl)
        fq1_exec = _prepare_fastq_exec_path(sr_r1, work_dir, "sr_r1", use_wsl=use_wsl)
        fq2_exec = (
            _prepare_fastq_exec_path(sr_r2, work_dir, "sr_r2", use_wsl=use_wsl)
            if (is_paired and sr_r2)
            else None
        )

        for round_idx in range(1, effective_rounds + 1):
            ref_path = f"{work_dir}/ref_r{round_idx}.fasta" if use_wsl else os.path.join(work_dir, f"ref_r{round_idx}.fasta")
            _write_fasta(current_scaffolds, ref_path, use_wsl=use_wsl)

            cmd = [
                *mm2_cmd,
                "-a",
                "-x",
                "sr",
                "--secondary=yes",
                "-N",
                str(n_secondary),
                "-t",
                str(n_threads),
                ref_path,
                fq1_exec,
            ]
            if fq2_exec:
                cmd.append(fq2_exec)

            pileups: Dict[str, _ScaffoldPileup] = {
                s["name"]: _ScaffoldPileup(s["sequence"])
                for s in current_scaffolds
                if s["length"] > 0
            }

            proc = popen_process(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1048576,
            )
            rc = -1
            try:
                stdout_stream = proc.stdout if proc.stdout is not None else ()
                _ingest_sam_stream(
                    stdout_stream,
                    pileups,
                    is_paired=is_paired,
                    max_insert_size=_DEFAULT_MAX_INSERT,
                )
            finally:
                if proc.stdout is not None:
                    proc.stdout.close()
                try:
                    rc = proc.wait(timeout=300)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    rc = proc.wait()

            if rc != 0:
                if round_idx == 1 and (total_snps + total_indels) == 0:
                    return _run_bayesian_fallback(
                        current_scaffolds,
                        sr_r1,
                        sr_r2,
                        threads=threads,
                        min_depth=min_depth,
                        t0=t0,
                        reason=f"minimap2 第 1 轮异常退出 (rc={rc})",
                        log=log,
                    )
                log(f"[PolypolishLite] minimap2 第 {round_idx} 轮异常退出 (rc={rc})，保留上一轮结果")
                break

            round_snps = 0
            round_indels = 0
            for s in current_scaffolds:
                pileup = pileups.get(s["name"])
                if pileup is None:
                    continue
                new_seq, n_snp, n_indel = _apply_pileup_edits(
                    pileup,
                    min_depth=min_depth,
                    min_alt_frac=min_alt_frac,
                )
                if n_snp or n_indel:
                    s["sequence"] = new_seq
                    s["length"] = len(new_seq)
                    round_snps += n_snp
                    round_indels += n_indel

            rounds_run = round_idx
            total_snps += round_snps
            total_indels += round_indels
            round_edits = round_snps + round_indels
            log(
                f"[PolypolishLite] 第 {round_idx}/{effective_rounds} 轮: "
                f"SNP={round_snps}, Indel={round_indels}, 合计={round_edits}"
            )
            if round_edits == 0:
                break
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        if rounds_run == 0:
            return _run_bayesian_fallback(
                current_scaffolds,
                sr_r1,
                sr_r2,
                threads=threads,
                min_depth=min_depth,
                t0=t0,
                reason=f"执行异常: {exc}",
                log=log,
            )
        log(f"[PolypolishLite] 第 {rounds_run + 1} 轮异常，保留已有结果: {exc}")
    finally:
        if work_dir:
            remove_task_temp_dir(work_dir, use_wsl=use_wsl)

    stats = {
        "engine": "polypolish_lite",
        "rounds_run": rounds_run,
        "snps_fixed": total_snps,
        "indels_fixed": total_indels,
        "total_edits": total_snps + total_indels,
        "fallback_used": False,
        "elapsed_s": round(time.time() - t0, 3),
    }
    return current_scaffolds, stats
