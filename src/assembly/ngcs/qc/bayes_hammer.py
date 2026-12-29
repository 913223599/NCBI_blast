# -*- coding: utf-8 -*-
"""
NGCS SPAdes BayesHammer 生产级读段纠错引擎 (Production BayesHammer Error Correction).
基于 SPAdes 内核的 Hamming 空间子聚类与贝叶斯质量加权模型，
实现零微重复过平滑、高保真假阳性碱基纠正与严重损坏孤儿读段过滤。
接入 src.assembly.ngcs.runtime 统一调度。
"""
from __future__ import annotations

import logging
import os
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

from src.assembly.ngcs.runtime import resolve_tool_runner, run_process, to_exec_path
from src.assembly.ngcs.utils.cpu_manager import get_adaptive_cpu_count

logger = logging.getLogger("Assembly.NGCS.QC.BayesHammer")


@dataclass
class BayesHammerResult:
    status: str
    corrected_fq1: str
    corrected_fq2: str
    unpaired_fq: Optional[str] = None
    modified_reads: int = 0
    modified_bases: int = 0
    total_reads: int = 0
    wall_clock_seconds: float = 0.0
    log_file: str = ""


def _locate_corrected_files(out_path: Path) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    corrected_dir = out_path / "corrected"
    corr_r1: Optional[str] = None
    corr_r2: Optional[str] = None
    unpaired_r: Optional[str] = None
    if not corrected_dir.exists():
        return corr_r1, corr_r2, unpaired_r
    for f in sorted(corrected_dir.glob("*.cor.fastq.gz")):
        fname = f.name
        if "unpaired" in fname.lower():
            unpaired_r = str(f)
        elif re.search(r"_1\.00\.0_0\.cor\.fastq\.gz$", fname) or re.search(r"(?:^|[_.-])(?:R1|1)\.cor\.fastq\.gz$", fname):
            corr_r1 = str(f)
        elif re.search(r"_2\.00\.0_0\.cor\.fastq\.gz$", fname) or re.search(r"(?:^|[_.-])(?:R2|2)\.cor\.fastq\.gz$", fname):
            corr_r2 = str(f)
    # 兜底：若按标准 SPAdes 命名未匹配到单端文件（-s 模式），取首个非 unpaired 文件
    if corr_r1 is None:
        non_unpaired = [f for f in sorted(corrected_dir.glob("*.cor.fastq.gz")) if "unpaired" not in f.name.lower()]
        if len(non_unpaired) == 1:
            corr_r1 = str(non_unpaired[0])
    return corr_r1, corr_r2, unpaired_r


def _parse_spades_log(log_file: Path) -> Tuple[int, int, int]:
    mod_bases = 0
    mod_reads = 0
    tot_reads = 0
    if not log_file.exists():
        return mod_bases, mod_reads, tot_reads
    try:
        with open(log_file, "r", encoding="utf-8", errors="ignore") as lf:
            for line in lf:
                if "Correction done. Changed" in line:
                    m = re.search(r"Changed (\d+) bases in (\d+) reads", line)
                    if m:
                        mod_bases = int(m.group(1))
                        mod_reads = int(m.group(2))
                elif "Total" in line and "reads processed" in line:
                    m = re.search(r"Total (\d+) reads processed", line)
                    if m:
                        tot_reads = int(m.group(1))
    except OSError as exc:
        logger.warning("读取 BayesHammer 日志失败 (%s): %s", log_file, exc)
    return mod_bases, mod_reads, tot_reads


class BayesHammerFilter:
    """
    SPAdes BayesHammer 纠错器工业级包装:
    1. 自动探测本地原生 spades.py/spades 或 WSL2 中的可执行文件;
    2. 多核并发加速，对接自适应 CPU 预算与核心保留;
    3. Hamming 图子聚类保证多拷贝物理隔离，避免微重复过平滑;
    4. 孤儿受损读段自动剥离至 unpaired 文件，确保双端配对纯净度。
    """

    def __init__(
        self,
        threads: Optional[int] = None,
        memory_gb: int = 16,
        cpu_ratio: float = 0.90,
        verbose: bool = True,
    ):
        if threads is None:
            self.threads = get_adaptive_cpu_count(ratio=cpu_ratio)
        else:
            self.threads = threads

        self.memory_gb = memory_gb
        self.verbose = verbose
        self.spades_runner, self.is_wsl = self._find_spades_executable()

    def _find_spades_executable(self) -> Tuple[Optional[List[str]], bool]:
        """探测 spades.py / spades 可执行路径（优先项目托管 SPAdes 运行时，次选原生 PATH / WSL2）。"""
        try:
            from src.assembly.spades.manager import resolve_spades_runner

            managed_runner, managed_wsl = resolve_spades_runner()
            if managed_runner:
                return managed_runner, managed_wsl
        except Exception as exc:
            logger.debug("从托管 SPAdes 管理器解析失败，回退常规探测: %s", exc)
        for tool in ("spades.py", "spades"):
            runner, use_wsl = resolve_tool_runner(tool, allow_wsl=True)
            if runner:
                return runner, use_wsl
        return None, False

    def run(
        self,
        clean_fq1: str,
        clean_fq2: str,
        output_dir: str,
    ) -> BayesHammerResult:
        """对双端 clean reads 执行 BayesHammer 纠错。"""
        t0 = time.time()
        out_path = Path(output_dir).resolve()
        out_path.mkdir(parents=True, exist_ok=True)

        if not self.spades_runner:
            if self.verbose:
                print("[-] [BayesHammer] 未在原生系统或 WSL2 中检测到 spades.py，跳过纠错阶段，直通下游。")
            return BayesHammerResult(
                status="SKIPPED",
                corrected_fq1=clean_fq1,
                corrected_fq2=clean_fq2,
                wall_clock_seconds=0.0,
            )

        has_r2 = bool(clean_fq2 and clean_fq2 != "-")
        if self.verbose:
            print("[*] [Phase 00c] 启动 SPAdes BayesHammer 高保真读段纠错引擎...")
            print(f"    输入 R1 : {os.path.basename(clean_fq1)}")
            if has_r2:
                print(f"    输入 R2 : {os.path.basename(clean_fq2)}")
            mode_label = "WSL2" if self.is_wsl else "Native"
            print(f"    并发线程: {self.threads} | 内存上限: {self.memory_gb} GB (模式: {mode_label})")

        cmd = [
            *self.spades_runner,
            "--only-error-correction",
        ]
        if has_r2:
            cmd.extend([
                "-1", to_exec_path(clean_fq1, use_wsl=self.is_wsl),
                "-2", to_exec_path(clean_fq2, use_wsl=self.is_wsl),
            ])
        else:
            cmd.extend(["-s", to_exec_path(clean_fq1, use_wsl=self.is_wsl)])
        cmd.extend([
            "-o", to_exec_path(str(out_path), use_wsl=self.is_wsl),
            "-t", str(self.threads),
            "-m", str(self.memory_gb),
        ])

        try:
            res = run_process(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning("BayesHammer 子进程启动异常: %s", exc)
            return BayesHammerResult(
                status="FAILED",
                corrected_fq1=clean_fq1,
                corrected_fq2=clean_fq2,
                wall_clock_seconds=round(time.time() - t0, 2),
            )

        if res.returncode != 0:
            out_tail = str(res.stdout)[-1000:] if res.stdout else ""
            logger.warning("BayesHammer 执行失败 (Exit Code %s): %s", res.returncode, out_tail)
            if self.verbose:
                print(f"[!] [BayesHammer] 执行失败 (Exit Code {res.returncode}):")
                print(out_tail)
            return BayesHammerResult(
                status="FAILED",
                corrected_fq1=clean_fq1,
                corrected_fq2=clean_fq2,
                wall_clock_seconds=round(time.time() - t0, 2),
            )

        corr_r1, corr_r2, unpaired_r = _locate_corrected_files(out_path)
        if not corr_r1 or (has_r2 and not corr_r2):
            if self.verbose:
                print("[!] [BayesHammer] 未在输出目录中定位到纠错完成的 FASTQ 文件，降级使用输入读段。")
            return BayesHammerResult(
                status="NOT_FOUND",
                corrected_fq1=clean_fq1,
                corrected_fq2=clean_fq2,
                wall_clock_seconds=round(time.time() - t0, 2),
            )
        final_r2 = corr_r2 if has_r2 and corr_r2 else (clean_fq2 if not has_r2 else "")

        log_file = out_path / "spades.log"
        mod_bases, mod_reads, tot_reads = _parse_spades_log(log_file)
        dt = round(time.time() - t0, 2)
        if self.verbose:
            print(f"[*] [BayesHammer] 纠错完成! 耗时: {dt:.2f} s")
            print(f"    高置信修正碱基数: {mod_bases} | 涉及读段: {mod_reads}")
            print(f"    清洗输出 R1: {os.path.basename(corr_r1)}")
            if corr_r2:
                print(f"    清洗输出 R2: {os.path.basename(corr_r2)}")
            if unpaired_r:
                print(f"    孤儿读段剥离: {os.path.basename(unpaired_r)} (保障双端配对 100% 纯净)")

        return BayesHammerResult(
            status="SUCCESS",
            corrected_fq1=corr_r1,
            corrected_fq2=final_r2,
            unpaired_fq=unpaired_r,
            modified_reads=mod_reads,
            modified_bases=mod_bases,
            total_reads=tot_reads,
            wall_clock_seconds=dt,
            log_file=str(log_file),
        )
