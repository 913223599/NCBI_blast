# -*- coding: utf-8 -*-
"""
纯 Python 高精度多核内置注释引擎 (BuiltinEngine)
提供 100% 宿主跨平台兼容、零外部环境依赖的基准 ORF/RNA 模型构建
"""
import asyncio
import logging
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Callable

from .base import BaseAnnotationEngine
from ..types import FeatureItem, AnnotationRunRequest
from ..builtin_annotator import BuiltinAnnotator

logger = logging.getLogger("analysis.annotation.engines.builtin")


class BuiltinEngine(BaseAnnotationEngine):
    """内置高性能特征预测引擎"""

    def __init__(self):
        super().__init__(name="Builtin")

    async def is_available(self) -> bool:
        return True

    async def run(
        self,
        input_fasta: Path,
        work_dir: Path,
        req: AnnotationRunRequest,
        threads: int,
        prefix: str,
        on_progress: Optional[Callable[[int, str, Optional[str]], None]] = None
    ) -> Tuple[List[FeatureItem], Dict[str, str]]:
        self._raise_if_cancelled("内置引擎启动前任务已取消")
        annotator = BuiltinAnnotator(
            genetic_code=req.genetic_code,
            min_orf_len_bp=req.min_contig_len,
            prefix=prefix
        )

        def prog_callback(pct: int, msg: str):
            if on_progress:
                on_progress(pct, f"[内置高精度引擎] {msg}", None)

        summary, features, files = await asyncio.to_thread(
            annotator.annotate_fasta,
            fasta_file_path=input_fasta,
            output_dir=work_dir,
            on_progress=prog_callback,
            cancel_event=self.cancel_event,
        )
        self._raise_if_cancelled("内置引擎执行期间任务已取消")

        for feat in features:
            if not feat.source_engine:
                feat.source_engine = "Builtin"

        if req.sample_type.upper() in ("PHAGE", "BACTERIA"):
            self._raise_if_cancelled("非编码 RNA 扫描前任务已取消")
            if self.cancel_event is not None:
                rna_features = await asyncio.to_thread(
                    annotator.scan_noncoding_rna_wsl,
                    input_fasta,
                    work_dir,
                    prefix,
                    self.cancel_event,
                )
            else:
                rna_features = await asyncio.to_thread(
                    annotator.scan_noncoding_rna_wsl, input_fasta, work_dir, prefix
                )
            if rna_features:
                features.extend(rna_features)

        return features, files
