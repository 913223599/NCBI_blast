# -*- coding: utf-8 -*-
"""
全基因组扫描纯数据结构定义（无 torch / 重型 ML 依赖）。

供后端流水线、结果导出器与离线单元测试直接导入，避免在 CI 极简环境下触发重型依赖加载。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List

from ..benchmark.metrics import PredictedRegion
from .protein_gate import RegionGateResult


@dataclass
class ScanResult:
    """全基因组扫描结果与分阶段耗时统计。"""

    contigs_bp: Dict[str, int]
    total_bp: int
    total_windows: int
    raw_regions: List[PredictedRegion]
    verified_regions: List[PredictedRegion]
    gate_details: List[RegionGateResult] = field(default_factory=list)
    timings_sec: Dict[str, float] = field(default_factory=dict)
    region_profiles: Dict[str, List[Dict[str, Any]]] = field(default_factory=dict)
    contig_score_tracks: Dict[str, List[Dict[str, Any]]] = field(default_factory=dict)
    region_functional_modules: Dict[str, Dict[str, Any]] = field(default_factory=dict)


__all__ = [
    "PredictedRegion",
    "RegionGateResult",
    "ScanResult",
]
