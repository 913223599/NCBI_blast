# -*- coding: utf-8 -*-
# NGCS Short-Read De Novo Assembly Package (Zero-Gap Q50+ Parity Engine with Clean Parallel Context)

import os
from typing import Any, Dict, List, Optional, Tuple

from src.assembly.ngcs.shortread.audit import audit_shortread_assembly
from src.assembly.ngcs.shortread.extender import OverhangMicroExtender
from src.assembly.ngcs.shortread.gap_closer import LocalMicroGapCloser
from src.assembly.ngcs.shortread.manifold_dbg import ManifoldDeBruijnGraph, MultiKManifoldEscalator
from src.assembly.ngcs.shortread.paired_gauge import PairedEndGaussianGauge
from src.assembly.ngcs.shortread.parallel_engine import (
    ParallelReaperContext,
    get_default_threads,
    reverse_complement,
)
from src.assembly.ngcs.shortread.polisher import BayesianConsensusPolisher
from src.assembly.ngcs.shortread.spectral_assembler import ShortReadManifoldAssembler

__all__ = [
    "BayesianConsensusPolisher",
    "LocalMicroGapCloser",
    "ManifoldDeBruijnGraph",
    "MultiKManifoldEscalator",
    "OverhangMicroExtender",
    "PairedEndGaussianGauge",
    "ParallelReaperContext",
    "ShortReadManifoldAssembler",
    "assemble_paired_end",
    "audit_shortread_assembly",
]


def _resolve_schedules(
    mode: str,
    k_schedule: Optional[List[int]],
    min_cov_schedule: Optional[List[int]],
    min_contig_len: Optional[int],
    min_pe_support: Optional[int],
) -> Tuple[List[int], List[int], int, int, bool, bool]:
    is_meta = mode.startswith("metagenome")
    is_deep = mode in ("metagenome_deep", "unconstrained")

    if k_schedule is not None:
        k_sched = k_schedule
    elif is_deep:
        k_sched = [21, 31, 55, 77, 99, 127]
    else:
        k_sched = [21, 33, 55, 77]

    if min_cov_schedule is not None:
        min_cov = min_cov_schedule
    elif is_deep:
        min_cov = [1] * len(k_sched)
    elif is_meta:
        min_cov = [1, 1, 2, 2]
    else:
        min_cov = [2, 2, 3, 3]

    if min_contig_len is not None:
        unitig_len_limit = min_contig_len
    elif is_deep:
        unitig_len_limit = 100
    else:
        unitig_len_limit = 200

    default_pe = 1 if is_deep else (2 if is_meta else 3)
    pe_min_sup = min_pe_support if min_pe_support is not None else default_pe
    return k_sched, min_cov, unitig_len_limit, pe_min_sup, is_meta, is_deep


def _write_wrapped_fasta(path: str, records: List[Dict], header_fn) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(header_fn(rec) + "\n")
            seq = rec["sequence"]
            for i in range(0, len(seq), 80):
                fh.write(seq[i : i + 80] + "\n")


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
    """
    Unified end-to-end entry point for PE150 short-read manifold assembly with Multi-Core Parallel Support:
    1. Multi-k Escalation & Tip/Bulge Simplification (Parallel chunk ingestion)
    2. Gaussian PE Metric Tensor & Transitive Scaffolding
    3. Spectral Manifold Backbone & Circular Closure
    4. Zero-N Local Micro-Gap Closer (Parallel across scaffolds)
    5. Overhang Micro-Extender for Complete Chromosome Termini
    6. Bayesian Multi-Read MAP Consensus Polisher (Q50+, Parallel across scaffolds)
    All parameters and thresholds are fully tunable from caller.
    """
    n_threads = threads if threads is not None else get_default_threads()
    k_sched, min_cov, unitig_len_limit, pe_min_sup, is_meta, is_deep = _resolve_schedules(
        mode, k_schedule, min_cov_schedule, min_contig_len, min_pe_support
    )

    with ParallelReaperContext(n_workers=n_threads) as reaper_ctx:
        escalator = MultiKManifoldEscalator(
            k_schedule=k_sched,
            min_cov_schedule=min_cov,
            threads=n_threads,
            pool=reaper_ctx,
        )
        unitigs = escalator.build_hierarchical_unitigs(
            fq1_path,
            fq2_path,
            max_reads=max_reads,
            preserve_low_abundance=is_meta or is_deep,
        )

        pe_links: Dict[Any, Any] = {}
        if fq2_path and os.path.exists(fq2_path):
            gauge = PairedEndGaussianGauge(unitigs, threads=n_threads, pool=reaper_ctx)
            pe_links = gauge.extract_paired_bridges(fq1_path, fq2_path, max_pairs=max_reads)

        assembler = ShortReadManifoldAssembler(
            min_pe_support=pe_min_sup, min_scaffold_len=unitig_len_limit
        )
        raw_scaffolds = assembler.solve_scaffolds(unitigs, pe_links)

        if is_meta and unitigs:
            scaffold_seqs = {
                min(s["sequence"], reverse_complement(s["sequence"])) for s in raw_scaffolds
            }
            for u in unitigs:
                unitig_orbit = min(u["sequence"], reverse_complement(u["sequence"]))
                if len(u["sequence"]) >= unitig_len_limit and unitig_orbit not in scaffold_seqs:
                    raw_scaffolds.append(
                        {
                            "id": f"scaffold_meta_{len(raw_scaffolds) + 1}",
                            "sequence": u["sequence"],
                            "length": len(u["sequence"]),
                            "circular": False,
                        }
                    )
                    scaffold_seqs.add(unitig_orbit)
            raw_scaffolds.sort(key=lambda x: x["length"], reverse=True)

        gc_limit = (
            gap_close_max_reads
            if gap_close_max_reads is not None
            else (max_reads if max_reads is None else min(500000, max_reads // 2))
        )
        gap_closer = LocalMicroGapCloser(threads=n_threads)
        closed_scaffolds = gap_closer.close_gaps(raw_scaffolds, fq1_path, fq2_path, max_reads=gc_limit)

        ext_limit = (
            extend_max_reads
            if extend_max_reads is not None
            else (max_reads if max_reads is None else max_reads // 2)
        )
        extender = OverhangMicroExtender(threads=n_threads)
        extended_scaffolds = extender.extend_scaffolds(
            closed_scaffolds, fq1_path, fq2_path, max_reads=ext_limit
        )

        pol_limit = (
            polish_max_reads
            if polish_max_reads is not None
            else (max_reads if max_reads is None else max_reads // 2)
        )
        polisher = BayesianConsensusPolisher(threads=n_threads, pool=reaper_ctx)
        final_scaffolds = polisher.polish_scaffolds(
            extended_scaffolds, fq1_path, fq2_path, max_reads=pol_limit
        )

        if output_fasta and final_scaffolds:
            _write_wrapped_fasta(
                output_fasta,
                final_scaffolds,
                lambda s: f">{s['id']} length={s['length']} circular={s.get('circular', False)}",
            )

        if output_contigs_fasta and unitigs:
            _write_wrapped_fasta(
                output_contigs_fasta,
                unitigs,
                lambda u: f">{u['id']} length={u['length']} cov={u.get('coverage', 0.0):.1f}",
            )

        return {
            "scaffolds": final_scaffolds,
            "unitigs": unitigs,
            "total_scaffolds": len(final_scaffolds),
            "total_unitigs": len(unitigs),
            "total_length": sum(s["length"] for s in final_scaffolds),
            "top_length": final_scaffolds[0]["length"] if final_scaffolds else 0,
            "threads_used": n_threads,
        }
