# -*- coding: utf-8 -*-
"""
SPAdes 4.3 基因组拼接执行封装模块。

职责：
1. 规范化构建 SPAdes 命令行参数（支持短读双端/单端、二代+三代混合组装、模式与互斥校验、v4.3.0 --frugal）；
2. 实时解析 SPAdes 阶段日志并回调进度；
3. 解析 SPAdes v4.3.0 结构化退出码（64..68 / -11），输出清晰可操作的诊断信息；
4. 在 WSL /tmp 隔离目录安全执行（规避含空格路径与 DrvFs 性能瓶颈），并将产物规范化回写为标准
   assembly.fasta / assembly.gfa / assembly_manifest.json，无缝衔接下游 CheckV 与注释模块。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from src.assembly.engine.runner import CommandRunner
from src.assembly.ngcs.runtime import make_task_temp_dir, remove_task_temp_dir, to_exec_path
from src.core.compat import win_no_window_flags
from src.core.wsl_runtime import wsl_get_best_distro

from .manager import SPADES_FRUGAL_MIN_VERSION, compare_versions, get_spades_manager
from .runtime_libs import is_gcc_runtime_compat_error

logger = logging.getLogger("Assembly.SpadesRunner")

SPADES_MODES: Dict[str, Optional[str]] = {
    "isolate": "--isolate",
    "careful": "--careful",
    "meta": "--meta",
    "plasmid": "--plasmid",
    "metaplasmid": "--metaplasmid",
    "metaviral": "--metaviral",
    "rnaviral": "--rnaviral",
    "default": None,
}

# SPAdes v4.3.0 官方错误码定义映射
SPADES_EXIT_CODE_MESSAGES: Dict[int, str] = {
    64: "输入测序文件格式异常（错误码 64），请检查 FASTQ/FASTA 完整性与双端配对一致性",
    65: "输入测序文件不存在或无法读取（错误码 65），请确认文件路径有效",
    66: "磁盘读写 I/O 错误（错误码 66），请检查磁盘剩余空间与目录权限",
    67: "SPAdes 参数组合非法或存在互斥冲突（错误码 67），请核对组装模式与输入数据类型",
    68: "SPAdes 运行内存达到上限（错误码 68），请调大内存上限、减少线程数，或开启省内存模式 (--frugal)",
    -11: "底层计算环境发生段错误（退出码 -11，常见于 WSL 内存不足），建议调小线程或开启 --frugal",
    139: "底层计算环境发生段错误（退出码 139，常见于 WSL 内存不足），建议调小线程或开启 --frugal",
}

_KMER_LIST_RE = re.compile(r"^\d+(?:,\d+)*$")
_SPADES_NODE_COV_RE = re.compile(r"(?:^|_)cov_(\d+(?:\.\d+)?)", re.IGNORECASE)
_SPADES_K_STAGE_RE = re.compile(r"={2,}\s*K(\d+)\s+(started|finished)", re.IGNORECASE)
_MISSING_SYMBOL_RE = re.compile(
    r"version\s+[`'\"]?(GLIBCXX_[0-9.]+|GLIBC_[0-9.]+|CXXABI_[0-9.]+|GCC_[0-9.]+|GOMP_[0-9.]+)[`'\"]?\s+not found",
    re.IGNORECASE,
)
_MISSING_SHARED_LIB_RE = re.compile(r"error while loading shared libraries:\s*([^\s:]+)", re.IGNORECASE)

# 仅匹配真实阶段起止日志，严禁匹配参数回显（如 MismatchCorrector will be SKIPPED）或异常退出致谢行
_SPADES_PROGRESS_RULES: Tuple[Tuple[Tuple[str, ...], int, str], ...] = (
    (("Starting SPAdes", "SPAdes pipeline started", "Command line:"), 12, "初始化 SPAdes 拼接引擎与输入校验..."),
    (("Read error correction started", "BayesHammer started"), 18, "SPAdes 读段纠错中 (BayesHammer)..."),
    (("Read error correction finished",), 28, "读段纠错完成，准备多阶 K-mer 建图..."),
    (("Assembling started",), 32, "SPAdes 多阶 De Bruijn 图构建中..."),
    (("Mismatch correction started",), 84, "SPAdes 错配与短插入缺失校正中..."),
    (("Mismatch correction finished",), 87, "错配校正完成，整理最终序列..."),
    (("Writing GFA graph", "Breaking scaffolds started", "Copy files started"), 89, "SPAdes 重复解析与支架输出中..."),
    (("SPAdes pipeline finished",), 95, "SPAdes 拼接完成，正在规范化产物与指标..."),
)

_SPADES_BOILERPLATE_ERR_SUBSTRS: Tuple[str, ...] = (
    "if the reason for this error is unclear",
    "spades finished with the following error code",
    "please provide us with params.txt",
    "spades log can be found here",
    "thank you for using spades",
)


def diagnose_spades_exit_code(returncode: int, log_tail: str = "") -> str:
    """结合 SPAdes v4.3.0 退出码与尾部日志输出面向用户的中文诊断说明。"""
    if returncode in SPADES_EXIT_CODE_MESSAGES:
        return SPADES_EXIT_CODE_MESSAGES[returncode]

    raw_tail = log_tail or ""
    low = raw_tail.lower()

    sym_match = _MISSING_SYMBOL_RE.search(raw_tail)
    if sym_match:
        missing_sym = sym_match.group(1)
        if missing_sym.upper().startswith("GLIBC_"):
            return (
                f"SPAdes 底层系统库版本不兼容（宿主机缺少 {missing_sym}），"
                "请升级 WSL Linux 发行版后重试"
            )
        return (
            f"SPAdes 底层 C++ 运行库不兼容（宿主机缺少 {missing_sym}），"
            "请在「设置 → 软件更新」点击一键修复/重装 SPAdes 以补齐独立 C++ 运行时库"
        )

    so_match = _MISSING_SHARED_LIB_RE.search(raw_tail)
    if so_match:
        missing_so = so_match.group(1)
        return (
            f"SPAdes 缺少底层共享库 {missing_so}，"
            "请在「设置 → 软件更新」点击一键修复/重装 SPAdes 运行时"
        )

    if "memory limit exceeded" in low or "bad_alloc" in low or "out of memory" in low:
        return SPADES_EXIT_CODE_MESSAGES[68]
    if "paired-end" in low and "meta" in low:
        return "SPAdes 宏基因组模式 (--meta) 要求提供双端测序数据 (R1/R2)"
    if "unsupported" in low and "frugal" in low:
        return "当前 SPAdes 版本不支持 --frugal 参数，请在「设置 → 软件更新」升级至 SPAdes v4.3.0+"
    if raw_tail:
        lines = [ln.strip() for ln in raw_tail.splitlines() if ln.strip()]
        filtered = [
            ln for ln in lines
            if not any(bp in ln.lower() for bp in _SPADES_BOILERPLATE_ERR_SUBSTRS)
        ]
        # 优先提取 SPAdes 显式错误行（== Error ==）或底层工具真实报错行
        explicit_err = next((ln for ln in reversed(filtered) if "== error ==" in ln.lower()), "")
        if explicit_err:
            return f"SPAdes 执行失败 (退出码 {returncode}): {explicit_err[:220]}"
        last_err = next(
            (ln for ln in reversed(filtered) if any(k in ln.lower() for k in ("error", "not found", "failed", "exception"))),
            "",
        )
        if last_err:
            return f"SPAdes 执行失败 (退出码 {returncode}): {last_err[:220]}"
    return f"SPAdes 拼接未正常完成 (退出码 {returncode})，请查看日志排查输入数据或参数配置"


def match_spades_progress(line: str) -> Optional[Tuple[int, str]]:
    """从单行 SPAdes 控制台日志提取进度百分比与中文阶段文案。"""
    clean = (line or "").strip()
    if not clean:
        return None

    k_match = _SPADES_K_STAGE_RE.search(clean)
    if k_match:
        k_val = int(k_match.group(1))
        action = k_match.group(2).lower()
        # 将常见 k=21..127 线性映射到 36..80 区间，保证阶梯单调推进
        norm = min(1.0, max(0.0, (k_val - 21) / 106.0))
        base_pct = round(36 + norm * 42) + (2 if action == "finished" else 0)
        verb = "完成" if action == "finished" else "构建中"
        return min(82, base_pct), f"SPAdes K-mer 图{verb} (K={k_val})..."

    for keywords, pct, desc in _SPADES_PROGRESS_RULES:
        if any(kw in clean for kw in keywords):
            return pct, desc
    return None


def _resolve_spades_mode(params: Dict[str, Any], sample_type: str) -> str:
    raw = str(params.get("spades_mode") or "").strip().lower()
    if raw in SPADES_MODES:
        return raw
    # 兼容直接复用通用 mode 字段的调用方
    generic = str(params.get("mode") or "").strip().lower()
    if generic in ("metagenome", "metagenome_deep", "unconstrained"):
        return "meta"
    if sample_type.upper() == "METAGENOME":
        return "meta"
    return "isolate"


def _infer_long_read_flag(lr_path: str, params: Dict[str, Any]) -> str:
    explicit = str(params.get("spades_long_read_type") or "auto").strip().lower()
    if explicit in ("pacbio", "pacbio_hifi", "hifi", "clr"):
        return "--pacbio"
    if explicit in ("nanopore", "ont"):
        return "--nanopore"
    low = os.path.basename(lr_path).lower()
    if any(tok in low for tok in ("pacbio", "hifi", "ccs", "clr")):
        return "--pacbio"
    return "--nanopore"


def build_spades_command(
    *,
    spades_cmd: Sequence[str],
    r1_exec: str,
    r2_exec: Optional[str],
    lr_exec: Optional[str],
    out_dir_exec: str,
    tech: str,
    sample_type: str,
    threads: int,
    params: Dict[str, Any],
    spades_version: str = "",
) -> Tuple[List[str], List[str]]:
    """
    构建符合 SPAdes v4.3.0 契约的 argv 参数列表与告警信息列表。
    校验参数互斥关系与格式合法性，防止命令注入。
    """
    warnings: List[str] = []
    cmd: List[str] = list(spades_cmd)
    mode_key = _resolve_spades_mode(params, sample_type)
    mode_flag = SPADES_MODES.get(mode_key)

    if mode_flag:
        cmd.append(mode_flag)

    # 输入读段
    if r2_exec:
        cmd.extend(["-1", r1_exec, "-2", r2_exec])
    else:
        if mode_key in ("meta", "metaplasmid", "metaviral"):
            warnings.append(f"SPAdes {mode_flag} 模式通常要求双端测序数据，单端输入可能导致运行失败")
        cmd.extend(["-s", r1_exec])

    if lr_exec:
        lr_flag = _infer_long_read_flag(lr_exec, params)
        cmd.extend([lr_flag, lr_exec])

    # 线程与内存预算
    safe_threads = max(1, min(64, int(threads or 4)))
    cmd.extend(["-t", str(safe_threads)])

    raw_mem = params.get("spades_memory_gb")
    if raw_mem is not None and str(raw_mem).strip() != "":
        mem_gb = max(2, min(512, int(raw_mem)))
        cmd.extend(["-m", str(mem_gb)])

    # K-mer 列表校验
    raw_k = str(params.get("spades_k_list") or "").strip()
    if raw_k and raw_k.lower() != "auto":
        if not _KMER_LIST_RE.match(raw_k):
            raise ValueError(f"非法的 SPAdes K-mer 列表参数: {raw_k!r}（仅允许英文逗号分隔的正奇数，如 21,33,55,77）")
        ks = [int(x) for x in raw_k.split(",")]
        if any(k < 15 or k > 127 or k % 2 == 0 for k in ks):
            raise ValueError(f"SPAdes K-mer 须为 15–127 之间的奇数: {raw_k!r}")
        cmd.extend(["-k", raw_k])

    # 仅组装开关（--isolate 默认已跳过读段纠错，避免重复/冲突）
    if bool(params.get("spades_only_assembler", False)):
        if mode_key == "isolate":
            warnings.append("--isolate 模式已默认仅执行组装，自动跳过多余的 --only-assembler 参数")
        else:
            cmd.append("--only-assembler")

    # 覆盖度截断（--meta / --metaplasmid / --metaviral / --rnaviral 模式不支持 --cov-cutoff）
    raw_cov = str(params.get("spades_cov_cutoff") or "").strip().lower()
    if raw_cov and raw_cov != "off":
        if mode_key in ("meta", "metaplasmid", "metaviral", "rnaviral"):
            warnings.append(f"SPAdes {mode_flag} 模式不支持 --cov-cutoff，已自动忽略")
        elif raw_cov == "auto":
            cmd.extend(["--cov-cutoff", "auto"])
        else:
            try:
                cov_num = float(raw_cov)
                if cov_num <= 0:
                    raise ValueError("coverage cutoff must be positive")
                cmd.extend(["--cov-cutoff", f"{cov_num:g}"])
            except ValueError as exc:
                raise ValueError(f"非法的 --cov-cutoff 数值: {raw_cov!r}") from exc

    # SPAdes v4.3.0 新增 --frugal 省内存模式
    if bool(params.get("spades_frugal", False)):
        if spades_version and compare_versions(spades_version, SPADES_FRUGAL_MIN_VERSION) < 0:
            warnings.append(
                f"检测到当前 SPAdes 版本为 v{spades_version}（低于 4.3.0），已跳过 --frugal；请在设置页升级 SPAdes"
            )
        else:
            cmd.append("--frugal")

    cmd.extend(["-o", out_dir_exec])
    return cmd, warnings


def _parse_spades_fasta_records(fasta_path: Path) -> List[Tuple[str, str, float]]:
    """解析 SPAdes 输出的 FASTA，提取 (header_id, sequence, cov)。"""
    records: List[Tuple[str, str, float]] = []
    if not fasta_path.is_file():
        return records
    cur_name = ""
    cur_cov = 0.0
    seq_parts: List[str] = []

    def _flush() -> None:
        if cur_name and seq_parts:
            records.append((cur_name, "".join(seq_parts).upper(), cur_cov))

    with open(fasta_path, "r", encoding="utf-8", errors="ignore") as fh:
        for raw_line in fh:
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith(">"):
                _flush()
                cur_name = line[1:].split()[0]
                m_cov = _SPADES_NODE_COV_RE.search(cur_name)
                cur_cov = float(m_cov.group(1)) if m_cov else 0.0
                seq_parts = []
            else:
                seq_parts.append(line)
        _flush()
    return records


def finalize_spades_outputs(
    *,
    spades_out_dir: Path,
    target_out_dir: Path,
    min_contig_len: int = 500,
    use_scaffolds: bool = True,
    spades_version: str = "",
    spades_mode: str = "isolate",
    spades_frugal: bool = False,
    duration_seconds: float = 0.0,
) -> Dict[str, Any]:
    """
    将 SPAdes 原始输出规范化为项目统一的产物与 assembly_manifest.json：
    - assembly.fasta (按 min_contig_len 过滤，header 附加 length/gc/depth)
    - assembly.scaffolds.fasta / assembly.contigs.fasta
    - assembly.gfa (由 assembly_graph_with_scaffolds.gfa 同步)
    - spades.log / params.txt
    """
    target_out_dir.mkdir(parents=True, exist_ok=True)
    scaffolds_src = spades_out_dir / "scaffolds.fasta"
    contigs_src = spades_out_dir / "contigs.fasta"

    if scaffolds_src.is_file() and scaffolds_src.stat().st_size > 0:
        shutil.copyfile(scaffolds_src, target_out_dir / "assembly.scaffolds.fasta")
    if contigs_src.is_file() and contigs_src.stat().st_size > 0:
        shutil.copyfile(contigs_src, target_out_dir / "assembly.contigs.fasta")

    gfa_src = spades_out_dir / "assembly_graph_with_scaffolds.gfa"
    if gfa_src.is_file() and gfa_src.stat().st_size > 0:
        shutil.copyfile(gfa_src, target_out_dir / "assembly.gfa")

    for aux_name in ("spades.log", "params.txt"):
        aux_src = spades_out_dir / aux_name
        if aux_src.is_file():
            shutil.copyfile(aux_src, target_out_dir / aux_name)

    primary_src = scaffolds_src if (use_scaffolds and scaffolds_src.is_file() and scaffolds_src.stat().st_size > 0) else contigs_src
    if not primary_src.is_file() or primary_src.stat().st_size == 0:
        primary_src = scaffolds_src if scaffolds_src.is_file() else contigs_src

    raw_records = _parse_spades_fasta_records(primary_src)
    min_len = max(1, int(min_contig_len or 500))
    kept = [rec for rec in raw_records if len(rec[1]) >= min_len]
    if not kept and raw_records:
        kept = raw_records
    kept.sort(key=lambda item: len(item[1]), reverse=True)

    assembly_fasta = target_out_dir / "assembly.fasta"
    contigs_meta: List[Dict[str, Any]] = []
    total_bp = 0
    weighted_gc = 0.0
    weighted_depth = 0.0

    with open(assembly_fasta, "w", encoding="utf-8") as fout:
        for idx, (cname, seq, cov) in enumerate(kept, 1):
            clen = len(seq)
            gc_pct = round((seq.count("G") + seq.count("C")) / float(max(1, clen)) * 100.0, 2)
            depth_val = round(cov, 1) if cov > 0 else 0.0
            depth_tag = f" depth={depth_val:.1f}x" if depth_val > 0 else ""
            fout.write(f">{cname} length={clen} gc={gc_pct:.2f}% circular=false{depth_tag}\n")
            for pos in range(0, clen, 80):
                fout.write(seq[pos : pos + 80] + "\n")

            total_bp += clen
            weighted_gc += gc_pct * clen
            weighted_depth += depth_val * clen
            contigs_meta.append({
                "id": idx,
                "name": cname,
                "length": clen,
                "gc": gc_pct,
                "depth": depth_val,
                "circular": False,
            })

    half = total_bp / 2.0
    acc = 0
    n50 = 0
    for c in contigs_meta:
        acc += int(c["length"])
        if acc >= half:
            n50 = int(c["length"])
            break

    avg_gc = round(weighted_gc / float(max(1, total_bp)), 2) if total_bp > 0 else 0.0
    avg_depth = round(weighted_depth / float(max(1, total_bp)), 1) if total_bp > 0 else 0.0
    max_len = int(contigs_meta[0]["length"]) if contigs_meta else 0

    manifest: Dict[str, Any] = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "engine": "SPAdes",
        "assembler_engine": "spades",
        "engine_version": spades_version,
        "spades_mode": spades_mode,
        "spades_frugal": bool(spades_frugal),
        "primary_source": primary_src.name if primary_src.is_file() else "",
        "min_contig_length": min_len,
        "total_contigs": len(contigs_meta),
        "total_length_bp": total_bp,
        "n50": n50,
        "max_contig_length": max_len,
        "gc_percent": avg_gc,
        "avg_depth": avg_depth,
        "is_circular": False,
        "circular_contigs": 0,
        "duration_seconds": round(float(duration_seconds), 2),
        "contigs": contigs_meta,
    }
    manifest_path = target_out_dir / "assembly_manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def _sync_wsl_spades_outputs(wsl_out_dir: str, local_staging_dir: Path) -> None:
    """将 WSL /tmp 中 SPAdes 产生的核心产物同步到宿主机暂存目录。"""
    local_staging_dir.mkdir(parents=True, exist_ok=True)
    distro = wsl_get_best_distro()
    dst_wsl = to_exec_path(local_staging_dir, use_wsl=True)
    wanted = (
        "scaffolds.fasta",
        "contigs.fasta",
        "assembly_graph_with_scaffolds.gfa",
        "spades.log",
        "params.txt",
    )
    for fname in wanted:
        src = f"{wsl_out_dir}/{fname}"
        dst = f"{dst_wsl}/{fname}"
        subprocess.run(
            ["wsl", "-d", distro, "cp", "-f", src, dst],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=60,
            creationflags=win_no_window_flags(),
        )


async def _maybe_run_fastp_qc(
    *,
    active_r1: str,
    active_r2: Optional[str],
    threads: int,
    params: Dict[str, Any],
    safe_work_dir: Path,
    on_progress: Optional[Callable[[float, str], None]],
    log_fn: Callable[[str], None],
) -> Tuple[str, Optional[str]]:
    """可选执行 Fastp 前置质控，不可用或失败时降级返回原始读段路径。"""
    if not bool(params.get("enable_qc", True)):
        return active_r1, active_r2
    try:
        from src.assembly.ngcs.qc.fastp_qc import FastpQCFilter

        if on_progress:
            on_progress(6.0, "测序数据质控与接头修剪 (Fastp)...")
        log_fn("[SPAdes] 启动 Fastp 前置质控...")
        qc_res = await asyncio.to_thread(
            FastpQCFilter(threads=threads, verbose=False).run,
            active_r1,
            active_r2 or "",
            str(safe_work_dir / "qc"),
            params.get("max_reads"),
        )
        if qc_res.status == "SUCCESS" and qc_res.clean_fq1:
            log_fn("[SPAdes] Fastp 前置质控完成。")
            return qc_res.clean_fq1, (qc_res.clean_fq2 if (active_r2 and qc_res.clean_fq2) else active_r2)
        log_fn("[SPAdes] Fastp 不可用或跳过，直接使用原始输入读段。")
    except Exception as exc:
        log_fn(f"[SPAdes] Fastp 前置质控异常（降级使用原始读段）: {exc}")
    return active_r1, active_r2


async def run_spades_assembly(
    *,
    runner: CommandRunner,
    active_r1: str,
    active_r2: Optional[str],
    active_lr: Optional[str],
    tech: str,
    sample_type: str,
    threads: int,
    params: Dict[str, Any],
    safe_work_dir: Path,
    out_dir: Path,
    on_progress: Optional[Callable[[float, str], None]] = None,
    on_log: Optional[Callable[[str], None]] = None,
    is_aborted_fn: Optional[Callable[[], bool]] = None,
) -> Tuple[bool, str, Dict[str, Any]]:
    """执行完整 SPAdes 拼接流程（可选 Fastp 质控 + SPAdes 运行 + 产物规范化）。"""
    t_start = time.time()
    mgr = get_spades_manager()

    def _log(msg: str) -> None:
        logger.info(msg)
        if on_log:
            on_log(msg)

    status = await asyncio.to_thread(mgr.get_status, probe_version=True)
    spades_cmd, is_wsl, source, exe_path = mgr.resolve_runner()

    # 运行前自愈：若托管 SPAdes 仅因宿主缺少新版 GLIBCXX/libstdc++ 不可用，自动在线补齐约 7 MB 独立运行库
    probe_reason = str(status.get("error") or status.get("hint") or "")
    if (
        spades_cmd
        and not status.get("ready")
        and source == "managed"
        and is_gcc_runtime_compat_error(probe_reason)
    ):
        _log(f"[SPAdes] {probe_reason}")
        _log("[SPAdes] 正在自动补齐独立 C++ 运行时库 (libstdc++/libgcc/libgomp, ~7 MB)...")
        if on_progress:
            on_progress(4.0, "正在自动补齐 SPAdes 独立 C++ 运行时库...")
        repair_res = await asyncio.to_thread(
            mgr.repair_managed_runtime_libs,
            progress_cb=lambda _p, m: _log(f"[SPAdes 运行库] {m}"),
        )
        if repair_res.get("success"):
            _log("[SPAdes] 独立 C++ 运行时库补齐完成，继续执行基因组拼接。")
            status = await asyncio.to_thread(mgr.get_status, probe_version=True)
            spades_cmd, is_wsl, source, exe_path = mgr.resolve_runner()
        else:
            repair_err = str(repair_res.get("error") or "未知错误")
            return (
                False,
                f"{probe_reason}；自动补齐运行库失败 ({repair_err})，请在「设置 → 软件更新」重试修复 SPAdes",
                {},
            )

    if not spades_cmd or not status.get("ready"):
        hint = status.get("hint") or status.get("error") or "未检测到可用的 SPAdes 引擎，请在「设置 → 软件更新」一键安装 SPAdes v4.3.0+"
        return False, hint, {}

    spades_version = str(status.get("version") or "")
    mode_key = _resolve_spades_mode(params, sample_type)

    _log(f"[SPAdes] 使用引擎: v{spades_version or 'unknown'} (来源: {source}, 路径: {exe_path})")
    run_r1, run_r2 = await _maybe_run_fastp_qc(
        active_r1=active_r1,
        active_r2=active_r2,
        threads=threads,
        params=params,
        safe_work_dir=safe_work_dir,
        on_progress=on_progress,
        log_fn=_log,
    )

    # 工作目录准备：WSL 下放在 /tmp 规避空格与 DrvFs 慢 I/O
    wsl_tmp_dir: Optional[str] = None
    if is_wsl:
        wsl_tmp_dir = await asyncio.to_thread(make_task_temp_dir, f"spades_{uuid.uuid4().hex[:6]}", use_wsl=True)
        out_dir_exec = f"{wsl_tmp_dir}/spades_out"
    else:
        local_spades_dir = safe_work_dir / "spades_raw"
        local_spades_dir.mkdir(parents=True, exist_ok=True)
        out_dir_exec = str(local_spades_dir)

    r1_exec = to_exec_path(run_r1, use_wsl=is_wsl)
    r2_exec = to_exec_path(run_r2, use_wsl=is_wsl) if run_r2 else None
    lr_exec = to_exec_path(active_lr, use_wsl=is_wsl) if active_lr else None

    try:
        cmd_list, cmd_warnings = build_spades_command(
            spades_cmd=spades_cmd,
            r1_exec=r1_exec,
            r2_exec=r2_exec,
            lr_exec=lr_exec,
            out_dir_exec=out_dir_exec,
            tech=tech,
            sample_type=sample_type,
            threads=threads,
            params=params,
            spades_version=spades_version,
        )
    except ValueError as exc:
        if wsl_tmp_dir:
            await asyncio.to_thread(remove_task_temp_dir, wsl_tmp_dir, use_wsl=True)
        return False, str(exc), {}

    for warn in cmd_warnings:
        _log(f"[SPAdes 提示] {warn}")

    tail_lines: List[str] = []
    local_max_prog = 10.0

    def _handle_output(line: str) -> None:
        nonlocal local_max_prog
        clean = line.strip()
        if not clean:
            return
        tail_lines.append(clean)
        if len(tail_lines) > 80:
            del tail_lines[: len(tail_lines) - 80]
        if on_log:
            on_log(clean)
        matched = match_spades_progress(clean)
        if matched and matched[0] > local_max_prog:
            local_max_prog = float(matched[0])
            if on_progress:
                on_progress(local_max_prog, matched[1])

    try:
        if on_progress:
            on_progress(10.0, f"启动 SPAdes v{spades_version or '4.3'} ({mode_key}) 拼接引擎...")
        rc = await runner.run_command(
            cmd_list,
            cwd=None if is_wsl else safe_work_dir,
            on_output=_handle_output,
            is_shell=False,
        )

        if is_aborted_fn and is_aborted_fn():
            return False, "任务已被用户中止", {}

        if rc != 0:
            err_msg = diagnose_spades_exit_code(rc, "\n".join(tail_lines))
            return False, err_msg, {}

        raw_staging = safe_work_dir / "spades_raw"
        if is_wsl and wsl_tmp_dir:
            if on_progress:
                on_progress(96.0, "正在同步 SPAdes 拼接产物...")
            await asyncio.to_thread(_sync_wsl_spades_outputs, out_dir_exec, raw_staging)

        min_contig_len = int(params.get("min_contig_length") or params.get("min_contig_len") or 500)
        use_scaffolds = bool(params.get("spades_use_scaffolds", True))
        duration_sec = time.time() - t_start

        manifest = await asyncio.to_thread(
            finalize_spades_outputs,
            spades_out_dir=raw_staging,
            target_out_dir=out_dir,
            min_contig_len=min_contig_len,
            use_scaffolds=use_scaffolds,
            spades_version=spades_version,
            spades_mode=mode_key,
            spades_frugal=bool(params.get("spades_frugal", False)),
            duration_seconds=duration_sec,
        )

        # 同步 fastp qc 目录（若存在）
        qc_dir = safe_work_dir / "qc"
        if qc_dir.exists():
            shutil.copytree(qc_dir, out_dir / "qc", dirs_exist_ok=True)

        if manifest.get("total_contigs", 0) <= 0:
            return False, "SPAdes 执行结束但未产出有效 Contig（请检查测序深度或输入数据质量）", {}

        stats = {
            "total_length": int(manifest["total_length_bp"]),
            "contigs": int(manifest["total_contigs"]),
            "n50": int(manifest["n50"]),
            "max_contig_length": int(manifest["max_contig_length"]),
            "gc_percent": float(manifest["gc_percent"]),
            "avg_depth": float(manifest["avg_depth"]),
            "is_circular": bool(manifest["is_circular"]),
            "duration_seconds": round(float(duration_sec), 2),
            "engine": "SPAdes",
            "engine_version": spades_version,
        }
        return True, "", stats
    finally:
        if wsl_tmp_dir:
            await asyncio.to_thread(remove_task_temp_dir, wsl_tmp_dir, use_wsl=True)
