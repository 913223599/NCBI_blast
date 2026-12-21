# -*- coding: utf-8 -*-
"""
Contig 真实测序深度估算与汇总指标计算模块（接入 runtime.py 统一跨平台调度）。
"""
from __future__ import annotations

import gzip
import logging
import os
from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple

from src.assembly.ngcs.runtime import popen_process, resolve_tool_runner, to_exec_path
from src.core.resource_guard import get_safe_cpu_budget

logger = logging.getLogger("Assembly.NGCS.DepthEstimator")

_COMPLEMENT_TRANS = str.maketrans("ACGT", "TGCA")


def to_wsl_path(path_str: str) -> str:
    """兼容导出：将 Windows 路径转换为 WSL /mnt/<drive>/... 路径。"""
    return to_exec_path(path_str, use_wsl=True)


def _read_fasta_records(fasta_path: str) -> List[Tuple[str, str]]:
    records: List[Tuple[str, str]] = []
    if not fasta_path or not os.path.exists(fasta_path):
        return records
    cur_name = ""
    cur_parts: List[str] = []
    with open(fasta_path, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            line_str = line.strip()
            if not line_str:
                continue
            if line_str.startswith(">"):
                if cur_name and cur_parts:
                    records.append((cur_name, "".join(cur_parts).upper()))
                cur_name = line_str[1:].split()[0]
                cur_parts = []
            else:
                cur_parts.append(line_str)
        if cur_name and cur_parts:
            records.append((cur_name, "".join(cur_parts).upper()))
    return records


def _select_depth_read_inputs(
    r1_path: Optional[str],
    r2_path: Optional[str],
    long_reads_path: Optional[str],
) -> Tuple[List[str], str, str]:
    read_files: List[str] = []
    if r1_path and os.path.exists(r1_path):
        read_files.append(r1_path)
        if r2_path and os.path.exists(r2_path) and os.path.abspath(r2_path) != os.path.abspath(r1_path):
            read_files.append(r2_path)
        return read_files, "sr", "minimap2_sr"
    if long_reads_path and os.path.exists(long_reads_path):
        return [long_reads_path], "map-ont", "minimap2_lr"
    return [], "", "none"


def _estimate_depths_minimap2(
    fasta_path: str,
    contig_lens: Dict[str, int],
    r1_path: Optional[str],
    r2_path: Optional[str],
    long_reads_path: Optional[str],
    threads: int,
) -> Tuple[Dict[str, float], str]:
    read_files, preset, source = _select_depth_read_inputs(r1_path, r2_path, long_reads_path)
    if not read_files:
        return {}, "none"

    runner, use_wsl = resolve_tool_runner("minimap2")
    if not runner:
        return {}, "unavailable"

    cmd = [
        *runner,
        "-x",
        preset,
        "-t",
        str(threads),
        "--secondary=no",
        to_exec_path(fasta_path, use_wsl=use_wsl),
        *[to_exec_path(p, use_wsl=use_wsl) for p in read_files],
    ]

    covered_bases: Dict[str, int] = defaultdict(int)
    proc = popen_process(cmd, text=True)
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            parts = line.split("\t")
            if len(parts) < 11:
                continue
            tname = parts[5]
            if tname not in contig_lens:
                continue
            try:
                t_start = int(parts[7])
                t_end = int(parts[8])
            except ValueError:
                continue
            if t_end > t_start:
                covered_bases[tname] += t_end - t_start
        ret = proc.wait()
    finally:
        if proc.stdout is not None:
            proc.stdout.close()

    if ret != 0:
        return {}, "failed"

    depths = {
        name: round(covered_bases.get(name, 0) / max(1, length), 1)
        for name, length in contig_lens.items()
    }
    return depths, source


def _canonical_kmer(kmer: str) -> str:
    rc = kmer.translate(_COMPLEMENT_TRANS)[::-1]
    return kmer if kmer <= rc else rc


def _build_target_kmer_index(records: List[Tuple[str, str]], k: int) -> Tuple[Dict[str, List[str]], Dict[str, int]]:
    contig_kmers: Dict[str, List[str]] = {}
    target_kmers: Dict[str, int] = {}
    for name, seq in records:
        seq_len = len(seq)
        if seq_len < k:
            contig_kmers[name] = []
            continue
        stride = 1 if seq_len < 5000 else (5 if seq_len < 100000 else 11)
        km_list: List[str] = []
        for pos in range(0, seq_len - k + 1, stride):
            km = seq[pos : pos + k]
            if "N" not in km:
                ckm = _canonical_kmer(km)
                km_list.append(ckm)
                target_kmers[ckm] = 0
        contig_kmers[name] = km_list
    return contig_kmers, target_kmers


def _scan_fastq_kmer_hits(
    fpath: str,
    target_kmers: Dict[str, int],
    k: int,
    read_cap: int,
    base_cap: int,
) -> Tuple[int, float, bool]:
    is_gz = fpath.lower().endswith(".gz")
    opener = gzip.open if is_gz else open
    file_reads = 0
    file_bases = 0
    file_bytes_read = 0
    file_size = os.path.getsize(fpath)
    hit_cap = False

    with opener(fpath, "rt", encoding="utf-8", errors="ignore") as fh:
        for idx, line in enumerate(fh):
            if not is_gz:
                file_bytes_read += len(line.encode("utf-8", errors="ignore"))
            if idx % 4 != 1:
                continue
            seq_up = line.strip().upper()
            rlen = len(seq_up)
            if rlen < k:
                continue
            file_reads += 1
            file_bases += rlen
            r_stride = 7 if rlen > 500 else 1
            for pos in range(0, rlen - k + 1, r_stride):
                km = seq_up[pos : pos + k]
                if "N" in km:
                    continue
                ckm = _canonical_kmer(km)
                if ckm in target_kmers:
                    target_kmers[ckm] += r_stride
            if file_reads >= read_cap or file_bases >= base_cap:
                hit_cap = True
                break

    if hit_cap and not is_gz and file_bytes_read > 0 and file_size > file_bytes_read:
        est_total = file_bases * (file_size / float(file_bytes_read))
    else:
        est_total = float(file_bases)
    return file_bases, est_total, hit_cap


def _estimate_depths_kmer(
    records: List[Tuple[str, str]],
    r1_path: Optional[str],
    r2_path: Optional[str],
    long_reads_path: Optional[str],
    fastp_total_bases: int = 0,
) -> Tuple[Dict[str, float], str]:
    candidate_files: List[str] = []
    seen_abs: set[str] = set()
    for p in (r1_path, r2_path, long_reads_path):
        if p and os.path.exists(p):
            ap = os.path.abspath(p)
            if ap not in seen_abs:
                seen_abs.add(ap)
                candidate_files.append(p)
    if not candidate_files or not records:
        return {}, "none"

    k = 21
    contig_kmers, target_kmers = _build_target_kmer_index(records, k)
    if not target_kmers:
        return {}, "none"

    per_file_read_cap = max(1, 200000 // len(candidate_files))
    per_file_base_cap = max(1, 30000000 // len(candidate_files))

    total_sampled_bases = 0
    estimated_total_bases = 0.0
    for fpath in candidate_files:
        try:
            sampled, est_tot, _ = _scan_fastq_kmer_hits(
                fpath, target_kmers, k, per_file_read_cap, per_file_base_cap
            )
            total_sampled_bases += sampled
            estimated_total_bases += est_tot
        except OSError as exc:
            logger.debug("k-mer 深度采样读取文件失败 (%s): %s", fpath, exc)

    if total_sampled_bases <= 0:
        return {}, "none"

    effective_total_bases = float(fastp_total_bases) if fastp_total_bases > 0 else estimated_total_bases
    raw_hits: Dict[str, float] = {}
    weighted_hit_sum = 0.0
    for name, seq in records:
        kms = contig_kmers.get(name, [])
        if not kms:
            raw_hits[name] = 0.0
            continue
        avg_hit = sum(target_kmers[km] for km in kms) / float(len(kms))
        raw_hits[name] = avg_hit
        weighted_hit_sum += avg_hit * len(seq)

    if weighted_hit_sum <= 0.0:
        return {}, "none"

    scale_factor = effective_total_bases / weighted_hit_sum
    depths = {name: round(raw_hits[name] * scale_factor, 1) for name, _ in records}
    return depths, "kmer_estimated"


def compute_contig_depths_from_reads(
    fasta_path: str,
    r1_path: Optional[str] = None,
    r2_path: Optional[str] = None,
    long_reads_path: Optional[str] = None,
    threads: Optional[int] = None,
    fastp_total_bases: int = 0,
) -> Tuple[Dict[str, float], str]:
    """计算每条 Contig/Scaffold 的真实测序覆盖深度（minimap2 优先，自动降级 k-mer 估算）。"""
    records = _read_fasta_records(fasta_path)
    if not records:
        return {}, "none"

    contig_lens = {name: len(seq) for name, seq in records}
    safe_threads = get_safe_cpu_budget(requested=int(threads or 0), reserve_cores=2)
    depths, source = _estimate_depths_minimap2(
        fasta_path=fasta_path,
        contig_lens=contig_lens,
        r1_path=r1_path,
        r2_path=r2_path,
        long_reads_path=long_reads_path,
        threads=safe_threads,
    )
    if depths and any(v > 0.0 for v in depths.values()):
        return depths, source

    return _estimate_depths_kmer(
        records=records,
        r1_path=r1_path,
        r2_path=r2_path,
        long_reads_path=long_reads_path,
        fastp_total_bases=fastp_total_bases,
    )


def compute_assembly_summary(contigs_meta: List[Dict[str, Any]]) -> Dict[str, Any]:
    """基于各 Contig 元数据计算全基因组汇总指标（N50、最长片段、加权 GC% 与加权平均深度）。"""
    if not contigs_meta:
        return {
            "total_contigs": 0,
            "total_length_bp": 0,
            "n50": 0,
            "max_contig_length": 0,
            "gc_percent": 0.0,
            "avg_depth": 0.0,
            "is_circular": False,
        }

    lengths = sorted((int(c.get("length", 0)) for c in contigs_meta), reverse=True)
    total_len = sum(lengths)
    safe_total = max(1, total_len)

    half_len = total_len / 2.0
    cum_len = 0
    n50_val = 0
    for length in lengths:
        cum_len += length
        if cum_len >= half_len:
            n50_val = length
            break

    gc_weighted_sum = 0.0
    depth_weighted_sum = 0.0
    any_circular = False
    for c in contigs_meta:
        c_len = int(c.get("length", 0))
        gc_raw = c.get("gc") if c.get("gc") is not None else c.get("gc_percent")
        gc_val = float(gc_raw) if gc_raw is not None else 0.0
        d_raw = c.get("depth") if c.get("depth") is not None else c.get("mean_depth")
        d_val = float(d_raw) if d_raw is not None else 0.0
        gc_weighted_sum += gc_val * c_len
        depth_weighted_sum += d_val * c_len
        if c.get("circular") or c.get("is_circular"):
            any_circular = True

    return {
        "total_contigs": len(contigs_meta),
        "total_length_bp": total_len,
        "n50": n50_val,
        "max_contig_length": lengths[0] if lengths else 0,
        "gc_percent": round(gc_weighted_sum / safe_total, 2) if total_len > 0 else 0.0,
        "avg_depth": round(depth_weighted_sum / safe_total, 1) if total_len > 0 else 0.0,
        "is_circular": any_circular,
    }
