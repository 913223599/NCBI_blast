# -*- coding: utf-8 -*-
"""
PhagePostprocessStep - W4.1 噬菌体组装后置精修步骤
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Dict

from ..core.base import BaseAssemblyStep
from ..phage.postprocess import run_phage_assembly_postprocess


class PhagePostprocessStep(BaseAssemblyStep):
    """对噬菌体/病毒组装结果执行 DTR/包装策略推断、跨接环化校验与 TerL 起点旋转。"""

    def is_completed(self) -> bool:
        report_file = self.context.base_dir / "phage_assembly_report.json"
        return report_file.is_file() and report_file.stat().st_size > 0

    async def execute(self) -> bool:
        asm_fasta = self.context.get("assembly_fasta")
        if asm_fasta is None or not Path(asm_fasta).is_file():
            return True

        config = self.context.config or {}
        raw_params = config.get("params")
        params: Dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}

        r1 = self.context.get("r1")
        r2 = self.context.get("r2")
        long_reads = self.context.get("long_reads")
        threads = int(params.get("threads") or 0)
        prefer_minimap2 = bool(params.get("prefer_minimap2", True))
        prefer_dnaapler = bool(params.get("prefer_dnaapler", True))

        if self.on_progress:
            self.on_progress(95.0, "正在执行噬菌体末端包装推断与 TerL 起点标准化...")

        report = await asyncio.to_thread(
            run_phage_assembly_postprocess,
            Path(asm_fasta),
            self.context.base_dir,
            Path(r1) if r1 and Path(r1).is_file() else None,
            Path(r2) if r2 and Path(r2).is_file() else None,
            Path(long_reads) if long_reads and Path(long_reads).is_file() else None,
            threads=threads,
            prefer_minimap2=prefer_minimap2,
            prefer_dnaapler=prefer_dnaapler,
        )
        self.context.update("phage_postprocess_report", report)
        std_fasta = report.get("standardized_fasta")
        if std_fasta and Path(std_fasta).is_file():
            self.context.update("standardized_fasta", Path(std_fasta))

        if self.on_log and isinstance(report, dict) and not report.get("skipped"):
            pkg = report.get("packaging", {})
            circ = report.get("circularity", {})
            reor = report.get("reorientation", {})
            self.on_log(
                f"[PhagePostprocess] 包装策略={pkg.get('strategy', 'unknown')} "
                f"({pkg.get('confidence', 'low')}) | 环化校验={'通过' if circ.get('verified_circular') else '未证实'} "
                f"(跨越 {circ.get('spanning_reads', 0)} 条) | 起点旋转 Contig={reor.get('rotated_contigs', 0)}"
            )
        return True
