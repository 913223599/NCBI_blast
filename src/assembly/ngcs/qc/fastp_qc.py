# -*- coding: utf-8 -*-
"""
NGCS Fastp Quality Control & Adapter Trimming Engine.
接入 src.assembly.ngcs.runtime 实现跨平台工具探测、PID+UUID 独占临时目录与安全子进程调度。
"""
from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from src.assembly.ngcs.runtime import (
    build_wsl_prefix,
    make_task_temp_dir,
    remove_task_temp_dir,
    resolve_tool_runner,
    run_process,
    to_exec_path,
)

logger = logging.getLogger("Assembly.NGCS.QC.Fastp")


@dataclass
class QCResult:
    status: str
    clean_fq1: str
    clean_fq2: str
    html_report: str
    json_report: str
    total_reads_before: int = 0
    total_bases_before: int = 0
    total_reads_after: int = 0
    total_bases_after: int = 0
    q20_rate_before: float = 0.0
    q30_rate_before: float = 0.0
    q20_rate_after: float = 0.0
    q30_rate_after: float = 0.0
    adapter_trimmed_reads: int = 0
    low_quality_dropped_reads: int = 0
    wall_clock_seconds: float = 0.0
    raw_metrics: Dict[str, Any] = field(default_factory=dict)


def _detect_fastq_ext(path: str) -> str:
    lower = path.lower()
    for ext in (".fastq.gz", ".fq.gz", ".fastq", ".fq"):
        if lower.endswith(ext):
            return ext
    return ".fq"


def _link_input_file(src_path: str, dst_path: str, *, use_wsl: bool) -> str:
    """在任务隔离目录内创建带原始扩展名的符号链接；本地无权限时回退绝对路径。"""
    src_exec = to_exec_path(src_path, use_wsl=use_wsl)
    if use_wsl:
        res = run_process([*build_wsl_prefix(), "ln", "-sf", src_exec, dst_path], capture_output=True, text=True)
        if res.returncode != 0:
            logger.warning("WSL 创建 fastp 输入软链失败 (%s -> %s)，回退原路径", src_exec, dst_path)
            return src_exec
        return dst_path
    try:
        os.symlink(src_exec, dst_path)
        return dst_path
    except OSError as exc:
        logger.debug("本地创建 fastp 输入软链失败 (%s -> %s): %s，回退原路径", src_exec, dst_path, exc)
        return src_exec


def _extract_qc_metrics(json_report: str) -> Dict[str, Any]:
    if not os.path.exists(json_report):
        return {}
    try:
        with open(json_report, "r", encoding="utf-8") as fh:
            data = json.load(fh)
            return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("解析 fastp.json 失败 (%s): %s", json_report, exc)
        return {}


class FastpQCFilter:
    """
    Production Fastp Preprocessing & Quality Control Filter:
    - Auto-detects Illumina PE adapters and trims adapter contamination.
    - 3' sliding window quality trimming (Q20).
    - Poly-G tail clipping for NovaSeq 2-color chemistry.
    - Length filtering (>= 60 bp) and N-base filtering (<= 3 N's).
    - Per-task isolated temp symlink directory (safe for concurrent runs).
    """

    def __init__(
        self,
        min_quality: int = 20,
        min_length: int = 60,
        max_unqualified_pct: int = 30,
        trim_poly_g: bool = True,
        enable_low_complexity_filter: bool = False,
        threads: int = 16,
        verbose: bool = True,
    ):
        self.min_quality = min_quality
        self.min_length = min_length
        self.max_unqualified_pct = max_unqualified_pct
        self.trim_poly_g = trim_poly_g
        self.enable_low_complexity_filter = enable_low_complexity_filter
        self.threads = max(1, min(16, int(threads)))
        self.verbose = verbose

    def _log(self, msg: str) -> None:
        if self.verbose:
            ts = time.strftime("%H:%M:%S")
            print(f"[{ts}] [NGCS QC] {msg}", flush=True)

    def _prepare_inputs(
        self,
        fq1: str,
        fq2: str,
        has_r2: bool,
        tmp_dir: str,
        use_wsl: bool,
    ) -> Tuple[str, str]:
        ext1 = _detect_fastq_ext(fq1)
        ext2 = _detect_fastq_ext(fq2) if has_r2 else ".fq"
        sep = "/" if use_wsl else os.sep
        in1_target = f"{tmp_dir}{sep}in_1{ext1}"
        in1_path = _link_input_file(fq1, in1_target, use_wsl=use_wsl)
        in2_path = ""
        if has_r2:
            in2_target = f"{tmp_dir}{sep}in_2{ext2}"
            in2_path = _link_input_file(fq2, in2_target, use_wsl=use_wsl)
        return in1_path, in2_path

    def _build_command(
        self,
        runner: List[str],
        in1_path: str,
        in2_path: str,
        clean_fq1: str,
        clean_fq2: str,
        html_report: str,
        json_report: str,
        has_r2: bool,
        fq2: str,
        max_reads: Optional[int],
        use_wsl: bool,
    ) -> List[str]:
        cmd = [
            *runner,
            "-i", in1_path,
            "-o", to_exec_path(clean_fq1, use_wsl=use_wsl),
            "-h", to_exec_path(html_report, use_wsl=use_wsl),
            "-j", to_exec_path(json_report, use_wsl=use_wsl),
            "-w", str(self.threads),
            "--cut_tail",
            "--cut_mean_quality", str(self.min_quality),
            "--qualified_quality_phred", str(self.min_quality),
            "--unqualified_percent_limit", str(self.max_unqualified_pct),
            "--length_required", str(self.min_length),
            "--n_base_limit", "3",
            "-z", "1",
        ]
        if self.enable_low_complexity_filter:
            cmd.append("--low_complexity_filter")
        if has_r2:
            cmd.extend(["-I", in2_path, "-O", to_exec_path(clean_fq2, use_wsl=use_wsl), "--detect_adapter_for_pe"])
        if self.trim_poly_g:
            cmd.append("--trim_poly_g")
        if max_reads and max_reads > 0:
            # For PE data, fastp's --reads_to_process counts read pairs.
            pairs_to_process = max(1, max_reads // 2) if (has_r2 and os.path.exists(fq2)) else max_reads
            cmd.extend(["--reads_to_process", str(pairs_to_process)])
        return cmd

    def run(
        self,
        fq1: str,
        fq2: str,
        output_dir: str,
        max_reads: Optional[int] = None,
    ) -> QCResult:
        os.makedirs(output_dir, exist_ok=True)
        clean_fq1 = os.path.join(output_dir, "clean_1.fq.gz")
        clean_fq2 = os.path.join(output_dir, "clean_2.fq.gz")
        html_report = os.path.join(output_dir, "fastp.html")
        json_report = os.path.join(output_dir, "fastp.json")

        t0 = time.time()
        self._log(f"Starting Fastp Quality Control (Threads: {self.threads})...")
        self._log(f"  Input PE 1: {fq1}")
        self._log(f"  Input PE 2: {fq2}")

        runner, use_wsl = resolve_tool_runner("fastp")
        if not runner:
            self._log("[WARN] fastp executable not found in native PATH or WSL.")
            return QCResult(
                status="FAILED",
                clean_fq1=fq1,
                clean_fq2=fq2,
                html_report=html_report,
                json_report=json_report,
                wall_clock_seconds=round(time.time() - t0, 2),
            )

        has_r2 = bool(fq2 and fq2 != "-")
        task_tmp_dir = ""
        try:
            task_tmp_dir = make_task_temp_dir("ngcs_qc", use_wsl=use_wsl)
            in1_path, in2_path = self._prepare_inputs(fq1, fq2, has_r2, task_tmp_dir, use_wsl)
            cmd = self._build_command(
                runner=runner,
                in1_path=in1_path,
                in2_path=in2_path,
                clean_fq1=clean_fq1,
                clean_fq2=clean_fq2,
                html_report=html_report,
                json_report=json_report,
                has_r2=has_r2,
                fq2=fq2,
                max_reads=max_reads,
                use_wsl=use_wsl,
            )
            res = run_process(cmd, capture_output=True, text=True)
        finally:
            if task_tmp_dir:
                remove_task_temp_dir(task_tmp_dir, use_wsl=use_wsl)

        wall_time = round(time.time() - t0, 2)
        out_ok = os.path.exists(clean_fq1) and (not has_r2 or os.path.exists(clean_fq2))
        if res.returncode != 0 or not out_ok:
            stderr_tail = res.stderr[:500] if res.stderr else "No stderr"
            self._log(f"[WARN] fastp returned non-zero ({res.returncode}): {stderr_tail}")
            return QCResult(
                status="FAILED",
                clean_fq1=fq1,
                clean_fq2=fq2,
                html_report=html_report,
                json_report=json_report,
                wall_clock_seconds=wall_time,
            )

        metrics = _extract_qc_metrics(json_report)
        summary = metrics.get("summary", {})
        before = summary.get("before_filtering", {})
        after = summary.get("after_filtering", {})
        filtering = metrics.get("filtering_result", {})
        adapter = metrics.get("adapter_cutting", {})

        reads_before = before.get("total_reads", 0)
        bases_before = before.get("total_bases", 0)
        q20_before = round(before.get("q20_rate", 0.0) * 100.0, 2)
        q30_before = round(before.get("q30_rate", 0.0) * 100.0, 2)

        reads_after = after.get("total_reads", 0)
        bases_after = after.get("total_bases", 0)
        q20_after = round(after.get("q20_rate", 0.0) * 100.0, 2)
        q30_after = round(after.get("q30_rate", 0.0) * 100.0, 2)

        passed_pct = round(reads_after / max(1, reads_before) * 100.0, 2)
        adapter_reads = adapter.get("adapter_trimmed_reads", 0)
        low_q_reads = filtering.get("low_quality_reads", 0)

        self._log(
            f"[FASTP QC SUCCESS] Time: {wall_time} s | Passed Reads: {reads_after:,} "
            f"({passed_pct}%) | Q30: {q30_before}% -> {q30_after}%"
        )
        self._log(
            f"  Adapter Trimmed: {adapter_reads:,} reads | Low-Quality Dropped: {low_q_reads:,} reads"
        )

        return QCResult(
            status="SUCCESS",
            clean_fq1=clean_fq1,
            clean_fq2=clean_fq2 if has_r2 else "",
            html_report=html_report,
            json_report=json_report,
            total_reads_before=reads_before,
            total_bases_before=bases_before,
            total_reads_after=reads_after,
            total_bases_after=bases_after,
            q20_rate_before=q20_before,
            q30_rate_before=q30_before,
            q20_rate_after=q20_after,
            q30_rate_after=q30_after,
            adapter_trimmed_reads=adapter_reads,
            low_quality_dropped_reads=low_q_reads,
            wall_clock_seconds=wall_time,
            raw_metrics=metrics,
        )
