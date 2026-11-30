# -*- coding: utf-8 -*-
"""
噬菌体遗传密码表自动选择器 (GeneticCodeSelector)

本模块已下沉至公共基础层 `src.core.bio_services.orf_predictor`，此处保留兼容导出与默认阈值绑定。
"""
from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

from ...core.bio_services.orf_predictor import (
    METAGENOMIC_BINS_4,
    METAGENOMIC_BINS_11,
    SUPPORTED_GENETIC_CODES,
    get_stop_codons_for_table,
    predict_orfs_pyrodigal,
    select_optimal_genetic_code as _core_select_optimal_genetic_code,
)
from .thresholds import DEFAULT_THRESHOLDS, GeneticCodeThresholds


def select_optimal_genetic_code(
    dna_seq: str,
    *,
    default_code: int = 11,
    min_seq_bp: Optional[int] = None,
    thresholds: GeneticCodeThresholds = DEFAULT_THRESHOLDS.genetic_code,
) -> Tuple[int, bool, Dict[int, Dict[str, Any]]]:
    """评估 11 / 4 / 15 号遗传密码表下的 ORF 编码完整性并自动返回最优密码表。"""
    return _core_select_optimal_genetic_code(
        dna_seq,
        default_code=default_code,
        min_seq_bp=min_seq_bp,
        thresholds=thresholds,
    )


__all__ = [
    "SUPPORTED_GENETIC_CODES",
    "METAGENOMIC_BINS_11",
    "METAGENOMIC_BINS_4",
    "get_stop_codons_for_table",
    "predict_orfs_pyrodigal",
    "select_optimal_genetic_code",
]
