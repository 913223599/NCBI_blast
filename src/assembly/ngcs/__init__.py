# -*- coding: utf-8 -*-
"""
NGCS 内置基因组组装引擎（Neural Genome Coordinate System）。

采用惰性导出以保证在无 scipy/edlib 等可选依赖的离线环境中可安全导入包本身。
"""
from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from src.assembly.ngcs.consensus.hierarchical_polisher import HierarchicalPolisher
    from src.assembly.ngcs.consensus.poa import POAGraph, polish_genomic_contig
    from src.assembly.ngcs.consensus.post_processor import AssemblyPostProcessor
    from src.assembly.ngcs.graph.bidirected import BidirectedOverlapGraph, DirectedStringGraphAssembler
    from src.assembly.ngcs.pipeline import NGCSAssembler, assemble_fastq
    from src.assembly.ngcs.pipeline_hybrid import assemble_hybrid_from_unitigs
    from src.assembly.ngcs.pipeline_sr import NGCSSrAssembler, assemble_short_reads
    from src.assembly.ngcs.shortread import assemble_paired_end
    from src.assembly.ngcs.spectral.backbone import build_manifold_backbone, trim_circular_overhang
    from src.assembly.ngcs.spectral.circular_trimmer import trim_circular_wrap
    from src.assembly.ngcs.spectral.gauge import solve_spectral_harmonic_gauge
    from src.assembly.ngcs.storage.read_store import ReadStore
    from src.assembly.ngcs.utils.evaluate import circular_shift_align, load_gold_standards

__version__ = "2.2.0"

_LAZY_EXPORTS = {
    "NGCSAssembler": ("src.assembly.ngcs.pipeline", "NGCSAssembler"),
    "assemble_fastq": ("src.assembly.ngcs.pipeline", "assemble_fastq"),
    "NGCSSrAssembler": ("src.assembly.ngcs.pipeline_sr", "NGCSSrAssembler"),
    "assemble_short_reads": ("src.assembly.ngcs.pipeline_sr", "assemble_short_reads"),
    "assemble_hybrid_from_unitigs": ("src.assembly.ngcs.pipeline_hybrid", "assemble_hybrid_from_unitigs"),
    "AssemblyPostProcessor": ("src.assembly.ngcs.consensus.post_processor", "AssemblyPostProcessor"),
    "HierarchicalPolisher": ("src.assembly.ngcs.consensus.hierarchical_polisher", "HierarchicalPolisher"),
    "ReadStore": ("src.assembly.ngcs.storage.read_store", "ReadStore"),
    "BidirectedOverlapGraph": ("src.assembly.ngcs.graph.bidirected", "BidirectedOverlapGraph"),
    "DirectedStringGraphAssembler": ("src.assembly.ngcs.graph.bidirected", "DirectedStringGraphAssembler"),
    "solve_spectral_harmonic_gauge": ("src.assembly.ngcs.spectral.gauge", "solve_spectral_harmonic_gauge"),
    "build_manifold_backbone": ("src.assembly.ngcs.spectral.backbone", "build_manifold_backbone"),
    "trim_circular_overhang": ("src.assembly.ngcs.spectral.backbone", "trim_circular_overhang"),
    "trim_circular_wrap": ("src.assembly.ngcs.spectral.circular_trimmer", "trim_circular_wrap"),
    "POAGraph": ("src.assembly.ngcs.consensus.poa", "POAGraph"),
    "polish_genomic_contig": ("src.assembly.ngcs.consensus.poa", "polish_genomic_contig"),
    "assemble_paired_end": ("src.assembly.ngcs.shortread", "assemble_paired_end"),
    "circular_shift_align": ("src.assembly.ngcs.utils.evaluate", "circular_shift_align"),
    "load_gold_standards": ("src.assembly.ngcs.utils.evaluate", "load_gold_standards"),
}

__all__ = [
    "NGCSAssembler",
    "assemble_fastq",
    "NGCSSrAssembler",
    "assemble_short_reads",
    "assemble_hybrid_from_unitigs",
    "AssemblyPostProcessor",
    "HierarchicalPolisher",
    "ReadStore",
    "BidirectedOverlapGraph",
    "DirectedStringGraphAssembler",
    "solve_spectral_harmonic_gauge",
    "build_manifold_backbone",
    "trim_circular_overhang",
    "trim_circular_wrap",
    "POAGraph",
    "polish_genomic_contig",
    "assemble_paired_end",
    "circular_shift_align",
    "load_gold_standards",
    "__version__",
]


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    mod = importlib.import_module(module_name)
    value = getattr(mod, attr_name)
    globals()[name] = value
    return value
