# -*- coding: utf-8 -*-
"""
公共 CheckV 基因组完整性与宿主污染评估服务 (src.core.bio_services.checkv_service)

职责：
1. 统一探测本地 CheckV 数据库目录（含 hmm_db 子目录）；
2. 解析 quality_summary.tsv 为强类型 CheckVContigQuality 字典；
3. 提供带 SHA-256 磁盘缓存、CPU 留核保护与安全 WSL 子进程调度的 CheckV 执行接口；
4. 在 WSL / checkv / 数据库缺失时优雅降级返回 status="unavailable"，绝不阻塞上游管线。
"""
from __future__ import annotations

import csv
import hashlib
import logging
import os
import shlex
import shutil
import subprocess
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..bio_db_markers import DEFAULT_DATABASE_ROOT, resolve_db_dir
from ..bio_runtime.process_control import TaskCancelledError, run_cancellable_subprocess
from ..resource_guard import get_safe_cpu_budget
from ..wsl_runtime import to_wsl_path, wsl_get_best_distro, wsl_is_available

logger = logging.getLogger("core.bio_services.checkv")
_ORIG_SUBPROCESS_RUN = subprocess.run

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CHECKV_CACHE_DIR = REPO_ROOT / "results" / "cache" / "checkv"


def _safe_int(val: Any, default: int = 0) -> int:
    txt = str(val or "").strip()
    if not txt or txt.upper() == "NA":
        return default
    try:
        return int(float(txt))
    except (TypeError, ValueError):
        return default


def _safe_float(val: Any, default: Optional[float] = None) -> Optional[float]:
    txt = str(val or "").strip()
    if not txt or txt.upper() == "NA":
        return default
    try:
        return round(float(txt), 2)
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class CheckVContigQuality:
    """单条 Contig 的 CheckV 完整度与污染度评估记录。"""

    contig_id: str
    contig_length: int = 0
    provirus: str = "No"
    gene_count: int = 0
    viral_genes: int = 0
    host_genes: int = 0
    checkv_quality: str = "Not-determined"
    miuvig_quality: str = "Genome-fragment"
    completeness: Optional[float] = None
    completeness_method: str = ""
    contamination: float = 0.0
    kmer_freq: Optional[float] = None
    warnings: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class CheckVRunResult:
    """CheckV 运行汇总结果。"""

    status: str  # "ok" | "cached" | "unavailable" | "failed"
    available: bool
    summary_tsv: Optional[str] = None
    contigs: Dict[str, CheckVContigQuality] = field(default_factory=dict)
    primary: Optional[CheckVContigQuality] = None
    reason: str = ""
    elapsed_sec: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status,
            "available": self.available,
            "summary_tsv": self.summary_tsv,
            "contigs": {k: v.to_dict() for k, v in self.contigs.items()},
            "primary": self.primary.to_dict() if self.primary else None,
            "reason": self.reason,
            "elapsed_sec": self.elapsed_sec,
        }


def locate_checkv_db(db_root: Optional[Path] = None) -> Optional[Path]:
    """探测包含 hmm_db 的 CheckV 数据库目录，兼容 checkv_db 及其双层/版本子目录。"""
    candidates: List[Path] = []
    env_db = os.environ.get("CHECKV_DB", "").strip()
    if env_db:
        candidates.append(Path(env_db))

    if db_root is not None:
        base_root = Path(db_root)
        candidates.append(base_root / "checkv_db")
        candidates.append(base_root / "database" / "checkv_db")
    else:
        candidates.append(resolve_db_dir("checkv_db", db_root=DEFAULT_DATABASE_ROOT))
        for base_root in (DEFAULT_DATABASE_ROOT, REPO_ROOT / "database"):
            candidates.append(base_root / "checkv_db")
            candidates.append(base_root / "database" / "checkv_db")

    seen: set[str] = set()
    for cand in candidates:
        key = str(cand)
        if key in seen:
            continue
        seen.add(key)
        try:
            if not cand.is_dir():
                continue
            if (cand / "hmm_db").is_dir():
                return cand.resolve()
            for sub in sorted(cand.iterdir()):
                if sub.is_dir() and (sub / "hmm_db").is_dir():
                    return sub.resolve()
        except OSError:
            continue
    return None


def parse_checkv_quality_summary(tsv_path: Path) -> Dict[str, CheckVContigQuality]:
    """解析 CheckV 输出的 quality_summary.tsv 文件。"""
    p = Path(tsv_path)
    if not p.is_file():
        return {}
    out: Dict[str, CheckVContigQuality] = {}
    with open(p, "r", encoding="utf-8", errors="replace", newline="") as fh:
        reader = csv.DictReader(fh, delimiter="\t")
        for row in reader:
            cid = str(row.get("contig_id") or "").strip()
            if not cid:
                continue
            out[cid] = CheckVContigQuality(
                contig_id=cid,
                contig_length=_safe_int(row.get("contig_length"), 0),
                provirus=str(row.get("provirus") or "No").strip() or "No",
                gene_count=_safe_int(row.get("gene_count"), 0),
                viral_genes=_safe_int(row.get("viral_genes"), 0),
                host_genes=_safe_int(row.get("host_genes"), 0),
                checkv_quality=str(row.get("checkv_quality") or "Not-determined").strip() or "Not-determined",
                miuvig_quality=str(row.get("miuvig_quality") or "Genome-fragment").strip() or "Genome-fragment",
                completeness=_safe_float(row.get("completeness"), None),
                completeness_method=str(row.get("completeness_method") or "").strip(),
                contamination=_safe_float(row.get("contamination"), 0.0) or 0.0,
                kmer_freq=_safe_float(row.get("kmer_freq"), None),
                warnings=str(row.get("warnings") or "").strip(),
            )
    return out


def _pick_primary_contig(contigs: Dict[str, CheckVContigQuality]) -> Optional[CheckVContigQuality]:
    if not contigs:
        return None
    return max(
        contigs.values(),
        key=lambda item: (
            item.completeness if item.completeness is not None else -1.0,
            item.viral_genes,
            item.contig_length,
        ),
    )


def _compute_file_sha256_prefix(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()[:24]


def run_checkv_quality(
    input_fasta: Path,
    out_dir: Path,
    *,
    threads: int = 0,
    use_cache: bool = True,
    cache_dir: Optional[Path] = None,
    timeout_sec: int = 1800,
    cancel_event: Optional[threading.Event] = None,
) -> CheckVRunResult:
    """
    在 WSL 中执行 `checkv end_to_end` 并支持内容哈希缓存、优雅降级与 cancel_event 即时终止。
    """
    if cancel_event is not None and cancel_event.is_set():
        raise TaskCancelledError("CheckV 质量评估前任务已被取消")

    src_fa = Path(input_fasta).resolve()
    if not src_fa.is_file() or src_fa.stat().st_size == 0:
        return CheckVRunResult(status="unavailable", available=False, reason="输入 FASTA 不存在或为空")

    out_root = Path(out_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    out_summary = out_root / "quality_summary.tsv"

    sha_key = _compute_file_sha256_prefix(src_fa)
    eff_cache_root = Path(cache_dir) if cache_dir is not None else DEFAULT_CHECKV_CACHE_DIR
    cached_summary = eff_cache_root / sha_key / "quality_summary.tsv"
    if use_cache and cached_summary.is_file() and cached_summary.stat().st_size > 0:
        shutil.copyfile(cached_summary, out_summary)
        contigs = parse_checkv_quality_summary(out_summary)
        if contigs:
            return CheckVRunResult(
                status="cached",
                available=True,
                summary_tsv=str(out_summary),
                contigs=contigs,
                primary=_pick_primary_contig(contigs),
                reason="命中 CheckV 本地缓存结果",
            )

    db_dir = locate_checkv_db()
    if db_dir is None:
        return CheckVRunResult(
            status="unavailable",
            available=False,
            reason="未检测到可用的 CheckV 数据库（database/checkv_db 缺失 hmm_db），已跳过 CheckV 评估",
        )

    if not wsl_is_available():
        return CheckVRunResult(
            status="unavailable",
            available=False,
            reason="当前系统未检测到可用的 WSL 环境，已跳过 CheckV 评估",
        )

    distro = wsl_get_best_distro() or "Ubuntu"
    win_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        check_bin = subprocess.run(
            ["wsl", "-d", distro, "bash", "-lc", "which checkv"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            creationflags=win_flags,
        )
    except Exception as exc:
        logger.warning("探测 WSL checkv 可用性异常: %s", exc)
        return CheckVRunResult(
            status="unavailable",
            available=False,
            reason=f"探测 WSL checkv 异常: {exc}",
        )
    if check_bin.returncode != 0 or not check_bin.stdout.strip():
        return CheckVRunResult(
            status="unavailable",
            available=False,
            reason="WSL 环境中未安装 checkv CLI，已跳过 CheckV 评估",
        )

    n_threads = get_safe_cpu_budget(requested=threads, reserve_cores=2)
    stage = f"/tmp/checkv_stage_{os.getpid()}_{int(time.time())}"
    src_wsl = shlex.quote(to_wsl_path(str(src_fa)))
    dst_wsl = shlex.quote(to_wsl_path(str(out_root)))
    db_wsl = shlex.quote(to_wsl_path(str(db_dir)))

    # CheckV 内部以 shell=True 拼接 hmmsearch/prodigal-gv 命令且未加引号，
    # 通过无空格符号链接挂载数据库目录，避免 Windows 路径含空格时子任务全败。
    cmd = (
        f"set -e; trap 'rm -rf {stage}' EXIT; mkdir -p {stage}; "
        f"ln -s {db_wsl} {stage}/db; cp {src_wsl} {stage}/input.fna; "
        f"checkv end_to_end {stage}/input.fna {stage}/out -d {stage}/db -t {n_threads} --remove_tmp; "
        f"cp -r {stage}/out/. {dst_wsl}/"
    )

    t0 = time.perf_counter()
    if cancel_event is not None and cancel_event.is_set():
        raise TaskCancelledError("CheckV 质量评估已被用户取消")

    try:
        if cancel_event is not None and subprocess.run is _ORIG_SUBPROCESS_RUN:
            res = run_cancellable_subprocess(
                [],
                timeout=float(timeout_sec),
                cancel_event=cancel_event,
                is_wsl=True,
                wsl_distro=distro,
                wsl_bash_script=cmd,
                use_wsl_login_shell=True,
            )
        else:
            res = subprocess.run(
                ["wsl", "-d", distro, "bash", "-lc", cmd],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_sec,
                creationflags=win_flags,
            )
    except TaskCancelledError:
        raise
    except Exception as exc:
        logger.warning("WSL CheckV 运行异常: %s", exc)
        return CheckVRunResult(
            status="failed",
            available=False,
            reason=f"CheckV 执行异常: {exc}",
            elapsed_sec=round(time.perf_counter() - t0, 2),
        )

    elapsed = round(time.perf_counter() - t0, 2)
    if res.returncode != 0 or not out_summary.is_file():
        err_tail = (res.stderr or res.stdout or "").strip().splitlines()[-3:]
        return CheckVRunResult(
            status="failed",
            available=False,
            reason="CheckV 未生成有效 quality_summary.tsv"
            + (f": {' | '.join(err_tail)}" if err_tail else ""),
            elapsed_sec=elapsed,
        )

    contigs = parse_checkv_quality_summary(out_summary)
    if use_cache and contigs:
        try:
            cache_run_dir = eff_cache_root / sha_key
            cache_run_dir.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(out_summary, cache_run_dir / "quality_summary.tsv")
        except OSError as exc:
            logger.debug("写入 CheckV 缓存失败（不影响当前任务）: %s", exc)

    return CheckVRunResult(
        status="ok",
        available=True,
        summary_tsv=str(out_summary),
        contigs=contigs,
        primary=_pick_primary_contig(contigs),
        reason="CheckV 基因组质量与宿主污染评估完成",
        elapsed_sec=elapsed,
    )
