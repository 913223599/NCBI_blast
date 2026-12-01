# -*- coding: utf-8 -*-
"""
W4.1 噬菌体组装前置预处理模块

职责：
1. dehost_reads: 基于 minimap2 (WSL/本地) 或内置 canonical k-mer 过滤宿主污染读段，严格保持双端配对同步；
2. downsample_reads_if_needed: 估算测序深度并在超过目标深度 (默认 300x) 时执行流式确定性同步下采样；
3. run_phage_preprocess: 编排前置步骤并输出结构化预处理摘要。
"""
from __future__ import annotations

import gzip
import json
import logging
import os
from pathlib import Path
import random
import subprocess
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

from ...core.bio_runtime.wsl_paths import to_wsl_path
from ...core.resource_guard import get_safe_cpu_budget
from ..utils.contig_depth import _check_minimap2_available

logger = logging.getLogger("Assembly.PhagePreprocess")

_COMPLEMENT_TRANS = str.maketrans("ACGTNacgtn", "TGCANtgcan")


def _rev_comp(seq: str) -> str:
    return seq.translate(_COMPLEMENT_TRANS)[::-1]


def _canonical_kmer(kmer: str) -> str:
    rc = _rev_comp(kmer)
    return kmer if kmer <= rc else rc


def iter_fastq_records(path: Path) -> Iterator[Tuple[str, str, str, str]]:
    """逐条流式读取 FASTQ/FASTQ.GZ 四行记录，返回 (header, seq, plus, qual)。"""
    is_gz = path.name.lower().endswith(".gz")
    opener = gzip.open if is_gz else open
    with opener(path, "rt", encoding="utf-8", errors="replace") as fh:
        while True:
            h = fh.readline()
            if not h:
                break
            seq = fh.readline()
            plus = fh.readline()
            qual = fh.readline()
            if not qual:
                break
            yield h.rstrip("\r\n"), seq.rstrip("\r\n"), plus.rstrip("\r\n"), qual.rstrip("\r\n")


def _write_fastq_record(fh: Any, header: str, seq: str, plus: str, qual: str) -> None:
    fh.write(f"{header}\n{seq}\n{plus or '+'}\n{qual}\n")


def _open_fastq_writer(path: Path) -> Any:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.name.lower().endswith(".gz"):
        return gzip.open(path, "wt", encoding="utf-8")
    return open(path, "w", encoding="utf-8")


def _normalize_read_base_id(header_line: str) -> str:
    token = header_line.lstrip("@").split()[0]
    if token.endswith("/1") or token.endswith("/2"):
        return token[:-2]
    return token


def _iter_fasta_sequences(fasta_path: Path) -> Iterator[str]:
    cur_parts: List[str] = []
    with open(fasta_path, "r", encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            s = line.strip()
            if not s:
                continue
            if s.startswith(">"):
                if cur_parts:
                    yield "".join(cur_parts).upper()
                    cur_parts = []
            else:
                cur_parts.append(s)
        if cur_parts:
            yield "".join(cur_parts).upper()


def _build_host_kmer_set(host_fasta: Path, kmer_size: int = 21, max_kmers: int = 8_000_000) -> Set[str]:
    """为宿主参考构建 canonical k-mer 集合，大基因组自动抽样防内存溢出。"""
    seqs = list(_iter_fasta_sequences(host_fasta))
    total_bp = sum(len(s) for s in seqs)
    stride = 1 if total_bp <= max_kmers else max(2, total_bp // max_kmers)
    kmers: Set[str] = set()
    for seq in seqs:
        limit = len(seq) - kmer_size + 1
        for i in range(0, max(0, limit), stride):
            kmer = seq[i : i + kmer_size]
            if "N" in kmer:
                continue
            kmers.add(_canonical_kmer(kmer))
            if len(kmers) >= max_kmers:
                return kmers
    return kmers


def _is_host_by_kmer(seq: str, host_kmers: Set[str], kmer_size: int, threshold: float) -> bool:
    if not host_kmers or len(seq) < kmer_size:
        return False
    upper_seq = seq.upper()
    total_windows = len(upper_seq) - kmer_size + 1
    step = 1 if total_windows <= 200 else max(1, total_windows // 200)
    sampled = 0
    hits = 0
    for i in range(0, total_windows, step):
        sub = upper_seq[i : i + kmer_size]
        if "N" in sub:
            continue
        sampled += 1
        if _canonical_kmer(sub) in host_kmers:
            hits += 1
    if sampled == 0:
        return False
    return (hits / sampled) >= threshold


def _find_host_read_ids_minimap2(
    host_fasta: Path,
    read_files: List[Path],
    preset: str,
    threads: int,
    min_host_cov: float,
) -> Optional[Set[str]]:
    if os.name == "nt":
        cmd = [
            "wsl",
            "minimap2",
            "-x",
            preset,
            "-t",
            str(threads),
            "--secondary=no",
            to_wsl_path(str(host_fasta)),
            *[to_wsl_path(str(p)) for p in read_files],
        ]
    else:
        cmd = [
            "minimap2",
            "-x",
            preset,
            "-t",
            str(threads),
            "--secondary=no",
            str(host_fasta),
            *[str(p) for p in read_files],
        ]

    host_ids: Set[str] = set()
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="ignore",
    )
    assert proc.stdout is not None
    for line in proc.stdout:
        parts = line.split("\t")
        if len(parts) < 11:
            continue
        try:
            qlen = max(1, int(parts[1]))
            qstart = int(parts[2])
            qend = int(parts[3])
        except ValueError:
            continue
        if (qend - qstart) / qlen >= min_host_cov:
            host_ids.add(_normalize_read_base_id(parts[0]))
    ret = proc.wait()
    if ret != 0:
        return None
    return host_ids


def _filter_paired_fastq_by_ids(
    r1: Path,
    r2: Path,
    out_r1: Path,
    out_r2: Path,
    host_ids: Optional[Set[str]],
    host_kmers: Optional[Set[str]],
    kmer_size: int,
    kmer_threshold: float,
) -> Tuple[int, int, int]:
    total = 0
    removed = 0
    retained = 0
    with _open_fastq_writer(out_r1) as w1, _open_fastq_writer(out_r2) as w2:
        for rec1, rec2 in zip(iter_fastq_records(r1), iter_fastq_records(r2)):
            total += 1
            if host_ids is not None:
                is_host = (
                    _normalize_read_base_id(rec1[0]) in host_ids
                    or _normalize_read_base_id(rec2[0]) in host_ids
                )
            else:
                assert host_kmers is not None
                is_host = _is_host_by_kmer(rec1[1], host_kmers, kmer_size, kmer_threshold) or _is_host_by_kmer(
                    rec2[1], host_kmers, kmer_size, kmer_threshold
                )
            if is_host:
                removed += 1
            else:
                retained += 1
                _write_fastq_record(w1, *rec1)
                _write_fastq_record(w2, *rec2)
    return total, removed, retained


def _filter_single_fastq_by_ids(
    src: Path,
    dst: Path,
    host_ids: Optional[Set[str]],
    host_kmers: Optional[Set[str]],
    kmer_size: int,
    kmer_threshold: float,
) -> Tuple[int, int, int]:
    total = 0
    removed = 0
    retained = 0
    with _open_fastq_writer(dst) as wf:
        for rec in iter_fastq_records(src):
            total += 1
            if host_ids is not None:
                is_host = _normalize_read_base_id(rec[0]) in host_ids
            else:
                assert host_kmers is not None
                is_host = _is_host_by_kmer(rec[1], host_kmers, kmer_size, kmer_threshold)
            if is_host:
                removed += 1
            else:
                retained += 1
                _write_fastq_record(wf, *rec)
    return total, removed, retained


def dehost_reads(
    r1: Path,
    r2: Optional[Path],
    long_reads: Optional[Path],
    host_fasta: Path,
    out_dir: Path,
    *,
    threads: int = 0,
    kmer_size: int = 21,
    host_kmer_threshold: float = 0.35,
    min_host_cov: float = 0.5,
    prefer_minimap2: bool = True,
) -> Dict[str, Any]:
    """过滤比对至宿主参考基因组的污染读段（PE 保持严格成对过滤）。"""
    if not host_fasta.is_file() or host_fasta.stat().st_size == 0:
        raise FileNotFoundError(f"宿主参考基因组 FASTA 不存在或为空: {host_fasta}")

    out_dir.mkdir(parents=True, exist_ok=True)
    safe_threads = get_safe_cpu_budget(requested=threads, reserve_cores=2)
    use_mm2 = bool(prefer_minimap2 and _check_minimap2_available())

    host_ids_sr: Optional[Set[str]] = None
    host_ids_lr: Optional[Set[str]] = None
    host_kmers: Optional[Set[str]] = None
    method = "kmer_builtin"

    if use_mm2:
        sr_inputs = [p for p in (r1, r2) if p is not None and p.is_file()]
        if sr_inputs:
            host_ids_sr = _find_host_read_ids_minimap2(host_fasta, sr_inputs, "sr", safe_threads, min_host_cov)
        if long_reads is not None and long_reads.is_file():
            host_ids_lr = _find_host_read_ids_minimap2(
                host_fasta, [long_reads], "map-ont", safe_threads, min_host_cov
            )
        if (sr_inputs and host_ids_sr is not None) or (long_reads and host_ids_lr is not None):
            method = "minimap2"
        else:
            use_mm2 = False

    if not use_mm2:
        host_kmers = _build_host_kmer_set(host_fasta, kmer_size=kmer_size)

    total_reads = 0
    removed_reads = 0
    retained_reads = 0
    out_r1 = str(r1)
    out_r2: Optional[str] = str(r2) if r2 else None
    out_lr: Optional[str] = str(long_reads) if long_reads else None

    if r1.is_file() and r2 is not None and r2.is_file():
        dst_r1 = out_dir / f"dehosted_{r1.name}"
        dst_r2 = out_dir / f"dehosted_{r2.name}"
        t, rem, ret = _filter_paired_fastq_by_ids(
            r1, r2, dst_r1, dst_r2, host_ids_sr, host_kmers, kmer_size, host_kmer_threshold
        )
        total_reads += t
        removed_reads += rem
        retained_reads += ret
        out_r1, out_r2 = str(dst_r1), str(dst_r2)
    elif r1.is_file():
        dst_r1 = out_dir / f"dehosted_{r1.name}"
        t, rem, ret = _filter_single_fastq_by_ids(
            r1, dst_r1, host_ids_sr, host_kmers, kmer_size, host_kmer_threshold
        )
        total_reads += t
        removed_reads += rem
        retained_reads += ret
        out_r1 = str(dst_r1)

    if long_reads is not None and long_reads.is_file():
        dst_lr = out_dir / f"dehosted_{long_reads.name}"
        t, rem, ret = _filter_single_fastq_by_ids(
            long_reads, dst_lr, host_ids_lr, host_kmers, kmer_size, host_kmer_threshold
        )
        total_reads += t
        removed_reads += rem
        retained_reads += ret
        out_lr = str(dst_lr)

    host_ratio = round((removed_reads / max(1, total_reads)) * 100.0, 2)
    return {
        "enabled": True,
        "method": method,
        "host_fasta": str(host_fasta),
        "r1": out_r1,
        "r2": out_r2,
        "long_reads": out_lr,
        "input_reads": total_reads,
        "host_removed_reads": removed_reads,
        "retained_reads": retained_reads,
        "host_ratio_pct": host_ratio,
    }


def _count_fastq_bases(files: SequenceLike[Path]) -> Tuple[int, int]:
    reads = 0
    bases = 0
    for fpath in files:
        if not fpath.is_file():
            continue
        is_first = fpath == files[0]
        for rec in iter_fastq_records(fpath):
            if is_first:
                reads += 1
            bases += len(rec[1])
    return reads, bases


SequenceLike = List[Path]


def downsample_reads_if_needed(
    r1: Path,
    r2: Optional[Path],
    long_reads: Optional[Path],
    out_dir: Path,
    *,
    target_depth: float = 300.0,
    estimated_genome_bp: int = 50_000,
    seed: int = 42,
) -> Dict[str, Any]:
    """当测序估算深度高于 target_depth (默认 300x) 时执行流式确定性同步下采样。"""
    safe_target = max(10.0, float(target_depth))
    safe_genome_bp = max(1000, int(estimated_genome_bp)) if estimated_genome_bp != 50 else 50

    sr_files = [p for p in (r1, r2) if p is not None and p.is_file()]
    in_reads, in_bases = _count_fastq_bases(sr_files)
    lr_reads, lr_bases = _count_fastq_bases([long_reads]) if long_reads and long_reads.is_file() else (0, 0)

    total_bases = in_bases + lr_bases
    total_reads = in_reads + lr_reads
    est_depth_before = round(total_bases / max(1, safe_genome_bp), 2)

    if est_depth_before <= safe_target or total_reads == 0:
        return {
            "enabled": True,
            "triggered": False,
            "target_depth": safe_target,
            "estimated_genome_bp": safe_genome_bp,
            "estimated_depth_before": est_depth_before,
            "estimated_depth_after": est_depth_before,
            "keep_ratio": 1.0,
            "input_reads": total_reads,
            "output_reads": total_reads,
            "r1": str(r1),
            "r2": str(r2) if r2 else None,
            "long_reads": str(long_reads) if long_reads else None,
        }

    out_dir.mkdir(parents=True, exist_ok=True)
    keep_ratio = min(1.0, safe_target / max(1e-6, est_depth_before))
    rng = random.Random(seed)

    out_reads = 0
    out_bases = 0
    out_r1 = str(r1)
    out_r2: Optional[str] = str(r2) if r2 else None
    out_lr: Optional[str] = str(long_reads) if long_reads else None

    if r1.is_file() and r2 is not None and r2.is_file():
        dst_r1 = out_dir / f"ds_{r1.name}"
        dst_r2 = out_dir / f"ds_{r2.name}"
        with _open_fastq_writer(dst_r1) as w1, _open_fastq_writer(dst_r2) as w2:
            for rec1, rec2 in zip(iter_fastq_records(r1), iter_fastq_records(r2)):
                if rng.random() <= keep_ratio:
                    _write_fastq_record(w1, *rec1)
                    _write_fastq_record(w2, *rec2)
                    out_reads += 1
                    out_bases += len(rec1[1]) + len(rec2[1])
        out_r1, out_r2 = str(dst_r1), str(dst_r2)
    elif r1.is_file():
        dst_r1 = out_dir / f"ds_{r1.name}"
        with _open_fastq_writer(dst_r1) as w1:
            for rec1 in iter_fastq_records(r1):
                if rng.random() <= keep_ratio:
                    _write_fastq_record(w1, *rec1)
                    out_reads += 1
                    out_bases += len(rec1[1])
        out_r1 = str(dst_r1)

    if long_reads is not None and long_reads.is_file():
        dst_lr = out_dir / f"ds_{long_reads.name}"
        with _open_fastq_writer(dst_lr) as wlr:
            for rec in iter_fastq_records(long_reads):
                if rng.random() <= keep_ratio:
                    _write_fastq_record(wlr, *rec)
                    out_reads += 1
                    out_bases += len(rec[1])
        out_lr = str(dst_lr)

    est_depth_after = round(out_bases / max(1, safe_genome_bp), 2)
    return {
        "enabled": True,
        "triggered": True,
        "target_depth": safe_target,
        "estimated_genome_bp": safe_genome_bp,
        "estimated_depth_before": est_depth_before,
        "estimated_depth_after": est_depth_after,
        "keep_ratio": round(keep_ratio, 4),
        "input_reads": total_reads,
        "output_reads": out_reads,
        "r1": out_r1,
        "r2": out_r2,
        "long_reads": out_lr,
    }


def run_phage_preprocess(
    r1: Path,
    r2: Optional[Path],
    long_reads: Optional[Path],
    work_dir: Path,
    *,
    enable_host_filter: bool = False,
    host_fasta: Optional[Path] = None,
    enable_depth_downsample: bool = False,
    target_depth: float = 300.0,
    estimated_genome_bp: int = 50_000,
    threads: int = 0,
    prefer_minimap2: bool = True,
) -> Dict[str, Any]:
    """执行 W4.1 噬菌体组装前置处理（去宿主 + 超高深度下采样）并返回最新读段路径与报告。"""
    work_dir.mkdir(parents=True, exist_ok=True)
    cur_r1: Path = r1
    cur_r2: Optional[Path] = r2
    cur_lr: Optional[Path] = long_reads

    host_report: Dict[str, Any] = {"enabled": False}
    downsample_report: Dict[str, Any] = {"enabled": False, "triggered": False}

    if enable_host_filter and host_fasta is not None and host_fasta.is_file():
        host_report = dehost_reads(
            cur_r1,
            cur_r2,
            cur_lr,
            host_fasta,
            work_dir / "dehost",
            threads=threads,
            prefer_minimap2=prefer_minimap2,
        )
        cur_r1 = Path(host_report["r1"])
        cur_r2 = Path(host_report["r2"]) if host_report.get("r2") else None
        cur_lr = Path(host_report["long_reads"]) if host_report.get("long_reads") else None
    elif enable_host_filter:
        host_report = {"enabled": False, "skipped_reason": "未提供有效宿主参考 FASTA"}

    if enable_depth_downsample:
        downsample_report = downsample_reads_if_needed(
            cur_r1,
            cur_r2,
            cur_lr,
            work_dir / "downsample",
            target_depth=target_depth,
            estimated_genome_bp=estimated_genome_bp,
        )
        cur_r1 = Path(downsample_report["r1"])
        cur_r2 = Path(downsample_report["r2"]) if downsample_report.get("r2") else None
        cur_lr = Path(downsample_report["long_reads"]) if downsample_report.get("long_reads") else None

    report = {
        "host_filter": host_report,
        "downsample": downsample_report,
        "active_r1": str(cur_r1),
        "active_r2": str(cur_r2) if cur_r2 else None,
        "active_long_reads": str(cur_lr) if cur_lr else None,
    }
    report_path = work_dir.parent / "phage_preprocess_report.json"
    tmp_path = report_path.with_name(f"{report_path.name}.tmp.{os.getpid()}")
    tmp_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_path, report_path)
    return report
