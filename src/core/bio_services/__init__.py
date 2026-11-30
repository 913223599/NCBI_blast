# -*- coding: utf-8 -*-
"""
共享生信服务基础层 (src.core.bio_services)
提供 CheckV 质量评估、DefenseFinder/dbAPIS 抗防御扫描与 Pyrodigal/遗传密码表预测能力。
"""
from .checkv_service import (
    CheckVContigQuality,
    CheckVRunResult,
    locate_checkv_db,
    parse_checkv_quality_summary,
    run_checkv_quality,
)
from .defense_scanner import (
    parse_defense_scan_payload,
    resolve_defense_hmm_paths,
    scan_defense_and_antidefense,
)
from .orf_predictor import (
    METAGENOMIC_BINS_4,
    METAGENOMIC_BINS_11,
    SUPPORTED_GENETIC_CODES,
    GeneticCodeThresholds,
    get_stop_codons_for_table,
    predict_orfs_pyrodigal,
    select_optimal_genetic_code,
)

__all__ = [
    "CheckVContigQuality",
    "CheckVRunResult",
    "locate_checkv_db",
    "parse_checkv_quality_summary",
    "run_checkv_quality",
    "parse_defense_scan_payload",
    "resolve_defense_hmm_paths",
    "scan_defense_and_antidefense",
    "METAGENOMIC_BINS_4",
    "METAGENOMIC_BINS_11",
    "SUPPORTED_GENETIC_CODES",
    "GeneticCodeThresholds",
    "get_stop_codons_for_table",
    "predict_orfs_pyrodigal",
    "select_optimal_genetic_code",
]
