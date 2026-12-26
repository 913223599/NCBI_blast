# -*- coding: utf-8 -*-
"""
公开权威真实测序真值集横向基准评测脚本（NGCS vs SPAdes vs MEGAHIT）。

特性：
1. 固定 3 组公开权威真实数据（ENA 原始测序读段 + RefSeq/官方完整参考基因组）：
   - ecoli_k12_pe100: SRR447693 (HiSeq 2000 PE101, 85.6 Mbp, ~18.5x) + GCF_000005845.2
   - bpertussis_tohama_gc68: ERR11767288 (NovaSeq 6000 PE76, 242.4 Mbp, GC 67.7%) + GCF_000195715.1
   - zymo_mock_pe150: SRR33973432 (MiniSeq PE151, 148.0 Mbp, 8 菌合成群落) + ZymoBIOMICS.STD.refseq.v2.zip
2. 宿主机经 src/core/http_guard.py 与主机白名单执行单流 Range 分片断点续传 + MD5 校验；
   ZIP 解压经 src/utils/archive_guard.py。
3. 统一在 WSL 环境下执行 NGCS、SPAdes（scaffolds 与 contigs 同测）、MEGAHIT 并经 QUAST 输出报告。
4. 默认落盘至已被 .gitignore 忽略的 benchmarks/public_truth/，绝不向 Git 提交大文件。
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import http.client
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple
from urllib.error import URLError
from urllib.parse import urlparse

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.core.compat import win_no_window_flags
from src.core.http_guard import build_safe_request, safe_urlopen, validate_http_url
from src.core.wsl_runtime import to_wsl_path, wsl_get_best_distro, wsl_is_available
from src.utils.archive_guard import safe_extract_zip

ALLOWED_DOWNLOAD_HOSTS = frozenset({
    "ftp.sra.ebi.ac.uk",
    "ftp.ncbi.nlm.nih.gov",
    "s3.amazonaws.com",
})
_HTTP_FALLBACK_HOSTS = frozenset({"ftp.sra.ebi.ac.uk"})
_EUKARYOTE_MARKERS = ("saccharomyces", "cryptococcus")
_CONTENT_RANGE_TOTAL_RE = re.compile(r"bytes\s+\d+-\d+/(\d+)", re.IGNORECASE)


@dataclass(frozen=True)
class PublicTruthDataset:
    key: str
    label: str
    mode: str  # "isolate" | "metagenome"
    accession: str
    ref_accession: str
    r1_url: str
    r2_url: str
    ref_url: str
    ref_kind: str  # "gzip_fasta" | "zymo_zip"
    r1_md5: str = ""
    r2_md5: str = ""


PUBLIC_TRUTH_DATASETS: Dict[str, PublicTruthDataset] = {
    "ecoli_k12_pe100": PublicTruthDataset(
        key="ecoli_k12_pe100",
        label="E. coli K-12 MG1655 (HiSeq PE101, ~18.5x)",
        mode="isolate",
        accession="SRR447693",
        ref_accession="GCF_000005845.2",
        r1_url="http://ftp.sra.ebi.ac.uk/vol1/fastq/SRR447/SRR447693/SRR447693_1.fastq.gz",
        r2_url="http://ftp.sra.ebi.ac.uk/vol1/fastq/SRR447/SRR447693/SRR447693_2.fastq.gz",
        ref_url="https://ftp.ncbi.nlm.nih.gov/genomes/all/GCF/000/005/845/GCF_000005845.2_ASM584v2/GCF_000005845.2_ASM584v2_genomic.fna.gz",
        ref_kind="gzip_fasta",
        r1_md5="12a9dae608aa65ceeb9fe174387b32d8",
        r2_md5="9f7141091740ebd9ee7cfbdddbf37d9d",
    ),
    "bpertussis_tohama_gc68": PublicTruthDataset(
        key="bpertussis_tohama_gc68",
        label="B. pertussis Tohama I (NovaSeq PE76, GC 67.7%)",
        mode="isolate",
        accession="ERR11767288",
        ref_accession="GCF_000195715.1",
        r1_url="http://ftp.sra.ebi.ac.uk/vol1/fastq/ERR117/088/ERR11767288/ERR11767288_1.fastq.gz",
        r2_url="http://ftp.sra.ebi.ac.uk/vol1/fastq/ERR117/088/ERR11767288/ERR11767288_2.fastq.gz",
        ref_url="https://ftp.ncbi.nlm.nih.gov/genomes/all/GCF/000/195/715/GCF_000195715.1_ASM19571v1/GCF_000195715.1_ASM19571v1_genomic.fna.gz",
        ref_kind="gzip_fasta",
        r1_md5="f40d95523c1f7b2873f28673a239626d",
        r2_md5="e1dca64e418c238787cd720e55b1fcc3",
    ),
    "zymo_mock_pe150": PublicTruthDataset(
        key="zymo_mock_pe150",
        label="ZymoBIOMICS Mock Community (MiniSeq PE151)",
        mode="metagenome",
        accession="SRR33973432",
        ref_accession="ZymoBIOMICS.STD.refseq.v2",
        r1_url="http://ftp.sra.ebi.ac.uk/vol1/fastq/SRR339/032/SRR33973432/SRR33973432_1.fastq.gz",
        r2_url="http://ftp.sra.ebi.ac.uk/vol1/fastq/SRR339/032/SRR33973432/SRR33973432_2.fastq.gz",
        ref_url="https://s3.amazonaws.com/zymo-files/BioPool/ZymoBIOMICS.STD.refseq.v2.zip",
        ref_kind="zymo_zip",
        r1_md5="0954e8106a55a4575239cf9481695264",
        r2_md5="983021ed8adee81e00422f994f6c7b03",
    ),
}


def validate_download_url(url: str) -> str:
    """校验下载链接协议与权威主机白名单；仅 ENA 允许 HTTPS/HTTP 切换。"""
    cleaned = validate_http_url(url, allowed_schemes=("http", "https"))
    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_DOWNLOAD_HOSTS:
        raise ValueError(f"下载主机不在白名单 {sorted(ALLOWED_DOWNLOAD_HOSTS)} 内: {host!r}")
    if parsed.scheme.lower() != "https" and host not in _HTTP_FALLBACK_HOSTS:
        raise ValueError(f"主机 {host!r} 仅允许 HTTPS 协议: {url}")
    return cleaned


def _wsl_prefix() -> List[str]:
    if os.name == "nt":
        if not wsl_is_available():
            raise RuntimeError("Windows 环境未检测到可用 WSL，无法运行对比评测")
        return ["wsl", "-d", wsl_get_best_distro()]
    return []


def _fmt_path(path: Path) -> str:
    return to_wsl_path(str(path.resolve())) if os.name == "nt" else str(path.resolve())


def _compute_md5(path: Path) -> str:
    hasher = hashlib.md5()
    with path.open("rb") as fh:
        while True:
            buf = fh.read(1048576)
            if not buf:
                break
            hasher.update(buf)
    return hasher.hexdigest().lower()


def _verify_file_integrity(path: Path, *, expected_size: int = -1, expected_md5: str = "") -> Tuple[bool, str]:
    if not path.is_file():
        return False, "file_missing"
    actual_size = path.stat().st_size
    if actual_size <= 0:
        return False, "file_empty"
    if expected_size > 0 and actual_size != expected_size:
        return False, f"size_mismatch(expected={expected_size},actual={actual_size})"
    target_name = path.name[:-5] if path.name.endswith(".part") else path.name
    if target_name.endswith(".gz"):
        with path.open("rb") as fh:
            if fh.read(2) != b"\x1f\x8b":
                return False, "invalid_gzip_magic"
    if expected_md5:
        actual_md5 = _compute_md5(path)
        if actual_md5 != expected_md5.lower():
            return False, f"md5_mismatch(expected={expected_md5.lower()},actual={actual_md5})"
    return True, "ok"


def _probe_remote_range(url: str, *, timeout: int) -> Tuple[int, bool]:
    """用 Range: bytes=0-0 探测远端总字节数及是否支持 206 Partial Content。"""
    safe_url = validate_download_url(url)
    req = build_safe_request(
        safe_url,
        headers={"User-Agent": "curl/8.0", "Range": "bytes=0-0"},
        allowed_schemes=("http", "https"),
    )
    with safe_urlopen(req, timeout=timeout, allowed_schemes=("http", "https")) as resp:
        status = getattr(resp, "status", 200)
        headers = getattr(resp, "headers", None)
        content_range = headers.get("Content-Range", "") if headers is not None else ""
        content_len = headers.get("Content-Length", "") if headers is not None else ""
        if status == 206 and content_range:
            m = _CONTENT_RANGE_TOTAL_RE.search(content_range)
            if m:
                return int(m.group(1)), True
        if str(content_len).isdigit():
            return int(content_len), False
    return -1, False


def _fetch_range_chunk(url: str, start: int, end: int, *, timeout: int) -> bytes:
    safe_url = validate_download_url(url)
    req = build_safe_request(
        safe_url,
        headers={"User-Agent": "curl/8.0", "Range": f"bytes={start}-{end}"},
        allowed_schemes=("http", "https"),
    )
    expected = end - start + 1
    with safe_urlopen(req, timeout=timeout, allowed_schemes=("http", "https")) as resp:
        status = getattr(resp, "status", 200)
        if status != 206:
            raise RuntimeError(f"远端未返回 206 Partial Content (status={status})")
        data = resp.read()
    if len(data) != expected:
        raise RuntimeError(f"分片长度不匹配: range={start}-{end}, expected={expected}, actual={len(data)}")
    return data


def _download_single_stream(url: str, tmp_path: Path, *, expected_size: int, timeout: int) -> None:
    safe_url = validate_download_url(url)
    req = build_safe_request(
        safe_url,
        headers={"User-Agent": "curl/8.0"},
        allowed_schemes=("http", "https"),
    )
    with safe_urlopen(req, timeout=timeout, allowed_schemes=("http", "https")) as resp, tmp_path.open("wb") as fh:
        while True:
            buf = resp.read(262144)
            if not buf:
                break
            fh.write(buf)
    if expected_size > 0 and tmp_path.stat().st_size != expected_size:
        raise RuntimeError(f"单流下载长度不匹配: expected={expected_size}, actual={tmp_path.stat().st_size}")


def _download_file(
    url: str,
    dest: Path,
    *,
    expected_md5: str = "",
    chunk_bytes: int = 262144,
    timeout: int = 90,
    max_retries: int = 6,
) -> Path:
    validate_download_url(url)
    if dest.is_file() and dest.stat().st_size > 1024:
        ok, reason = _verify_file_integrity(dest, expected_md5=expected_md5)
        if ok:
            print(f"  [CACHE] 已存在 {dest.name} ({dest.stat().st_size / 1048576:.1f} MB)", flush=True)
            return dest
        print(f"  [WARN] 缓存文件校验失败 ({dest.name}: {reason})，将重新下载", file=sys.stderr, flush=True)
        dest.unlink()

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest.with_name(f"{dest.name}.part")

    total_size = -1
    supports_range = False
    probe_err: Optional[Exception] = None
    for attempt in range(1, max_retries + 1):
        try:
            total_size, supports_range = _probe_remote_range(url, timeout=min(timeout, 45))
            probe_err = None
            break
        except (URLError, http.client.HTTPException, ssl.SSLError, TimeoutError, OSError, RuntimeError) as exc:
            probe_err = exc
            print(f"  [PROBE {attempt}/{max_retries}] {dest.name} 失败: {exc}", file=sys.stderr, flush=True)
            if attempt < max_retries:
                time.sleep(min(10, 2 * attempt))
    if probe_err is not None:
        raise RuntimeError(f"探测远端失败 ({dest.name}): {probe_err}")

    if supports_range and total_size > 0:
        if tmp_path.is_file() and tmp_path.stat().st_size > total_size:
            tmp_path.unlink()
        offset = tmp_path.stat().st_size if tmp_path.is_file() else 0
        if offset > 0:
            print(
                f"  [RESUME] {dest.name} 从 {offset / 1048576:.2f}/{total_size / 1048576:.2f} MB 续传",
                flush=True,
            )
        else:
            print(f"  [DOWN] {url} -> {dest.name} ({total_size / 1048576:.2f} MB, Range 断点续传)", flush=True)

        t_start = time.perf_counter()
        bytes_this_run = 0
        last_report = offset
        with tmp_path.open("ab") as fh:
            while offset < total_size:
                end = min(total_size - 1, offset + chunk_bytes - 1)
                chunk_err: Optional[Exception] = None
                chunk_data: Optional[bytes] = None
                for attempt in range(1, max_retries + 1):
                    try:
                        chunk_data = _fetch_range_chunk(url, offset, end, timeout=timeout)
                        chunk_err = None
                        break
                    except (URLError, http.client.HTTPException, ssl.SSLError, TimeoutError, OSError, RuntimeError) as exc:
                        chunk_err = exc
                        print(
                            f"  [RETRY {attempt}/{max_retries}] {dest.name} [{offset}-{end}] 失败: {exc}",
                            file=sys.stderr,
                            flush=True,
                        )
                        if attempt < max_retries:
                            time.sleep(min(10, 2 * attempt))
                if chunk_err is not None or chunk_data is None:
                    raise RuntimeError(f"分片下载失败 ({dest.name} [{offset}-{end}]): {chunk_err}")
                fh.write(chunk_data)
                fh.flush()
                offset += len(chunk_data)
                bytes_this_run += len(chunk_data)
                if offset - last_report >= 5 * 1048576 or offset >= total_size:
                    dt = max(0.01, time.perf_counter() - t_start)
                    speed_kbs = bytes_this_run / 1024.0 / dt
                    pct = offset * 100.0 / total_size
                    print(
                        f"  [PROG] {dest.name}: {offset / 1048576:.2f}/{total_size / 1048576:.2f} MB "
                        f"({pct:.1f}%) | {speed_kbs:.1f} KB/s",
                        flush=True,
                    )
                    last_report = offset
    else:
        stream_err: Optional[Exception] = None
        for attempt in range(1, max_retries + 1):
            try:
                print(f"  [DOWN {attempt}/{max_retries}] {url} -> {dest.name} (单流)", flush=True)
                _download_single_stream(url, tmp_path, expected_size=total_size, timeout=max(timeout, 300))
                stream_err = None
                break
            except (URLError, http.client.HTTPException, ssl.SSLError, TimeoutError, OSError, RuntimeError) as exc:
                stream_err = exc
                if tmp_path.exists():
                    tmp_path.unlink()
                print(f"  [RETRY {attempt}/{max_retries}] {dest.name} 单流失败: {exc}", file=sys.stderr, flush=True)
                if attempt < max_retries:
                    time.sleep(min(10, 2 * attempt))
        if stream_err is not None:
            raise RuntimeError(f"单流下载失败 ({dest.name}): {stream_err}")

    ok, reason = _verify_file_integrity(tmp_path, expected_size=total_size, expected_md5=expected_md5)
    if not ok:
        if tmp_path.exists():
            tmp_path.unlink()
        raise RuntimeError(f"下载完整性校验失败 ({dest.name}): {reason}")
    os.replace(tmp_path, dest)
    print(f"  [OK] {dest.name} ({dest.stat().st_size / 1048576:.2f} MB, 校验通过)", flush=True)
    return dest


def extract_zymo_reference_zip(
    zip_path: Path,
    ref_out: Path,
    work_extract_dir: Path,
) -> Tuple[List[str], List[str]]:
    """安全解压 ZymoBIOMICS 参考归档，分离细菌主参考与真核酵母文件，返回 (included, excluded_eukaryotes)。"""
    if work_extract_dir.exists():
        shutil.rmtree(work_extract_dir)
    safe_extract_zip(zip_path, work_extract_dir)

    candidates: List[Path] = []
    for p in sorted(work_extract_dir.rglob("*")):
        if not p.is_file():
            continue
        if "__MACOSX" in p.parts or p.name.startswith("."):
            continue
        if p.suffix.lower() in {".fasta", ".fa", ".fna"}:
            candidates.append(p)
    if not candidates:
        raise RuntimeError(f"未在 Zymo 参考归档中找到 FASTA 文件: {zip_path}")

    genome_cands = [p for p in candidates if any(part.lower() == "genomes" for part in p.parts)]
    pool = genome_cands if genome_cands else candidates

    bacterial: List[Path] = []
    eukaryotic: List[Path] = []
    for p in pool:
        if any(marker in p.name.lower() for marker in _EUKARYOTE_MARKERS):
            eukaryotic.append(p)
        else:
            bacterial.append(p)

    selected = bacterial if bacterial else pool
    excluded = [p.name for p in eukaryotic] if bacterial else []

    merged_names: List[str] = []
    ref_out.parent.mkdir(parents=True, exist_ok=True)
    with ref_out.open("w", encoding="utf-8") as fout:
        for fa in selected:
            stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", fa.stem)
            merged_names.append(fa.name)
            with fa.open("r", encoding="utf-8", errors="ignore") as fin:
                for line in fin:
                    if line.startswith(">"):
                        raw_hdr = line[1:].strip().split()[0]
                        fout.write(f">{stem}__{raw_hdr}\n")
                    else:
                        fout.write(line)
    return merged_names, excluded


def _decompress_gzip_fasta(gz_path: Path, out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(gz_path, "rt", encoding="utf-8", errors="replace") as fin, out_path.open("w", encoding="utf-8") as fout:
        shutil.copyfileobj(fin, fout)


def prepare_dataset(ds: PublicTruthDataset, data_dir: Path) -> Dict[str, Path]:
    ds_dir = data_dir / ds.key
    ds_dir.mkdir(parents=True, exist_ok=True)
    r1_dest = ds_dir / f"{ds.accession}_1.fastq.gz"
    r2_dest = ds_dir / f"{ds.accession}_2.fastq.gz"
    ref_fa = ds_dir / "reference.fasta"
    ref_meta = ds_dir / "reference_meta.json"
    ref_raw_dest = ds_dir / (f"{ds.ref_accession}.fna.gz" if ds.ref_kind == "gzip_fasta" else f"{ds.ref_accession}.zip")

    need_ref = not (ref_fa.is_file() and ref_fa.stat().st_size > 1024 and ref_meta.is_file())
    if need_ref:
        ref_raw = _download_file(ds.ref_url, ref_raw_dest)
        if ds.ref_kind == "gzip_fasta":
            _decompress_gzip_fasta(ref_raw, ref_fa)
            ref_meta.write_text(
                json.dumps(
                    {"source": ds.ref_url, "kind": ds.ref_kind, "files": [ref_raw.name], "excluded_eukaryotes": []},
                    indent=2,
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
        elif ds.ref_kind == "zymo_zip":
            extract_dir = ds_dir / "_ref_extracted"
            merged, excluded_euk = extract_zymo_reference_zip(ref_raw, ref_fa, extract_dir)
            ref_meta.write_text(
                json.dumps(
                    {
                        "source": ds.ref_url,
                        "kind": ds.ref_kind,
                        "files": merged,
                        "excluded_eukaryotes": excluded_euk,
                        "exclusion_reason": "仅以 8 株原核细菌作为主要 QUAST 参考，排除真核酵母以免混入大基因组低覆盖偏差" if excluded_euk else "",
                    },
                    indent=2,
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
        else:
            raise ValueError(f"未知参考格式: {ds.ref_kind}")

    r1 = _download_file(ds.r1_url, r1_dest, expected_md5=ds.r1_md5)
    r2 = _download_file(ds.r2_url, r2_dest, expected_md5=ds.r2_md5)
    return {"dir": ds_dir, "r1": r1, "r2": r2, "ref": ref_fa}


def parse_quast_report_tsv(report_path: Path) -> Dict[str, object]:
    """解析 QUAST report.tsv 为结构化指标字典。"""
    if not report_path.is_file():
        return {}
    raw_map: Dict[str, str] = {}
    for line in report_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) >= 2:
            raw_map[parts[0].strip()] = parts[1].strip()

    def _to_num(key: str, *, as_int: bool = False) -> Optional[float | int]:
        val = raw_map.get(key)
        if val is None or val in ("-", ""):
            return None
        try:
            num = float(val)
            return int(round(num)) if as_int else num
        except ValueError:
            return None

    return {
        "contigs_ge500": _to_num("# contigs", as_int=True),
        "largest_contig": _to_num("Largest contig", as_int=True),
        "total_length": _to_num("Total length", as_int=True),
        "n50": _to_num("N50", as_int=True),
        "nga50": _to_num("NGA50", as_int=True),
        "genome_fraction_pct": _to_num("Genome fraction (%)"),
        "duplication_ratio": _to_num("Duplication ratio"),
        "misassemblies": _to_num("# misassemblies", as_int=True),
        "local_misassemblies": _to_num("# local misassemblies", as_int=True),
        "mismatches_per_100kb": _to_num("# mismatches per 100 kbp"),
        "indels_per_100kb": _to_num("# indels per 100 kbp"),
        "ns_per_100kb": _to_num("# N's per 100 kbp"),
    }


def _count_fasta_stats(fasta_path: Path) -> Dict[str, int]:
    if not fasta_path.is_file():
        return {"contigs": 0, "total_bp": 0, "circular_contigs": 0}
    contigs = 0
    total_bp = 0
    circular = 0
    with fasta_path.open("r", encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            if line.startswith(">"):
                contigs += 1
                if "circular=true" in line.lower():
                    circular += 1
            else:
                total_bp += len(line.strip())
    return {"contigs": contigs, "total_bp": total_bp, "circular_contigs": circular}


def _parse_time_v_rss_mb(stderr_text: str) -> float:
    m = re.search(r"Maximum resident set size \(kbytes\):\s*(\d+)", stderr_text)
    if not m:
        return 0.0
    return round(int(m.group(1)) / 1024.0, 1)


def _clean_wsl_text(text: str) -> str:
    return (text or "").replace("\x00", "")


def _run_wsl_timed(cmd_args: Sequence[str], *, timeout: int, log_file: Path) -> Tuple[int, float, float]:
    t0 = time.perf_counter()
    full_cmd = [*_wsl_prefix(), "/usr/bin/time", "-v", *cmd_args]
    try:
        res = subprocess.run(
            full_cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=win_no_window_flags(),
        )
        elapsed = round(time.perf_counter() - t0, 2)
        out_s = _clean_wsl_text(res.stdout)
        err_s = _clean_wsl_text(res.stderr)
        combined = f"--- STDOUT ---\n{out_s}\n--- STDERR ---\n{err_s}\n"
        log_file.parent.mkdir(parents=True, exist_ok=True)
        log_file.write_text(combined, encoding="utf-8")
        rss_mb = _parse_time_v_rss_mb(err_s)
        return res.returncode, elapsed, rss_mb
    except subprocess.TimeoutExpired:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        log_file.write_text(f"TIMEOUT after {timeout}s\n", encoding="utf-8")
        return -9, round(time.perf_counter() - t0, 2), 0.0


def _stage_wsl_inputs(ds: PublicTruthDataset, paths: Dict[str, Path]) -> Tuple[str, str, str, str]:
    """在 WSL 原生 ext4 /tmp 下建立无空格软链接目录，规避 DrvFS FIFO 与 SPAdes 空格路径异常。"""
    wsl_root = f"/tmp/ngcs_pub_bench/{ds.key}"
    in_dir = f"{wsl_root}/inputs"
    r1_link = f"{in_dir}/r1.fastq.gz"
    r2_link = f"{in_dir}/r2.fastq.gz"
    ref_link = f"{in_dir}/reference.fasta"
    prefix = _wsl_prefix()
    cmds = [
        [*prefix, "mkdir", "-p", in_dir],
        [*prefix, "ln", "-sf", _fmt_path(paths["r1"]), r1_link],
        [*prefix, "ln", "-sf", _fmt_path(paths["r2"]), r2_link],
        [*prefix, "ln", "-sf", _fmt_path(paths["ref"]), ref_link],
    ]
    for cmd in cmds:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            creationflags=win_no_window_flags(),
        )
        if res.returncode != 0:
            raise RuntimeError(f"准备 WSL 无空格工作区失败 ({cmd}): {_clean_wsl_text(res.stderr)}")
    return wsl_root, r1_link, r2_link, ref_link


def _wsl_copy_if_exists(wsl_src: str, local_dst: Path) -> bool:
    local_dst.parent.mkdir(parents=True, exist_ok=True)
    prefix = _wsl_prefix()
    chk = subprocess.run(
        [*prefix, "test", "-s", wsl_src],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        creationflags=win_no_window_flags(),
    )
    if chk.returncode != 0:
        return False
    res = subprocess.run(
        [*prefix, "cp", "-f", wsl_src, _fmt_path(local_dst)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        creationflags=win_no_window_flags(),
    )
    return res.returncode == 0


def _wsl_rm_rf(wsl_path: str) -> None:
    if not wsl_path.startswith("/tmp/ngcs_pub_bench/"):
        raise ValueError(f"拒绝清理非临时基准目录: {wsl_path}")
    subprocess.run(
        [*_wsl_prefix(), "rm", "-rf", wsl_path],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        creationflags=win_no_window_flags(),
    )


def _run_quast(
    ref_w: str,
    fasta_w: str,
    wsl_quast_dir: str,
    local_quast_dir: Path,
    *,
    threads: int,
    log_file: Path,
) -> Tuple[int, float, Dict[str, object]]:
    q_cmd = [
        "quast.py",
        "-t", str(max(1, min(8, threads))),
        "--min-contig", "500",
        "--no-plots",
        "--no-html",
        "--no-icarus",
        "-r", ref_w,
        "-o", wsl_quast_dir,
        fasta_w,
    ]
    q_rc, q_s, _ = _run_wsl_timed(q_cmd, timeout=300, log_file=log_file)
    if q_rc == 0:
        _wsl_copy_if_exists(f"{wsl_quast_dir}/report.tsv", local_quast_dir / "report.tsv")
        _wsl_copy_if_exists(f"{wsl_quast_dir}/transposed_report.tsv", local_quast_dir / "transposed_report.tsv")
    metrics = parse_quast_report_tsv(local_quast_dir / "report.tsv") if q_rc == 0 else {}
    return q_rc, q_s, metrics


def _run_engine_and_quast(
    ds: PublicTruthDataset,
    engine: str,
    paths: Dict[str, Path],
    *,
    threads: int,
    timeout: int,
    force_rerun: bool,
) -> List[Dict[str, object]]:
    run_dir = paths["dir"] / f"run_{engine}"
    quast_dir = run_dir / "quast"
    report_tsv = quast_dir / "report.tsv"
    meta_json = run_dir / "bench_meta.json"

    if not force_rerun and meta_json.is_file() and report_tsv.is_file():
        print(f"  [SKIP] {ds.key}/{engine} 复用已有评测结果", flush=True)
        cached = json.loads(meta_json.read_text(encoding="utf-8"))
        return cached if isinstance(cached, list) else [cached]

    if run_dir.exists():
        shutil.rmtree(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)

    wsl_root, r1_w, r2_w, ref_w = _stage_wsl_inputs(ds, paths)
    wsl_run = f"{wsl_root}/run_{engine}"
    _wsl_rm_rf(wsl_run)
    subprocess.run(
        [*_wsl_prefix(), "mkdir", "-p", wsl_run],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        creationflags=win_no_window_flags(),
    )

    extra_artifacts: List[Tuple[str, Path]] = []
    if engine in ("ngcs", "ngcs_meta_cons"):
        ngcs_bin = PROJECT_ROOT / "tools" / "runtime" / "ngcs" / "ngcs_cxx_engine"
        if not ngcs_bin.is_file():
            raise FileNotFoundError(f"未找到 NGCS C++20 引擎: {ngcs_bin}，请先运行 build_ngcs_native.py")
        wsl_fasta = f"{wsl_run}/assembly.fasta"
        fasta_out = run_dir / "assembly.fasta"
        wsl_manifest = f"{wsl_run}/cxx_manifest.json"
        wsl_repeat = f"{wsl_run}/repeat_resolvability.json"
        wsl_gfa = f"{wsl_run}/assembly.gfa"
        cmd = [
            _fmt_path(ngcs_bin),
            r1_w,
            r2_w,
            wsl_fasta,
            str(threads),
            "0",
            "21,31,55,77,99,119",
            ds.mode,
            wsl_manifest,
            wsl_repeat,
            wsl_gfa,
        ]
        extra_artifacts.append((wsl_manifest, run_dir / "cxx_manifest.json"))
        extra_artifacts.append((wsl_repeat, run_dir / "repeat_resolvability.json"))
        if engine == "ngcs_meta_cons":
            wsl_sv_gfa = f"{wsl_run}/strain_variants.gfa"
            cmd.extend(["--meta-consensus", "--strain-variants-gfa", wsl_sv_gfa])
            extra_artifacts.append((wsl_sv_gfa, run_dir / "strain_variants.gfa"))
    elif engine == "spades":
        wsl_fasta = f"{wsl_run}/scaffolds.fasta"
        fasta_out = run_dir / "scaffolds.fasta"
        cmd = ["spades.py", "-1", r1_w, "-2", r2_w, "-o", wsl_run, "-t", str(threads), "-m", "32"]
        cmd.append("--meta" if ds.mode == "metagenome" else "--isolate")
    elif engine == "megahit":
        wsl_mh = f"{wsl_run}/mh"
        wsl_fasta = f"{wsl_mh}/final.contigs.fa"
        fasta_out = run_dir / "final.contigs.fa"
        cmd = ["megahit", "-1", r1_w, "-2", r2_w, "-o", wsl_mh, "-t", str(threads), "--min-contig-len", "500"]
    else:
        raise ValueError(f"未知评测引擎: {engine}")

    try:
        print(f"  [RUN] {ds.key} / {engine} (threads={threads}, timeout={timeout}s)...", flush=True)
        rc, wall_s, rss_mb = _run_wsl_timed(cmd, timeout=timeout, log_file=run_dir / "engine.log")
        copied_ok = rc == 0 and _wsl_copy_if_exists(wsl_fasta, fasta_out)
        if not copied_ok or not fasta_out.is_file() or fasta_out.stat().st_size == 0:
            status = "TIMEOUT" if rc == -9 else f"FAILED(rc={rc})"
            print(f"  [WARN] {ds.key}/{engine} {status} ({wall_s}s)", flush=True)
            failed_row: Dict[str, object] = {
                "dataset": ds.key,
                "engine": engine,
                "status": status,
                "wall_s": wall_s,
                "max_rss_mb": rss_mb,
                "quast": {},
            }
            meta_json.write_text(json.dumps([failed_row], indent=2, ensure_ascii=False), encoding="utf-8")
            return [failed_row]

        for wsl_src, local_dst in extra_artifacts:
            _wsl_copy_if_exists(wsl_src, local_dst)

        fa_stats = _count_fasta_stats(fasta_out)
        q_rc, q_s, quast_metrics = _run_quast(
            ref_w,
            wsl_fasta,
            f"{wsl_run}/quast",
            quast_dir,
            threads=threads,
            log_file=run_dir / "quast.log",
        )
        rows: List[Dict[str, object]] = [{
            "dataset": ds.key,
            "label": ds.label,
            "mode": ds.mode,
            "engine": engine,
            "status": "OK" if q_rc == 0 else f"QUAST_FAILED(rc={q_rc})",
            "wall_s": wall_s,
            "quast_s": q_s,
            "max_rss_mb": rss_mb,
            "fasta_stats": fa_stats,
            "quast": quast_metrics,
        }]
        print(
            f"  [DONE] {ds.key}/{engine}: {wall_s}s | RSS={rss_mb}MB | "
            f"N50={quast_metrics.get('n50')} | GF={quast_metrics.get('genome_fraction_pct')}% | "
            f"Mis={quast_metrics.get('misassemblies')}",
            flush=True,
        )

        if engine == "spades":
            wsl_spades_contigs = f"{wsl_run}/contigs.fasta"
            local_spades_contigs = run_dir / "contigs.fasta"
            if _wsl_copy_if_exists(wsl_spades_contigs, local_spades_contigs):
                c_stats = _count_fasta_stats(local_spades_contigs)
                cq_rc, cq_s, cq_metrics = _run_quast(
                    ref_w,
                    wsl_spades_contigs,
                    f"{wsl_run}/quast_contigs",
                    run_dir / "quast_contigs",
                    threads=threads,
                    log_file=run_dir / "quast_contigs.log",
                )
                rows.append({
                    "dataset": ds.key,
                    "label": ds.label,
                    "mode": ds.mode,
                    "engine": "spades_contigs",
                    "status": "OK" if cq_rc == 0 else f"QUAST_FAILED(rc={cq_rc})",
                    "wall_s": wall_s,
                    "quast_s": cq_s,
                    "max_rss_mb": rss_mb,
                    "fasta_stats": c_stats,
                    "quast": cq_metrics,
                })
                print(
                    f"  [DONE] {ds.key}/spades_contigs: (复用运行) | "
                    f"N50={cq_metrics.get('n50')} | GF={cq_metrics.get('genome_fraction_pct')}% | "
                    f"Mis={cq_metrics.get('misassemblies')}",
                    flush=True,
                )

        meta_json.write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")
        return rows
    finally:
        _wsl_rm_rf(wsl_run)


def render_markdown_summary(rows: Sequence[Dict[str, object]]) -> str:
    lines = [
        "| 数据集 | 引擎 | 状态 | 耗时 (s) | 峰值 RSS (MB) | Contigs (>=500) | Total bp | N50 | NGA50 | GF (%) | Dup | Mis | MM/100kb | Indel/100kb | 环状数 |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        raw_q = r.get("quast")
        q: Dict[str, object] = raw_q if isinstance(raw_q, dict) else {}
        raw_fs = r.get("fasta_stats")
        fs: Dict[str, object] = raw_fs if isinstance(raw_fs, dict) else {}
        lines.append(
            f"| {r.get('dataset')} | {r.get('engine')} | {r.get('status')} | {r.get('wall_s')} | "
            f"{r.get('max_rss_mb')} | {q.get('contigs_ge500', '-')} | {q.get('total_length', '-')} | "
            f"{q.get('n50', '-')} | {q.get('nga50', '-')} | {q.get('genome_fraction_pct', '-')} | "
            f"{q.get('duplication_ratio', '-')} | {q.get('misassemblies', '-')} | "
            f"{q.get('mismatches_per_100kb', '-')} | {q.get('indels_per_100kb', '-')} | "
            f"{fs.get('circular_contigs', '-')} |"
        )
    return "\n".join(lines) + "\n"


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="公开权威真实真值集横向基准评测 (NGCS vs SPAdes vs MEGAHIT)")
    parser.add_argument("--data-dir", default=str(PROJECT_ROOT / "benchmarks" / "public_truth"))
    parser.add_argument("--datasets", default=",".join(PUBLIC_TRUTH_DATASETS.keys()))
    parser.add_argument("--engines", default="ngcs,spades,megahit")
    parser.add_argument("--threads", type=int, default=12)
    parser.add_argument("--timeout", type=int, default=900)
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--run", action="store_true")
    parser.add_argument("--force-rerun", action="store_true")
    parser.add_argument("--out-json", default="")
    parser.add_argument("--out-md", default="")
    args = parser.parse_args(argv)

    data_dir = Path(args.data_dir)
    selected_keys = [k.strip() for k in args.datasets.split(",") if k.strip()]
    for k in selected_keys:
        if k not in PUBLIC_TRUTH_DATASETS:
            raise ValueError(f"未知数据集: {k!r}，可选: {list(PUBLIC_TRUTH_DATASETS)}")
    engines = [e.strip() for e in args.engines.split(",") if e.strip()]

    all_rows: List[Dict[str, object]] = []
    for k in selected_keys:
        ds = PUBLIC_TRUTH_DATASETS[k]
        print(f"\n=== Dataset: {ds.key} ({ds.label}, mode={ds.mode}) ===", flush=True)
        paths = prepare_dataset(ds, data_dir)
        if args.prepare_only and not args.run:
            continue
        run_engines = list(engines)
        if ds.mode == "metagenome" and "ngcs" in run_engines and "ngcs_meta_cons" not in run_engines:
            idx = run_engines.index("ngcs")
            run_engines.insert(idx + 1, "ngcs_meta_cons")
        for eng in run_engines:
            all_rows.extend(
                _run_engine_and_quast(
                    ds,
                    eng,
                    paths,
                    threads=args.threads,
                    timeout=args.timeout,
                    force_rerun=args.force_rerun,
                )
            )

    if all_rows:
        md = render_markdown_summary(all_rows)
        print("\n" + md, flush=True)
        out_json = Path(args.out_json) if args.out_json else (data_dir / "summary.json")
        out_md = Path(args.out_md) if args.out_md else (data_dir / "summary.md")
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(json.dumps(all_rows, indent=2, ensure_ascii=False), encoding="utf-8")
        out_md.write_text(md, encoding="utf-8")
        print(f"[SAVED] {out_json} & {out_md}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
