# -*- coding: utf-8 -*-
"""
基因组共线性比较分析模块 (src/analysis/synteny)
支持多源拼接/注释/在库基因组的核酸与蛋白共线性比对、Contig 参考重排定向、
结构变异（倒位/易位/特异岛）识别及异步持久化队列调度。
"""
from .db import SyntenyDB, synteny_db
from .engine import SyntenyEngine
from .manager import SyntenyManager, get_synteny_manager
from .queue import SyntenyQueue, synteny_queue
from .types import (
    ContigSegment,
    SyntenyAlignmentHit,
    SyntenyAlignMode,
    SyntenyBlock,
    SyntenyBlockEvent,
    SyntenyComparisonScope,
    SyntenyExtractRegionRequest,
    SyntenyFeature,
    SyntenyGenomeSource,
    SyntenyGenomeTrack,
    SyntenyPairMetrics,
    SyntenyRenameRequest,
    SyntenyResult,
    SyntenyRunRequest,
    SyntenySourceKind,
    SyntenySummary,
    SyntenyUnalignedIsland,
)

__all__ = [
    "ContigSegment",
    "SyntenyAlignMode",
    "SyntenyAlignmentHit",
    "SyntenyBlock",
    "SyntenyBlockEvent",
    "SyntenyComparisonScope",
    "SyntenyDB",
    "SyntenyEngine",
    "SyntenyExtractRegionRequest",
    "SyntenyFeature",
    "SyntenyGenomeSource",
    "SyntenyGenomeTrack",
    "SyntenyManager",
    "SyntenyPairMetrics",
    "SyntenyQueue",
    "SyntenyRenameRequest",
    "SyntenyResult",
    "SyntenyRunRequest",
    "SyntenySourceKind",
    "SyntenySummary",
    "SyntenyUnalignedIsland",
    "get_synteny_manager",
    "synteny_db",
    "synteny_queue",
]
