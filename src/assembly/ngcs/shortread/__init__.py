# -*- coding: utf-8 -*-
"""NGCS 短读长辅助组件包（并行上下文、Polypolish 抛光与向后兼容委托入口）。"""

from __future__ import annotations

import os
from typing import List, Optional

from src.assembly.ngcs.shortread.parallel_engine import (
    ParallelReaperContext,
    get_default_threads,
    reverse_complement,
)
from src.assembly.ngcs.shortread.polisher import BayesianConsensusPolisher

__all__ = [
    "BayesianConsensusPolisher",
    "ParallelReaperContext",
    "assemble_paired_end",
    "get_default_threads",
    "reverse_complement",
]


def assemble_paired_end(
    fq1_path: str,
    fq2_path: Optional[str] = None,
    output_fasta: Optional[str] = None,
    output_contigs_fasta: Optional[str] = None,
    max_reads: Optional[int] = 5000000,
    threads: Optional[int] = None,
    mode: str = "isolate",
    k_schedule: Optional[List[int]] = None,
    min_cov_schedule: Optional[List[int]] = None,
    min_contig_len: Optional[int] = None,
    min_pe_support: Optional[int] = None,
    gap_close_max_reads: Optional[int] = None,
    polish_max_reads: Optional[int] = None,
    extend_max_reads: Optional[int] = None,
) -> dict:
    """向后兼容入口：统一委托至主短读长管线 pipeline_sr.assemble_short_reads。"""
    del min_cov_schedule, min_pe_support, gap_close_max_reads, polish_max_reads, extend_max_reads
    from src.assembly.ngcs.pipeline_sr import DEFAULT_K_TIERS, assemble_short_reads

    out_dir = (
        os.path.dirname(os.path.abspath(output_fasta))
        if output_fasta
        else (os.path.dirname(os.path.abspath(output_contigs_fasta)) if output_contigs_fasta else os.getcwd())
    )
    k_tiers = ",".join(str(k) for k in k_schedule) if k_schedule else DEFAULT_K_TIERS
    res = assemble_short_reads(
        fq1=fq1_path,
        fq2=fq2_path or "",
        output_dir=out_dir,
        threads=threads if threads is not None else 0,
        mode=mode,
        k_tiers=k_tiers,
        max_reads=max_reads,
        min_contig_len=min_contig_len,
        engine="native",
    )
    return {
        "scaffolds": res.get("contigs", []),
        "unitigs": [],
        "total_scaffolds": res.get("total_contigs", 0),
        "total_unitigs": 0,
        "total_length": res.get("total_length_bp", 0),
        "top_length": res.get("max_contig_length", 0),
        "threads_used": threads if threads is not None else get_default_threads(),
        "output_fasta": res.get("output_fasta", ""),
    }
