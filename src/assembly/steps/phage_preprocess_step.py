# -*- coding: utf-8 -*-
"""
PhagePreprocessStep - W4.1 噬菌体组装前置步骤（去宿主过滤 + 超高深度同步下采样）
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Dict

from ..core.base import BaseAssemblyStep
from ..phage.preprocess import run_phage_preprocess


class PhagePreprocessStep(BaseAssemblyStep):
    """在 NGCS 组装前按需执行宿主污染剔除与超高深度流式下采样。"""

    def is_completed(self) -> bool:
        report_file = self.context.base_dir / "phage_preprocess_report.json"
        return report_file.is_file() and report_file.stat().st_size > 0

    async def execute(self) -> bool:
        config = self.context.config or {}
        raw_params = config.get("params")
        params: Dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}

        enable_host_filter = bool(params.get("enable_host_filter", False))
        enable_downsample = bool(params.get("enable_depth_downsample", False))
        if not (enable_host_filter or enable_downsample):
            return True

        r1 = self.context.get("r1")
        r2 = self.context.get("r2")
        long_reads = self.context.get("long_reads")
        if r1 is None or not Path(r1).is_file():
            return True

        raw_host = params.get("host_fasta") or config.get("host_fasta")
        host_fasta = Path(str(raw_host)) if raw_host else None
        target_depth = float(params.get("target_depth") or 300.0)
        est_genome_bp = int(params.get("estimated_genome_bp") or 50_000)
        threads = int(params.get("threads") or 0)
        prefer_minimap2 = bool(params.get("prefer_minimap2", True))

        if self.on_progress:
            self.on_progress(6.0, "正在执行噬菌体组装前置处理 (去宿主/高深度均衡)...")

        work_dir = self.get_working_dir()
        report = await asyncio.to_thread(
            run_phage_preprocess,
            Path(r1),
            Path(r2) if r2 else None,
            Path(long_reads) if long_reads else None,
            work_dir,
            enable_host_filter=enable_host_filter,
            host_fasta=host_fasta,
            enable_depth_downsample=enable_downsample,
            target_depth=target_depth,
            estimated_genome_bp=est_genome_bp,
            threads=threads,
            prefer_minimap2=prefer_minimap2,
        )

        if report.get("active_r1"):
            self.context.update("r1", Path(report["active_r1"]))
        if report.get("active_r2"):
            self.context.update("r2", Path(report["active_r2"]))
        if report.get("active_long_reads"):
            self.context.update("long_reads", Path(report["active_long_reads"]))
        self.context.update("phage_preprocess_report", report)

        if self.on_log:
            hf = report.get("host_filter", {})
            ds = report.get("downsample", {})
            if hf.get("enabled"):
                self.on_log(
                    f"[PhagePreprocess] 去宿主 ({hf.get('method')}): "
                    f"输入 {hf.get('input_reads')} 条 -> 剔除宿主 {hf.get('host_removed_reads')} 条 "
                    f"({hf.get('host_ratio_pct')}%), 保留 {hf.get('retained_reads')} 条"
                )
            if ds.get("triggered"):
                self.on_log(
                    f"[PhagePreprocess] 超高深度下采样: {ds.get('estimated_depth_before')}x -> "
                    f"{ds.get('estimated_depth_after')}x (保留率 {ds.get('keep_ratio')})"
                )

        if self.on_progress:
            self.on_progress(10.0, "噬菌体前置预处理完成，进入 NGCS 拼接...")
        return True
