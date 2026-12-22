# -*- coding: utf-8 -*-
"""
W4.1 噬菌体组装后置精修模块

职责：
1. detect_dtr_itr: 检测直接末端重复 (DTR) 与反向末端重复 (ITR)；
2. verify_circularity_by_reads: 利用真实读段跨断点对齐校验环化闭环并裁剪冗余 DTR；
3. infer_packaging_strategy: PhageTerm 风格 5' 起始峰度比与末端覆盖分析，推断 cos / pac / DTR / headful / unknown；
4. locate_terl_start & reorient_genome_to_terl: 调用 dnaapler 或内置 Pyrodigal+TerL (HMM/基序) 将环状噬菌体起点标准化旋转至 TerL 起始。
"""
from __future__ import annotations

from collections import defaultdict
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ...core.bio_runtime.wsl_paths import to_wsl_path
from ...core.resource_guard import get_safe_cpu_budget
from ..utils.contig_depth import _check_minimap2_available
from .preprocess import _normalize_read_base_id, iter_fastq_records

logger = logging.getLogger("Assembly.PhagePostprocess")

_COMPLEMENT_TRANS = str.maketrans("ACGTNacgtn", "TGCANtgcan")
_WALKER_A_RE = re.compile(r"[AG].{4}GK[ST]")
_WALKER_B_RE = re.compile(r"[VILMF]{3,5}D[DE]")


def _rev_comp(seq: str) -> str:
    return seq.translate(_COMPLEMENT_TRANS)[::-1]


def _read_fasta(fasta_path: Path) -> List[Tuple[str, str, str]]:
    """流式读取 FASTA，返回 [(short_name, full_header, sequence_upper), ...]。"""
    records: List[Tuple[str, str, str]] = []
    if not fasta_path.is_file():
        return records
    cur_header = ""
    parts: List[str] = []
    with open(fasta_path, "r", encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            s = line.strip()
            if not s:
                continue
            if s.startswith(">"):
                if cur_header and parts:
                    short_name = cur_header.split()[0].lstrip(">")
                    records.append((short_name, cur_header.lstrip(">"), "".join(parts).upper()))
                cur_header = s
                parts = []
            else:
                parts.append(s)
        if cur_header and parts:
            short_name = cur_header.split()[0].lstrip(">")
            records.append((short_name, cur_header.lstrip(">"), "".join(parts).upper()))
    return records


def _format_fasta(records: Sequence[Tuple[str, str]]) -> str:
    lines: List[str] = []
    for header, seq in records:
        lines.append(f">{header}")
        for i in range(0, len(seq), 80):
            lines.append(seq[i : i + 80])
    return "\n".join(lines) + ("\n" if lines else "")


def detect_dtr_itr(seq: str, min_len: int = 20, max_ratio: float = 0.25) -> Dict[str, Any]:
    """精确扫描基因组首尾直接重复 (DTR) 与反向互补末端重复 (ITR)。"""
    clean = (seq or "").strip().upper()
    n = len(clean)
    if n < min_len * 2:
        return {"has_dtr": False, "dtr_len": 0, "has_itr": False, "itr_len": 0}

    max_allowed = int(n * max_ratio)
    dtr_len = 0
    if max_allowed >= min_len:
        seed = clean[:min_len]
        tail_start = max(min_len, n - max_allowed)
        pos = clean.find(seed, tail_start)
        while pos != -1:
            cand_len = n - pos
            if min_len <= cand_len <= max_allowed and clean[:cand_len] == clean[pos:]:
                dtr_len = max(dtr_len, cand_len)
                break
            pos = clean.find(seed, pos + 1)

    itr_len = 0
    if max_allowed >= min_len:
        seed_rc = _rev_comp(clean[:min_len])
        tail_start = max(min_len, n - max_allowed)
        pos = clean.find(seed_rc, tail_start)
        while pos != -1:
            cand_len = n - pos
            if min_len <= cand_len <= max_allowed and _rev_comp(clean[:cand_len]) == clean[pos:]:
                itr_len = max(itr_len, cand_len)
                break
            pos = clean.find(seed_rc, pos + 1)

    return {
        "has_dtr": dtr_len >= min_len,
        "dtr_len": dtr_len,
        "has_itr": itr_len >= min_len,
        "itr_len": itr_len,
    }


def _collect_reads(
    r1: Optional[Path],
    r2: Optional[Path],
    long_reads: Optional[Path],
    max_reads: int = 25000,
) -> Tuple[List[Tuple[str, str]], List[Tuple[str, str]], List[Tuple[str, str]]]:
    sr1: List[Tuple[str, str]] = []
    sr2: List[Tuple[str, str]] = []
    lr: List[Tuple[str, str]] = []
    if r1 and r1.is_file():
        for idx, rec in enumerate(iter_fastq_records(r1)):
            if idx >= max_reads:
                break
            sr1.append((_normalize_read_base_id(rec[0]), rec[1].upper()))
    if r2 and r2.is_file():
        for idx, rec in enumerate(iter_fastq_records(r2)):
            if idx >= max_reads:
                break
            sr2.append((_normalize_read_base_id(rec[0]), rec[1].upper()))
    if long_reads and long_reads.is_file():
        for idx, rec in enumerate(iter_fastq_records(long_reads)):
            if idx >= max_reads:
                break
            lr.append((_normalize_read_base_id(rec[0]), rec[1].upper()))
    return sr1, sr2, lr


def _build_kmer_index(seq: str, k: int = 19) -> Dict[str, List[int]]:
    idx: Dict[str, List[int]] = defaultdict(list)
    for i in range(0, max(0, len(seq) - k + 1)):
        kmer = seq[i : i + k]
        if "N" not in kmer:
            idx[kmer].append(i)
    return idx


def _match_read_against_seq(
    read_seq: str,
    target_seq: str,
    kmer_index: Dict[str, List[int]],
    k: int = 19,
) -> Optional[Tuple[str, int, int]]:
    """使用首/尾种子在参考序列上精确匹配读段，返回 (strand, start_0based, end_0based)。"""
    rlen = len(read_seq)
    if rlen < k + 4 or len(target_seq) < rlen:
        return None

    for strand, q in (("+", read_seq), ("-", _rev_comp(read_seq))):
        offsets = (0, max(0, rlen // 2 - k // 2), max(0, rlen - k))
        candidate_starts: set[int] = set()
        for off in offsets:
            seed = q[off : off + k]
            for hit_pos in kmer_index.get(seed, ()):
                cand_start = hit_pos - off
                if 0 <= cand_start and cand_start + rlen <= len(target_seq):
                    candidate_starts.add(cand_start)
        for st in candidate_starts:
            ref_slice = target_seq[st : st + rlen]
            if ref_slice == q:
                return strand, st, st + rlen
            # 允许 <= 3% 测序碱基差异的近似精确对齐
            mismatches = sum(1 for a, b in zip(ref_slice, q) if a != b)
            if mismatches <= max(2, int(rlen * 0.03)):
                return strand, st, st + rlen
    return None


def _run_minimap2_paf(
    ref_fasta: Path,
    read_files: List[Path],
    preset: str,
    threads: int,
) -> Optional[List[Tuple[str, int, str, int, int, str]]]:
    if not read_files:
        return []
    if os.name == "nt":
        cmd = [
            "wsl",
            "minimap2",
            "-x",
            preset,
            "-t",
            str(threads),
            "--secondary=no",
            to_wsl_path(str(ref_fasta)),
            *[to_wsl_path(str(p)) for p in read_files],
        ]
    else:
        cmd = [
            "minimap2",
            "-x",
            preset,
            "-t",
            str(threads),
            "--secondary=no",
            str(ref_fasta),
            *[str(p) for p in read_files],
        ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception as exc:
        logger.debug("minimap2 执行失败，返回 None: %s", exc)
        return None
    if proc.returncode != 0:
        return None

    alignments: List[Tuple[str, int, str, int, int, str]] = []
    for line in proc.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) < 11:
            continue
        try:
            qname = _normalize_read_base_id(parts[0])
            qlen = int(parts[1])
            strand = parts[4]
            tname = parts[5]
            tstart = int(parts[7])
            tend = int(parts[8])
        except ValueError:
            continue
        alignments.append((qname, qlen, strand, tstart, tend, tname))
    return alignments


def verify_circularity_by_reads(
    contig_seq: str,
    r1: Optional[Path],
    r2: Optional[Path],
    long_reads: Optional[Path],
    *,
    dtr_len: int = 0,
    threads: int = 0,
    prefer_minimap2: bool = True,
) -> Dict[str, Any]:
    """通过跨接断裂点读段和双端反向跨越对验证环化闭合，并计算去冗余核心长度。"""
    clean_seq = (contig_seq or "").strip().upper()
    trimmed = dtr_len if (20 <= dtr_len < len(clean_seq) // 2) else 0
    core_seq = clean_seq[: len(clean_seq) - trimmed] if trimmed else clean_seq
    core_len = len(core_seq)

    if core_len < 400 or (not r1 and not long_reads):
        return {
            "verified_circular": trimmed >= 50,
            "spanning_reads": 0,
            "spanning_pairs": 0,
            "dtr_trimmed_bp": trimmed,
            "core_length_bp": core_len,
            "method": "dtr_only" if trimmed >= 50 else "insufficient_data",
            "evidence_summary": f"检测到 {trimmed} bp DTR" if trimmed >= 50 else "缺少可回帖测序读段",
        }

    flank = min(1000, core_len // 3)
    junction_seq = core_seq[core_len - flank :] + core_seq[:flank]
    junction_break = flank
    overhang = 20

    spanning_reads = 0
    spanning_pairs = 0
    method = "kmer_builtin"

    safe_threads = get_safe_cpu_budget(requested=threads, reserve_cores=2)
    use_mm2 = prefer_minimap2 and _check_minimap2_available()

    if use_mm2:
        with tempfile.TemporaryDirectory(prefix="phage_circ_") as tmp_dir:
            tmp_path = Path(tmp_dir)
            ref_fa = tmp_path / "circ_refs.fasta"
            ref_fa.write_text(
                f">junction\n{junction_seq}\n>core\n{core_seq}\n",
                encoding="utf-8",
            )
            sr_files = [p for p in (r1, r2) if p and p.is_file()]
            all_alns: List[Tuple[str, int, str, int, int, str]] = []
            mm2_ok = True
            if sr_files:
                alns = _run_minimap2_paf(ref_fa, sr_files, "sr", safe_threads)
                if alns is None:
                    mm2_ok = False
                else:
                    all_alns.extend(alns)
            if mm2_ok and long_reads and long_reads.is_file():
                alns_lr = _run_minimap2_paf(ref_fa, [long_reads], "map-ont", safe_threads)
                if alns_lr is None:
                    mm2_ok = False
                else:
                    all_alns.extend(alns_lr)
            if mm2_ok:
                method = "minimap2"
                per_pair_hits: Dict[str, List[Tuple[str, int, int]]] = defaultdict(list)
                for qname, _qlen, strand, ts, te, tname in all_alns:
                    if tname == "junction" and ts <= junction_break - overhang and te >= junction_break + overhang:
                        spanning_reads += 1
                    elif tname == "core":
                        per_pair_hits[qname].append((strand, ts, te))
                for hits in per_pair_hits.values():
                    has_tail_plus = any(s == "+" and te >= core_len - 1000 for s, _ts, te in hits)
                    has_head_minus = any(s == "-" and ts <= 1000 for s, ts, _te in hits)
                    if has_tail_plus and has_head_minus:
                        spanning_pairs += 1
            else:
                use_mm2 = False

    if not use_mm2:
        sr1, sr2, lr = _collect_reads(r1, r2, long_reads)
        junc_idx = _build_kmer_index(junction_seq, k=19)
        core_idx = _build_kmer_index(core_seq, k=19)
        pair_core_pos: Dict[str, List[Tuple[str, int, int]]] = defaultdict(list)

        for rid, seq in (*sr1, *sr2, *lr):
            m_junc = _match_read_against_seq(seq, junction_seq, junc_idx, k=19)
            if m_junc is not None:
                _, js, je = m_junc
                if js <= junction_break - overhang and je >= junction_break + overhang:
                    spanning_reads += 1
                    continue
            m_core = _match_read_against_seq(seq, core_seq, core_idx, k=19)
            if m_core is not None:
                pair_core_pos[rid].append(m_core)

        for hits in pair_core_pos.values():
            has_tail_plus = any(s == "+" and te >= core_len - 1000 for s, _ts, te in hits)
            has_head_minus = any(s == "-" and ts <= 1000 for s, ts, _te in hits)
            if has_tail_plus and has_head_minus:
                spanning_pairs += 1

    verified = (
        spanning_reads >= 3
        or (spanning_reads >= 1 and spanning_pairs >= 2)
        or (trimmed >= 50 and spanning_reads >= 1)
        or trimmed >= 50
    )
    summary = (
        f"跨断点直接读段 {spanning_reads} 条，双端跨越对 {spanning_pairs} 对"
        + (f"，识别并待裁剪 DTR {trimmed} bp" if trimmed else "")
    )
    return {
        "verified_circular": verified,
        "spanning_reads": spanning_reads,
        "spanning_pairs": spanning_pairs,
        "dtr_trimmed_bp": trimmed,
        "core_length_bp": core_len,
        "method": method,
        "evidence_summary": summary,
    }


def _compute_peak_stats(counts: List[int]) -> Tuple[int, Optional[int], float]:
    if not counts:
        return 0, None, 0.0
    max_val = max(counts)
    if max_val == 0:
        return 0, None, 0.0
    max_pos = counts.index(max_val)
    mean_val = sum(counts) / len(counts)
    tau = max_val / max(mean_val, 1e-6)
    return max_val, max_pos, round(tau, 2)


def _circular_distance(pos_a: int, pos_b: int, length: int) -> int:
    diff = abs(pos_a - pos_b)
    return min(diff, max(0, length - diff))


def infer_packaging_strategy(
    contig_seq: str,
    r1: Optional[Path],
    r2: Optional[Path],
    long_reads: Optional[Path],
    *,
    dtr_info: Dict[str, Any],
    circular_info: Dict[str, Any],
    threads: int = 0,
    prefer_minimap2: bool = True,
) -> Dict[str, Any]:
    """基于 PhageTerm 思路，结合 DTR/ITR 与正负链 5' 起始峰度推断噬菌体包装策略。"""
    clean_seq = (contig_seq or "").strip().upper()
    n = len(clean_seq)
    dtr_len = int(dtr_info.get("dtr_len") or 0)
    itr_len = int(dtr_info.get("itr_len") or 0)

    if dtr_len >= 50:
        return {
            "strategy": "DTR",
            "confidence": "high",
            "tau_fwd": 0.0,
            "tau_rev": 0.0,
            "fwd_peak_pos": 0,
            "rev_peak_pos": n - dtr_len,
            "peak_distance": dtr_len,
            "dtr_len": dtr_len,
            "itr_len": itr_len,
            "mapped_reads": 0,
            "rationale": f"检测到 {dtr_len} bp 直接末端重复 (Direct Terminal Repeat)，符合 DTR 包装特征",
        }

    if n < 200 or (not r1 and not long_reads):
        return {
            "strategy": "unknown",
            "confidence": "low",
            "tau_fwd": 0.0,
            "tau_rev": 0.0,
            "fwd_peak_pos": None,
            "rev_peak_pos": None,
            "peak_distance": None,
            "dtr_len": dtr_len,
            "itr_len": itr_len,
            "mapped_reads": 0,
            "rationale": "缺少可用原始读段，无法统计 5' 起始端峰度分布",
        }

    fwd_starts = [0] * n
    rev_starts = [0] * n
    mapped_reads = 0
    edge_cov_sum = 0
    mid_cov_sum = 0

    safe_threads = get_safe_cpu_budget(requested=threads, reserve_cores=2)
    use_mm2 = prefer_minimap2 and _check_minimap2_available()

    if use_mm2:
        with tempfile.TemporaryDirectory(prefix="phage_pkg_") as tmp_dir:
            ref_fa = Path(tmp_dir) / "pkg_ref.fasta"
            ref_fa.write_text(f">phage\n{clean_seq}\n", encoding="utf-8")
            sr_files = [p for p in (r1, r2) if p and p.is_file()]
            all_alns: List[Tuple[str, int, str, int, int, str]] = []
            mm2_ok = True
            if sr_files:
                alns = _run_minimap2_paf(ref_fa, sr_files, "sr", safe_threads)
                if alns is None:
                    mm2_ok = False
                else:
                    all_alns.extend(alns)
            if mm2_ok and long_reads and long_reads.is_file():
                alns_lr = _run_minimap2_paf(ref_fa, [long_reads], "map-ont", safe_threads)
                if alns_lr is None:
                    mm2_ok = False
                else:
                    all_alns.extend(alns_lr)
            if mm2_ok:
                for _qname, _qlen, strand, ts, te, _tname in all_alns:
                    if te <= ts:
                        continue
                    mapped_reads += 1
                    if strand == "+" and 0 <= ts < n:
                        fwd_starts[ts] += 1
                    elif strand == "-" and 0 < te <= n:
                        rev_starts[te - 1] += 1
                    if ts < max(200, n // 10) or te > n - max(200, n // 10):
                        edge_cov_sum += te - ts
                    else:
                        mid_cov_sum += te - ts
            else:
                use_mm2 = False

    if not use_mm2:
        sr1, sr2, lr = _collect_reads(r1, r2, long_reads)
        core_idx = _build_kmer_index(clean_seq, k=19)
        for _rid, seq in (*sr1, *sr2, *lr):
            hit = _match_read_against_seq(seq, clean_seq, core_idx, k=19)
            if hit is None:
                continue
            strand, ts, te = hit
            mapped_reads += 1
            if strand == "+" and 0 <= ts < n:
                fwd_starts[ts] += 1
            elif strand == "-" and 0 < te <= n:
                rev_starts[te - 1] += 1
            if ts < max(200, n // 10) or te > n - max(200, n // 10):
                edge_cov_sum += te - ts
            else:
                mid_cov_sum += te - ts

    if mapped_reads < 10:
        return {
            "strategy": "unknown",
            "confidence": "low",
            "tau_fwd": 0.0,
            "tau_rev": 0.0,
            "fwd_peak_pos": None,
            "rev_peak_pos": None,
            "peak_distance": None,
            "dtr_len": dtr_len,
            "itr_len": itr_len,
            "mapped_reads": mapped_reads,
            "rationale": f"有效回帖读段仅 {mapped_reads} 条 (<10)，统计效力不足",
        }

    f_max, f_pos, tau_fwd = _compute_peak_stats(fwd_starts)
    r_max, r_pos, tau_rev = _compute_peak_stats(rev_starts)
    peak_dist = _circular_distance(f_pos, r_pos, n) if (f_pos is not None and r_pos is not None) else None
    has_fwd_peak = tau_fwd >= 8.0 and f_max >= 5
    has_rev_peak = tau_rev >= 8.0 and r_max >= 5

    if has_fwd_peak and has_rev_peak and peak_dist is not None and peak_dist <= 25:
        return {
            "strategy": "cos",
            "confidence": "high",
            "tau_fwd": tau_fwd,
            "tau_rev": tau_rev,
            "fwd_peak_pos": f_pos,
            "rev_peak_pos": r_pos,
            "peak_distance": peak_dist,
            "dtr_len": dtr_len,
            "itr_len": itr_len,
            "mapped_reads": mapped_reads,
            "rationale": f"正负链 5' 均检出高显著起始峰 (tau_fwd={tau_fwd}, tau_rev={tau_rev}) 且峰距 {peak_dist} bp <= 25 bp",
        }

    fwd_only_pac = has_fwd_peak and (not has_rev_peak) and (r_max < 5 or tau_rev < 4.5)
    rev_only_pac = has_rev_peak and (not has_fwd_peak) and (f_max < 5 or tau_fwd < 4.5)
    if fwd_only_pac or rev_only_pac:
        return {
            "strategy": "pac",
            "confidence": "high",
            "tau_fwd": tau_fwd,
            "tau_rev": tau_rev,
            "fwd_peak_pos": f_pos,
            "rev_peak_pos": r_pos,
            "peak_distance": peak_dist,
            "dtr_len": dtr_len,
            "itr_len": itr_len,
            "mapped_reads": mapped_reads,
            "rationale": f"仅单链存在 5' 起始切割峰 (f_max={f_max}, tau_fwd={tau_fwd}; r_max={r_max}, tau_rev={tau_rev})，符合 pac 位点特异性切入特征",
        }

    is_circ = bool(circular_info.get("verified_circular", False))
    no_sharp_peak = (not has_fwd_peak) and (not has_rev_peak) and max(f_max, r_max) < 5
    if (max(tau_fwd, tau_rev) < 5.0 or no_sharp_peak) and mapped_reads >= 20 and is_circ:
        return {
            "strategy": "headful",
            "confidence": "medium",
            "tau_fwd": tau_fwd,
            "tau_rev": tau_rev,
            "fwd_peak_pos": f_pos,
            "rev_peak_pos": r_pos,
            "peak_distance": peak_dist,
            "dtr_len": dtr_len,
            "itr_len": itr_len,
            "mapped_reads": mapped_reads,
            "rationale": f"环状闭环验证通过且 5' 起始端分布均匀平坦 (max_tau={max(tau_fwd, tau_rev)})，符合满头 (headful) 随机切割包装",
        }

    return {
        "strategy": "unknown",
        "confidence": "low",
        "tau_fwd": tau_fwd,
        "tau_rev": tau_rev,
        "fwd_peak_pos": f_pos,
        "rev_peak_pos": r_pos,
        "peak_distance": peak_dist,
        "dtr_len": dtr_len,
        "itr_len": itr_len,
        "mapped_reads": mapped_reads,
        "rationale": f"未达到明确包装分型阈值 (tau_fwd={tau_fwd}, tau_rev={tau_rev}, circ={is_circ})",
    }


def _find_wsl_or_native_bin(bin_name: str) -> Optional[str]:
    found = shutil.which(bin_name)
    if found:
        return found
    if os.name == "nt":
        try:
            res = subprocess.run(
                ["wsl", "which", bin_name],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if res.returncode == 0 and res.stdout.strip():
                return f"wsl:{res.stdout.strip()}"
        except Exception as exc:
            logger.debug("探测 WSL 工具 %s 失败: %s", bin_name, exc)
            return None
    return None


def locate_terl_start(
    contig_seq: str,
    *,
    project_root: Optional[Path] = None,
    threads: int = 0,
) -> Optional[Dict[str, Any]]:
    """通过 Pyrodigal + TerL PHROG HMM (优先) 或 Walker A/B 保守基序识别 TerL 起止位点与链向。"""
    clean_seq = (contig_seq or "").strip().upper()
    if len(clean_seq) < 1200:
        return None

    try:
        import pyrodigal
    except ImportError:
        return None

    finder = pyrodigal.GeneFinder(meta=True)
    genes = finder.find_genes(clean_seq.encode("ascii", errors="ignore"))
    orfs: List[Dict[str, Any]] = []
    for idx, g in enumerate(genes, start=1):
        aa = g.translate().rstrip("*")
        if not aa:
            continue
        orfs.append({
            "id": f"orf_{idx}",
            "start": max(0, g.begin - 1),
            "end": min(len(clean_seq), g.end),
            "strand": "+" if g.strand == 1 else "-",
            "aa": aa,
            "aa_len": len(aa),
        })

    if not orfs:
        return None

    root = project_root or Path(__file__).resolve().parents[3]
    terl_hmm = root / "results" / "phylo" / "cache" / "terl_phrogs.hmm"
    hmmsearch_bin = _find_wsl_or_native_bin("hmmsearch")
    safe_threads = get_safe_cpu_budget(requested=threads, reserve_cores=2)

    if terl_hmm.is_file() and hmmsearch_bin:
        with tempfile.TemporaryDirectory(prefix="terl_scan_") as tmp_dir:
            tp = Path(tmp_dir)
            faa_path = tp / "orfs.faa"
            tbl_path = tp / "terl_hits.tbl"
            faa_path.write_text(
                "".join(f">{o['id']}\n{o['aa']}\n" for o in orfs),
                encoding="utf-8",
            )
            if hmmsearch_bin.startswith("wsl:"):
                cmd = [
                    "wsl",
                    "hmmsearch",
                    "--cpu",
                    str(safe_threads),
                    "-E",
                    "1e-5",
                    "--tblout",
                    to_wsl_path(str(tbl_path)),
                    to_wsl_path(str(terl_hmm)),
                    to_wsl_path(str(faa_path)),
                ]
            else:
                cmd = [
                    hmmsearch_bin,
                    "--cpu",
                    str(safe_threads),
                    "-E",
                    "1e-5",
                    "--tblout",
                    str(tbl_path),
                    str(terl_hmm),
                    str(faa_path),
                ]
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=60,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if proc.returncode == 0 and tbl_path.is_file():
                    orf_map = {o["id"]: o for o in orfs}
                    best_hit: Optional[Tuple[float, Dict[str, Any]]] = None
                    for line in tbl_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                        if not line or line.startswith("#"):
                            continue
                        parts = line.split()
                        if len(parts) < 6:
                            continue
                        tid = parts[0]
                        try:
                            score = float(parts[5])
                        except ValueError:
                            continue
                        cand = orf_map.get(tid)
                        if cand and (best_hit is None or score > best_hit[0]):
                            best_hit = (score, cand)
                    if best_hit is not None:
                        _, hit_orf = best_hit
                        return {
                            "start": hit_orf["start"],
                            "end": hit_orf["end"],
                            "strand": hit_orf["strand"],
                            "method": "terl_phrog_hmm",
                            "score": best_hit[0],
                        }
            except Exception as exc:
                logger.debug("hmmsearch TerL 扫描异常，回退保守基序探测: %s", exc)

    # 离线基序保守兜底：典型 TerL 长度 350~850 aa，且在 N 端含 Walker A 并携带 Walker B 催化信号
    best_motif: Optional[Tuple[int, Dict[str, Any]]] = None
    for orf in orfs:
        aa_len = int(orf["aa_len"])
        if not (350 <= aa_len <= 850):
            continue
        aa_seq = str(orf["aa"])
        wa = _WALKER_A_RE.search(aa_seq[: aa_len // 2])
        if not wa:
            continue
        wb = _WALKER_B_RE.search(aa_seq[wa.end() : min(aa_len, wa.end() + 220)])
        score = 2 if wb else 1
        if score == 2 and (best_motif is None or score > best_motif[0]):
            best_motif = (score, orf)
    if best_motif is not None:
        hit_orf = best_motif[1]
        return {
            "start": hit_orf["start"],
            "end": hit_orf["end"],
            "strand": hit_orf["strand"],
            "method": "walker_motif_fallback",
            "score": float(best_motif[0]),
        }
    return None


def _run_dnaapler_cli(
    input_fasta: Path,
    output_fasta: Path,
    threads: int,
) -> bool:
    dnaapler_bin = _find_wsl_or_native_bin("dnaapler")
    if not dnaapler_bin:
        return False
    safe_threads = get_safe_cpu_budget(requested=threads, reserve_cores=2)
    with tempfile.TemporaryDirectory(prefix="dnaapler_run_") as tmp_dir:
        out_dir = Path(tmp_dir) / "out"
        if dnaapler_bin.startswith("wsl:"):
            cmd = [
                "wsl",
                "dnaapler",
                "phage",
                "-i",
                to_wsl_path(str(input_fasta)),
                "-o",
                to_wsl_path(str(out_dir)),
                "-p",
                "phage",
                "-t",
                str(safe_threads),
                "-f",
            ]
        else:
            cmd = [
                dnaapler_bin,
                "phage",
                "-i",
                str(input_fasta),
                "-o",
                str(out_dir),
                "-p",
                "phage",
                "-t",
                str(safe_threads),
                "-f",
            ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=240,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            cand_fa = out_dir / "phage_reoriented.fasta"
            if proc.returncode == 0 and cand_fa.is_file() and cand_fa.stat().st_size > 0:
                shutil.copyfile(cand_fa, output_fasta)
                return True
        except Exception as exc:
            logger.debug("dnaapler 执行失败，回退内置 TerL 旋转器: %s", exc)
    return False


def reorient_genome_to_terl(
    input_fasta: Path,
    output_fasta: Path,
    *,
    circular_flags: Optional[Dict[str, bool]] = None,
    dtr_lengths: Optional[Dict[str, int]] = None,
    packaging_info: Optional[Dict[str, Any]] = None,
    prefer_dnaapler: bool = True,
    threads: int = 0,
    project_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """将验证为环状的噬菌体主 Contig 裁剪 DTR 并按 TerL / dnaapler 旋转至规范起点 1。"""
    records = _read_fasta(input_fasta)
    circular_flags = circular_flags or {}
    dtr_lengths = dtr_lengths or {}
    output_fasta.parent.mkdir(parents=True, exist_ok=True)

    if not records:
        output_fasta.write_text("", encoding="utf-8")
        return {"rotated_contigs": 0, "method": "none", "details": []}

    # 若无 DTR 裁剪需求且外部 dnaapler 就绪，可优先调用官方 dnaapler
    has_dtr_to_trim = any(v > 0 for v in dtr_lengths.values())
    if prefer_dnaapler and not has_dtr_to_trim and _run_dnaapler_cli(input_fasta, output_fasta, threads):
        return {
            "rotated_contigs": sum(1 for cid, _h, _s in records if circular_flags.get(cid, False)),
            "method": "dnaapler",
            "details": [{"contig": cid, "status": "dnaapler_reoriented"} for cid, _h, _s in records],
        }

    out_records: List[Tuple[str, str]] = []
    details: List[Dict[str, Any]] = []
    rotated_count = 0

    for cid, full_header, seq in records:
        dtr_trim = dtr_lengths.get(cid, 0) or 0
        core = seq[: len(seq) - dtr_trim] if (20 <= dtr_trim < len(seq) // 2) else seq
        is_circ = circular_flags.get(cid, False)

        if not is_circ:
            out_records.append((full_header, core))
            details.append({"contig": cid, "rotated": False, "reason": "non_circular"})
            continue

        terl = locate_terl_start(core, project_root=project_root, threads=threads)
        if terl is not None:
            st = int(terl["start"])
            en = int(terl["end"])
            strand = str(terl["strand"])
            if strand == "-":
                rc_core = _rev_comp(core)
                new_st = len(core) - en
                rotated_seq = rc_core[new_st:] + rc_core[:new_st]
                tag = "reoriented=terl_minus_rc"
            else:
                rotated_seq = core[st:] + core[:st]
                tag = "reoriented=terl_plus"
            new_header = f"{full_header} {tag}"
            out_records.append((new_header, rotated_seq))
            rotated_count += 1
            details.append({
                "contig": cid,
                "rotated": True,
                "method": terl.get("method", "terl"),
                "strand": strand,
                "offset_bp": st,
                "dtr_trimmed_bp": dtr_trim,
            })
            continue

        pkg_strategy = (packaging_info or {}).get("strategy")
        peak_pos = (packaging_info or {}).get("fwd_peak_pos")
        if pkg_strategy in ("cos", "pac") and isinstance(peak_pos, int) and 0 < peak_pos < len(core):
            rotated_seq = core[peak_pos:] + core[:peak_pos]
            out_records.append((f"{full_header} reoriented=packaging_peak_{peak_pos}", rotated_seq))
            rotated_count += 1
            details.append({
                "contig": cid,
                "rotated": True,
                "method": "packaging_peak",
                "strand": "+",
                "offset_bp": peak_pos,
                "dtr_trimmed_bp": dtr_trim,
            })
            continue

        out_records.append((full_header, core))
        details.append({
            "contig": cid,
            "rotated": False,
            "reason": "terl_not_detected",
            "dtr_trimmed_bp": dtr_trim,
        })

    tmp_out = output_fasta.with_name(f"{output_fasta.name}.tmp.{os.getpid()}")
    tmp_out.write_text(_format_fasta(out_records), encoding="utf-8")
    os.replace(tmp_out, output_fasta)

    return {
        "rotated_contigs": rotated_count,
        "method": details[0].get("method", "none") if rotated_count > 0 else "none",
        "details": details,
    }


def run_phage_assembly_postprocess(
    assembly_fasta: Path,
    task_dir: Path,
    r1: Optional[Path] = None,
    r2: Optional[Path] = None,
    long_reads: Optional[Path] = None,
    *,
    threads: int = 0,
    prefer_minimap2: bool = True,
    prefer_dnaapler: bool = True,
    project_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """编排 W4.1 噬菌体组装后置精修：DTR/ITR -> 环化校验 -> 包装推断 -> TerL 标准化旋转导出。"""
    records = _read_fasta(assembly_fasta)
    if not records:
        return {"enabled": True, "skipped": True, "reason": "assembly.fasta 为空"}

    # 以最长主 Contig 作为末端包装与环化评估主对象
    sorted_records = sorted(records, key=lambda x: len(x[2]), reverse=True)
    primary_id, primary_header, primary_seq = sorted_records[0]

    dtr_info = detect_dtr_itr(primary_seq)
    circ_info = verify_circularity_by_reads(
        primary_seq,
        r1,
        r2,
        long_reads,
        dtr_len=dtr_info["dtr_len"],
        threads=threads,
        prefer_minimap2=prefer_minimap2,
    )
    pkg_info = infer_packaging_strategy(
        primary_seq,
        r1,
        r2,
        long_reads,
        dtr_info=dtr_info,
        circular_info=circ_info,
        threads=threads,
        prefer_minimap2=prefer_minimap2,
    )

    header_circular = any(
        kw in primary_header.lower()
        for kw in ("circular=true", "circular=y", "topology=circular", "_circular")
    )
    is_primary_circular = bool(circ_info["verified_circular"] or header_circular)
    circular_flags = {primary_id: is_primary_circular}
    dtr_lengths = {primary_id: int(circ_info["dtr_trimmed_bp"])}

    std_fasta = task_dir / "assembly_phage_standardized.fasta"
    reor_info = reorient_genome_to_terl(
        assembly_fasta,
        std_fasta,
        circular_flags=circular_flags,
        dtr_lengths=dtr_lengths,
        packaging_info=pkg_info,
        prefer_dnaapler=prefer_dnaapler,
        threads=threads,
        project_root=project_root,
    )

    report = {
        "enabled": True,
        "primary_contig": primary_id,
        "primary_length_bp": len(primary_seq),
        "dtr_itr": dtr_info,
        "circularity": circ_info,
        "packaging": pkg_info,
        "reorientation": reor_info,
        "standardized_fasta": str(std_fasta) if std_fasta.is_file() else None,
    }
    report_path = task_dir / "phage_assembly_report.json"
    tmp_path = report_path.with_name(f"{report_path.name}.tmp.{os.getpid()}")
    tmp_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_path, report_path)
    return report
