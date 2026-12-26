# -*- coding: utf-8 -*-
"""
NGCS Hybrid Assembly Pipeline v4:
Compact Bidirected Unitig Graph + Repeat-Reuse Long-Read Bridging + Zero-N Consensus Gap Filling.

核心特性：
1. 安全跨平台子进程调用（无 shell=True，任务隔离临时目录并在 finally 中清理）；
2. 快速 k-mer 锚点 + 抽屉原理对角线投票 + 单次 edlib 精确校验的重叠检测；
3. 自动加载同级完整 unitig 图（assembly.unitigs.fasta）与 FASTA header 元数据（depth/circular）；
4. 紧致双向 De Bruijn 精确 overlap 图恢复 + 发卡嵌合（hairpin）长读长切分；
5. 唯一锚点间 Repeat Unitig 复用路径桥接（1-hop 与 multi-hop）及双向对称证据合并；
6. 两层无缝缝合：优先精确 dBG 多跳寻路（k-mer 气泡消歧，0 Indel/MM），
   缺失时调用多读段 racon 共识补洞（有效跨越读段 < 2 时诚实填科学 N）；
7. 5' + 3' 双向链延伸、多 unitig 闭环检测与接缝重叠精确修剪；
8. 输出结构化 hybrid_assembly_manifest.json 与 repeat_resolvability.json。
"""

import json
import logging
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections import Counter, defaultdict
from statistics import median
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from src.assembly.ngcs.runtime import (
    copy_from_wsl,
    make_task_temp_dir,
    remove_task_temp_dir,
    resolve_tool_runner,
    run_process,
    to_exec_path,
)
from src.assembly.ngcs.shortread.parallel_engine import reverse_complement
from src.assembly.ngcs.spectral.circular_trimmer import trim_circular_wrap
from src.assembly.ngcs.utils.cpu_manager import get_adaptive_cpu_count
from src.assembly.ngcs.utils.edlib_compat import edlib

logger = logging.getLogger(__name__)

MAX_THREADS = 16

NodeOri = Tuple[str, str]  # (unitig_name, "+" | "-")


def to_wsl_path(win_path: str) -> str:
    """将 Windows 绝对路径转换为 WSL /mnt/ 路径；Linux 路径原样返回。"""
    return to_exec_path(win_path, use_wsl=True)


def _flip_strand(strand: str) -> str:
    return "-" if strand == "+" else "+"


def _rc_node(node: NodeOri) -> NodeOri:
    return (node[0], _flip_strand(node[1]))


def _rc_path(path: Iterable[NodeOri]) -> Tuple[NodeOri, ...]:
    return tuple(_rc_node(n) for n in reversed(list(path)))


def _oriented_seq(unitig_dict: Dict[str, str], node: NodeOri) -> str:
    seq = unitig_dict[node[0]]
    return seq if node[1] == "+" else reverse_complement(seq)


def _clamp_threads(threads: int, cpu_ratio: float = 0.90) -> int:
    t = get_adaptive_cpu_count(cpu_ratio) if threads <= 0 else threads
    return max(1, min(t, MAX_THREADS))


def _safe_run(
    cmd: List[str],
    timeout: int = 600,
) -> subprocess.CompletedProcess:
    """安全执行无 shell=True 的子进程，强制 UTF-8 解码与隐藏 Windows 弹窗。"""
    return run_process(cmd, capture_output=True, text=True, timeout=timeout)


def _read_fasta_with_meta(fasta_path: str) -> List[Dict[str, Any]]:
    """读取 FASTA 并解析 header 中的 length、circular、depth 元数据。"""
    records: List[Dict[str, Any]] = []
    if not os.path.exists(fasta_path):
        return records

    cur_header = ""
    cur_name = ""
    cur_seq: List[str] = []

    def _flush() -> None:
        if not cur_name or not cur_seq:
            return
        seq = "".join(cur_seq).upper()
        hdr_low = cur_header.lower()
        is_circ = bool(re.search(r"\bcircular=(true|1|yes)\b", hdr_low))
        depth_val: Optional[float] = None
        m_depth = re.search(r"\b(?:depth|cov)=([0-9]+(?:\.[0-9]+)?)x?\b", hdr_low)
        if m_depth:
            try:
                depth_val = float(m_depth.group(1))
            except ValueError:
                depth_val = None
        records.append({
            "name": cur_name,
            "header": cur_header,
            "sequence": seq,
            "length": len(seq),
            "sr_circular": is_circ,
            "sr_depth": depth_val,
        })

    with open(fasta_path, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            if line.startswith(">"):
                _flush()
                cur_header = line[1:]
                cur_name = cur_header.split()[0]
                cur_seq = []
            else:
                cur_seq.append(line)
        _flush()
    return records


def read_fasta_hybrid(fasta_path: str) -> List[Tuple[str, str]]:
    """保持向后兼容的 FASTA 读取接口，返回 [(name, sequence), ...]。"""
    return [(r["name"], r["sequence"]) for r in _read_fasta_with_meta(fasta_path)]


def _iter_fastq_subset(fq_path: str, target_ids: Set[str]) -> Dict[str, str]:
    """按需流式读取 FASTQ/FASTQ.GZ 中指定 read_id 的序列，避免全量入内存。"""
    if not target_ids or not os.path.exists(fq_path):
        return {}
    import gzip

    opener = gzip.open if fq_path.endswith(".gz") else open
    found: Dict[str, str] = {}
    remaining = set(target_ids)
    with opener(fq_path, "rt", encoding="utf-8", errors="ignore") as fh:
        while remaining:
            hdr = fh.readline()
            if not hdr:
                break
            seq = fh.readline().strip()
            fh.readline()
            fh.readline()
            if hdr.startswith("@") or hdr.startswith(">"):
                rid = hdr[1:].strip().split()[0]
                if rid in remaining:
                    found[rid] = seq.upper()
                    remaining.discard(rid)
    return found


def _collect_diag_candidates(tail: str, head: str, w_max: int, min_overlap: int) -> Tuple[List[int], Counter]:
    seed_k = 15 if min_overlap >= 30 else max(8, min_overlap // 2)
    head_seeds: Dict[str, List[int]] = defaultdict(list)
    step_h = 1 if w_max <= 400 else 2
    for j in range(0, w_max - seed_k + 1, step_h):
        kmer = head[j : j + seed_k]
        if len(head_seeds[kmer]) < 8:
            head_seeds[kmer].append(j)

    diag_votes: Counter = Counter()
    step_t = max(1, seed_k // 3 if w_max <= 1500 else seed_k // 2)
    for i in range(0, w_max - seed_k + 1, step_t):
        positions = head_seeds.get(tail[i : i + seed_k])
        if not positions:
            continue
        for j in positions:
            w_est = w_max - i + j
            if min_overlap <= w_est <= w_max:
                diag_votes[round(w_est / 4) * 4] += 1

    cand_ws: List[int] = []
    seen_w: Set[int] = set()
    for bucket, _cnt in diag_votes.most_common(6):
        for w_try in (bucket, bucket - 2, bucket + 2):
            if min_overlap <= w_try <= w_max and w_try not in seen_w:
                cand_ws.append(w_try)
                seen_w.add(w_try)
    if not cand_ws and w_max <= 300:
        step_fb = max(5, (w_max - min_overlap) // 12 + 1)
        for w_try in range(w_max, min_overlap - 1, -step_fb):
            if w_try not in seen_w:
                cand_ws.append(w_try)
                seen_w.add(w_try)
    return cand_ws, diag_votes


def find_overlap_edlib(
    seq1: str,
    seq2: str,
    min_overlap: int = 30,
    max_divergence: float = 0.03,
) -> Tuple[int, int]:
    """
    寻找 seq1 尾部与 seq2 首部的最佳重叠，支持容错比对。
    采用 k-mer 锚点定位 + 抽屉原理对角线投票 + 单次 edlib 精确校验，毫秒级返回。
    返回: (overlap_length, edit_distance)
    """
    w_max = min(len(seq1), len(seq2), 15000)
    if w_max < min_overlap:
        return 0, -1

    tail, head = seq1[-w_max:], seq2[:w_max]
    k_exact = min(min_overlap, 31)
    anchor_head = head[:k_exact]
    pos = tail.rfind(anchor_head, 0, min(w_max, w_max - min_overlap + k_exact))
    while pos != -1:
        w = w_max - pos
        if w >= min_overlap and tail[pos:] == head[:w]:
            return w, 0
        if pos == 0:
            break
        pos = tail.rfind(anchor_head, 0, pos)

    if max_divergence <= 0.0:
        return 0, -1

    cand_ws, diag_votes = _collect_diag_candidates(tail, head, w_max, min_overlap)
    best_w = 0
    best_ed = -1
    for w in sorted(cand_ws, reverse=True):
        max_ed = max(1, int(w * max_divergence))
        aln = edlib.align(tail[-w:], head[:w], mode="NW", task="distance", k=max_ed)
        raw_ed = aln.get("editDistance", -1) if isinstance(aln, dict) else -1
        if isinstance(raw_ed, int) and 0 <= raw_ed <= max_ed:
            if w > best_w or (w == best_w and (best_ed == -1 or raw_ed < best_ed)):
                best_w, best_ed = w, raw_ed
                if raw_ed == 0:
                    return best_w, 0
    if best_w > 0:
        return best_w, best_ed

    if diag_votes:
        top_bucket = diag_votes.most_common(1)[0][0]
        w_probe = min(w_max, max(min_overlap, top_bucket + 6))
        max_ed = max(1, int(w_probe * max_divergence))
        aln = edlib.align(tail[-top_bucket:], head[:w_probe], mode="SHW", task="locations", k=max_ed)
        raw_ed = aln.get("editDistance", -1) if isinstance(aln, dict) else -1
        locs = aln.get("locations") if isinstance(aln, dict) else None
        if isinstance(raw_ed, int) and 0 <= raw_ed <= max_ed and locs:
            t_end = int(locs[0][1]) + 1
            if min_overlap <= t_end <= w_max:
                return t_end, raw_ed

    return 0, -1


def _find_exact_dbg_overlap(seq1: str, seq2: str, min_k: int = 25, max_k: int = 150) -> int:
    """快速检测两个 unitig 之间是否存在精确 De Bruijn 后缀-前缀重叠。"""
    w_max = min(len(seq1), len(seq2), max_k)
    if w_max < min_k:
        return 0
    tail = seq1[-w_max:]
    head = seq2[:w_max]
    anchor = head[:min_k]
    pos = tail.rfind(anchor, 0, w_max - min_k + 1)
    while pos != -1:
        w = w_max - pos
        if tail[pos:] == head[:w]:
            return w
        if pos == 0:
            break
        pos = tail.rfind(anchor, 0, pos)
    return 0


def _build_exact_overlap_graph(
    unitig_dict: Dict[str, str],
    min_k: int = 25,
    max_k: int = 150,
) -> Tuple[Dict[NodeOri, Dict[NodeOri, int]], Dict[NodeOri, Dict[NodeOri, int]], int]:
    """
    构建双向精确 overlap 图（无需外部 GFA 即可精确恢复紧致 De Bruijn 图边）。
    返回: (out_edges, in_edges, dominant_ovlp_k)
    """
    names = list(unitig_dict.keys())
    head_index: Dict[str, List[NodeOri]] = defaultdict(list)
    k_seed = min_k
    for name in names:
        seq = unitig_dict[name]
        if len(seq) < k_seed:
            continue
        head_index[seq[:k_seed]].append((name, "+"))
        rc_seq = reverse_complement(seq)
        head_index[rc_seq[:k_seed]].append((name, "-"))

    out_edges: Dict[NodeOri, Dict[NodeOri, int]] = defaultdict(dict)
    in_edges: Dict[NodeOri, Dict[NodeOri, int]] = defaultdict(dict)
    k_counter: Counter = Counter()

    for name in names:
        seq = unitig_dict[name]
        if len(seq) < k_seed:
            continue
        for strand in ("+", "-"):
            src = (name, strand)
            src_seq = seq if strand == "+" else reverse_complement(seq)
            w_max = min(len(src_seq), max_k)
            tail = src_seq[-w_max:]
            # 枚举 tail 中所有长度 k_seed 的子串，查找匹配其他节点首部的精确重叠
            for offset in range(0, w_max - k_seed + 1):
                ovlp = w_max - offset
                cands = head_index.get(tail[offset : offset + k_seed])
                if not cands:
                    continue
                for dst in cands:
                    if dst[0] == name and dst[1] != strand:
                        continue
                    dst_seq = _oriented_seq(unitig_dict, dst)
                    if ovlp > len(dst_seq):
                        continue
                    if tail[offset:] == dst_seq[:ovlp]:
                        prev = out_edges[src].get(dst, 0)
                        if ovlp > prev:
                            out_edges[src][dst] = ovlp
                            in_edges[dst][src] = ovlp
                            rc_src = _rc_node(src)
                            rc_dst = _rc_node(dst)
                            if ovlp > out_edges[rc_dst].get(rc_src, 0):
                                out_edges[rc_dst][rc_src] = ovlp
                                in_edges[rc_src][rc_dst] = ovlp
                            k_counter[ovlp] += 1

    dominant_k = k_counter.most_common(1)[0][0] if k_counter else 0
    return out_edges, in_edges, dominant_k


def resolve_scaffold_circularity(
    seq: str,
    circ_span_reads: int = 0,
    min_support: int = 5,
    min_period: int = 2000,
) -> Tuple[str, bool, int]:
    """
    结合三代长读长物理跨越证据与序列级自重叠，判定染色体环化并执行无损闭环修剪。
    严格防线：物理跨越读段不足 min_support 时，禁止仅凭 trim_circular_wrap 强标闭环。
    返回: (trimmed_seq, is_circular, span_count)
    """
    if not seq or len(seq) < min_period:
        return seq, False, 0

    if circ_span_reads < min_support:
        return seq, False, circ_span_reads

    check_w = min(len(seq) // 4, 5000)
    tail_probe = seq[-check_w:]
    head_probe = seq[:check_w]
    ovlp, _ed = find_overlap_edlib(tail_probe, head_probe, min_overlap=40, max_divergence=0.03)
    if ovlp > 0:
        return seq[:-ovlp], True, circ_span_reads

    trimmed_seq, is_circ, _period = trim_circular_wrap(seq, min_period=min_period, min_overhang=40)
    if is_circ:
        return trimmed_seq, True, circ_span_reads

    logger.info(
        "Scaffold (len=%d) has circ_span_reads=%d >= %d but lacks compatible self-overlap/DTR; keeping linear.",
        len(seq), circ_span_reads, min_support,
    )
    return seq, False, circ_span_reads


def classify_scaffolds_by_coverage(scaffolds: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """根据测序覆盖深度与环化拓扑将组装片段进行主次分群，防止超高拷贝噬菌体扭曲基线。"""
    if not scaffolds:
        return scaffolds

    max_depth = max((float(s.get("mean_depth", 0.0) or 0.0) for s in scaffolds), default=1.0)
    if max_depth <= 0.0:
        max_depth = 1.0
    max_len = max((int(s.get("length", 0) or 0) for s in scaffolds), default=0)

    # 以长度加权中位深度作为参考标尺，避免单一极端高拷贝伴随噬菌体拉高阈值误踢主染色体/亚株
    depth_pool = sorted(
        (float(s.get("mean_depth", 0.0) or 0.0), int(s.get("length", 0) or 0))
        for s in scaffolds
        if float(s.get("mean_depth", 0.0) or 0.0) > 0.0 and int(s.get("length", 0) or 0) > 0
    )
    ref_depth = max_depth
    if depth_pool:
        half_w = sum(w for _, w in depth_pool) / 2.0
        acc = 0.0
        for d_val, w_val in depth_pool:
            acc += w_val
            if acc >= half_w:
                ref_depth = d_val
                break

    for s in scaffolds:
        depth = float(s.get("mean_depth", 0.0) or 0.0)
        is_circ = bool(s.get("circular", False))
        length = int(s.get("length", 0) or 0)

        if is_circ and length >= 1500 and (depth >= 0.01 * max_depth or depth >= 0.15 * ref_depth or depth >= 3.0):
            s["is_primary"] = True
            s["classification"] = "Target Chromosome (Circular)"
        elif (
            length >= 100000
            or length >= 0.5 * max_len
            or (depth >= 0.25 * max_depth and length >= 2000)
            or (length >= 10000 and (depth >= 0.15 * ref_depth or depth >= 3.0))
        ):
            s["is_primary"] = True
            s["classification"] = "Primary Scaffold (Linear)"
        elif depth < 0.05 * ref_depth and depth < 3.0 and length < 10000:
            s["is_primary"] = False
            s["classification"] = "Host / Minor Residual"
        else:
            s["is_primary"] = length >= 2000
            s["classification"] = "Secondary Contig"

    return scaffolds


def select_reciprocal_bridges(
    transitions: Dict[NodeOri, Dict[NodeOri, int]],
    min_support: int = 2,
    dominance_ratio: float = 2.0,
) -> Dict[NodeOri, NodeOri]:
    """仅保留两端互为唯一显著胜者的有向桥接边。"""
    def clear_winner(scores: Dict[NodeOri, int]) -> Optional[Tuple[NodeOri, int]]:
        eligible = sorted(
            ((target, score) for target, score in scores.items() if score >= min_support),
            key=lambda item: (-item[1], item[0]),
        )
        if not eligible:
            return None
        if len(eligible) > 1 and eligible[0][1] < dominance_ratio * eligible[1][1]:
            return None
        return eligible[0]

    best_out: Dict[NodeOri, Tuple[NodeOri, int]] = {}
    for source, scores in transitions.items():
        winner = clear_winner(scores)
        if winner:
            best_out[source] = winner

    incoming: Dict[NodeOri, Dict[NodeOri, int]] = defaultdict(dict)
    for source, scores in transitions.items():
        for target, support in scores.items():
            incoming[target][source] = support
    best_in = {target: clear_winner(scores) for target, scores in incoming.items()}

    reciprocal: Dict[NodeOri, NodeOri] = {}
    for source, (target, _support) in best_out.items():
        winner_in = best_in.get(target)
        if winner_in is not None and winner_in[0] == source:
            reciprocal[source] = target

    return reciprocal


def is_terminal_bridge(source_hit: Dict[str, Any], target_hit: Dict[str, Any]) -> bool:
    """判断一条长读长上的相邻比对是否分别位于源 unitig 出口端与目标 unitig 入口端。"""
    def at_end(hit: Dict[str, Any], end: str) -> bool:
        length = int(hit["t_len"])
        slack = max(100, min(1000, int(length * 0.05)))
        if hit["strand"] == "+":
            return int(hit["t_en"]) >= length - slack if end == "exit" else int(hit["t_st"]) <= slack
        return int(hit["t_st"]) <= slack if end == "exit" else int(hit["t_en"]) >= length - slack

    return at_end(source_hit, "exit") and at_end(target_hit, "entry")


def _at_oriented_end(hit: Dict[str, Any], end: str, max_slack: int = 1500) -> bool:
    length = int(hit["t_len"])
    slack = max(150, min(max_slack, int(length * 0.10)))
    if hit["strand"] == "+":
        return int(hit["t_en"]) >= length - slack if end == "exit" else int(hit["t_st"]) <= slack
    return int(hit["t_st"]) <= slack if end == "exit" else int(hit["t_en"]) >= length - slack


def _dedup_contained_hits(hits: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """移除读段坐标上被更优比对严重包裹的冗余重叠命中（优先主比对与高 AS/一致性）。"""
    if len(hits) <= 1:
        return hits
    ordered = sorted(
        hits,
        key=lambda h: (
            -(1 if h.get("is_primary", True) else 0),
            -int(h.get("as_score", 0)),
            -(h["nmatch"] / max(1, h["aln_len"])),
            -h["aln_len"],
            -h["mapq"],
            h["q_st"],
        ),
    )
    kept: List[Dict[str, Any]] = []
    for cand in ordered:
        c_st, c_en = cand["q_st"], cand["q_en"]
        c_len = max(1, c_en - c_st)
        is_contained = False
        for k in kept:
            ov = min(c_en, k["q_en"]) - max(c_st, k["q_st"])
            if ov <= 0:
                continue
            # 同目标高度重叠，或不同目标但被完全包裹 >=85% 且一致性不高于已保留项
            if cand["target"] == k["target"] and ov >= 0.70 * c_len:
                is_contained = True
                break
            if ov >= 0.85 * c_len:
                cand_id = cand["nmatch"] / max(1, cand["aln_len"])
                k_id = k["nmatch"] / max(1, k["aln_len"])
                if cand_id <= k_id + 0.01:
                    is_contained = True
                    break
        if not is_contained:
            kept.append(cand)
    kept.sort(key=lambda h: (h["q_st"], -h["aln_len"]))
    return kept


def _split_hairpin_chain(hits: List[Dict[str, Any]]) -> Tuple[List[List[Dict[str, Any]]], int]:
    """在长读长发卡倒位折返点（同 unitig 相邻正反链折返）切开 hit 链。"""
    if len(hits) < 2:
        return [hits] if hits else [], 0
    chains: List[List[Dict[str, Any]]] = []
    cur: List[Dict[str, Any]] = [hits[0]]
    splits = 0
    for h in hits[1:]:
        prev = cur[-1]
        is_foldback = (
            h["target"] == prev["target"]
            and h["strand"] != prev["strand"]
            and (h["q_st"] - prev["q_en"]) <= 2500
            and abs(h["t_st"] - prev["t_st"]) <= max(5000, int(h["t_len"] * 0.25))
            and abs(h["t_en"] - prev["t_en"]) <= max(5000, int(h["t_len"] * 0.25))
        )
        if is_foldback:
            chains.append(cur)
            cur = [h]
            splits += 1
        else:
            cur.append(h)
    if cur:
        chains.append(cur)
    return chains, splits


def _weighted_median_depth(records: List[Dict[str, Any]], use_ont_depth: Dict[str, float]) -> float:
    """计算长度加权单拷贝中位深度，优先使用短读长 header 深度。"""
    def _pick_pool(min_len: int) -> List[Tuple[float, int]]:
        pool: List[Tuple[float, int]] = []
        for r in records:
            if r["sr_circular"] or r["length"] < min_len:
                continue
            d = r["sr_depth"] if (r["sr_depth"] is not None and r["sr_depth"] > 0) else use_ont_depth.get(r["name"], 0.0)
            if d > 0:
                pool.append((d, r["length"]))
        return pool

    pool = _pick_pool(2000)
    if not pool:
        pool = _pick_pool(500)
    if not pool:
        pool = _pick_pool(1)
    if not pool:
        return 1.0

    pool.sort(key=lambda x: x[0])
    total_w = sum(w for _, w in pool)
    half_w = total_w / 2.0
    acc = 0.0
    for d, w in pool:
        acc += w
        if acc >= half_w:
            return d
    return pool[-1][0]


def _kmer_score(candidate_seq: str, read_seqs: List[str], k: int = 15) -> float:
    """计算候选路径序列在跨越读段中间子序列上的 k-mer 命中率。"""
    if not read_seqs or len(candidate_seq) < k:
        return 0.0
    cand_kmers = {candidate_seq[i : i + k] for i in range(0, len(candidate_seq) - k + 1, 2)}
    if not cand_kmers:
        return 0.0
    scores: List[float] = []
    for rseq in read_seqs:
        if len(rseq) < k:
            continue
        r_kmers = [rseq[i : i + k] for i in range(0, len(rseq) - k + 1, 2)]
        hits = sum(1 for km in r_kmers if km in cand_kmers)
        scores.append(hits / max(1, len(r_kmers)))
    return (sum(scores) / len(scores)) if scores else 0.0


def _score_candidates_variant_llr(
    candidate_seqs: List[str],
    read_seqs: List[str],
    k: int = 15,
) -> Tuple[List[float], List[float], bool]:
    """
    差异变异窗口加权对数似然比（LLR）气泡消歧：
    提取候选路径之间的非共有（差异）k-mer，避免长共同侧翼稀释少数 SNP/Indel 的分差。
    返回: (llr_margins, raw_kmer_scores, used_variant_mode)
    """
    m = len(candidate_seqs)
    raw_scores = [_kmer_score(s, read_seqs, k=k) for s in candidate_seqs]
    if m < 2 or not read_seqs:
        return [0.0] * m, raw_scores, False

    # 剥离所有候选路径完全共享的前后缀，保留差异窗口（左右各留 k-1 上下文）
    min_len = min(len(s) for s in candidate_seqs)
    if min_len < k:
        return [0.0] * m, raw_scores, False

    lcp = 0
    ref0 = candidate_seqs[0]
    while lcp < min_len and all(s[lcp] == ref0[lcp] for s in candidate_seqs[1:]):
        lcp += 1

    lcs = 0
    max_lcs = min_len - lcp
    while lcs < max_lcs and all(s[-1 - lcs] == ref0[-1 - lcs] for s in candidate_seqs[1:]):
        lcs += 1

    ctx_pad = k - 1
    var_start = max(0, lcp - ctx_pad)
    cand_kmer_sets: List[Set[str]] = []
    for s in candidate_seqs:
        var_end = min(len(s), len(s) - lcs + ctx_pad)
        sub = s[var_start:var_end] if var_end > var_start else ""
        if len(sub) >= k:
            cand_kmer_sets.append({sub[i : i + k] for i in range(len(sub) - k + 1)})
        else:
            cand_kmer_sets.append(set())

    # 过滤所有候选共享的 k-mer，仅保留具有区分度的差异位点 k-mer
    shared_all = set.intersection(*cand_kmer_sets) if cand_kmer_sets else set()
    disc_sets = [cs - shared_all for cs in cand_kmer_sets]
    if not any(disc_sets):
        return [0.0] * m, raw_scores, False

    # 统计每条读段对各候选差异 k-mer 的命中率与对数似然比
    read_kmer_sets = [
        {r[i : i + k] for i in range(len(r) - k + 1)}
        for r in read_seqs
        if len(r) >= k
    ]
    if not read_kmer_sets:
        return [0.0] * m, raw_scores, False

    # 平滑二项观测模型：匹配差异 k-mer 记高概率 p_match，错配记错误背景 p_err
    log_odds_match = math.log(0.85 / 0.15)
    total_hits = [0.0] * m
    total_possible = [float(max(1, len(ds))) for ds in disc_sets]
    llr_scores = [0.0] * m
    informative_reads = 0

    for rk in read_kmer_sets:
        per_read_frac = []
        for idx, ds in enumerate(disc_sets):
            if not ds:
                per_read_frac.append(0.0)
                continue
            h_cnt = sum(1 for km in ds if km in rk)
            total_hits[idx] += float(h_cnt)
            per_read_frac.append(h_cnt / float(len(ds)))
        max_f = max(per_read_frac)
        if max_f > 0.0:
            informative_reads += 1
            for idx, f_val in enumerate(per_read_frac):
                llr_scores[idx] += (f_val - 0.5) * log_odds_match

    # 若有效命中差异位点的独立读段不足（多读段场景仅 1 条噪声命中），回退保守全局得分防亚株串扰
    if max(total_hits) <= 0.0 or (len(read_kmer_sets) >= 2 and informative_reads < 2):
        return [0.0] * m, raw_scores, False

    # 将差异命中率与 LLR 合成单调判别分
    comb_scores = [
        llr_scores[idx] + 0.25 * (total_hits[idx] / (total_possible[idx] * float(len(read_kmer_sets))))
        for idx in range(m)
    ]
    return comb_scores, raw_scores, True


def _stitch_pair_micro_overlap(seq_a: str, seq_b: str, est_overlap: int = 0) -> Tuple[str, int, str]:
    """
    微重叠（1..60 bp）精确/轻度容错闭合，防止长读长轻度比对延伸时强插 20 个 N。
    """
    max_ov = min(len(seq_a), len(seq_b), 60)
    if max_ov < 1:
        return "", 0, "no_overlap"

    # 若有长读长给出的重叠估计，优先核验其邻域
    cands: List[int] = []
    if 1 <= est_overlap <= max_ov:
        for delta in (0, -1, 1, -2, 2, -3, 3, -4, 4, -5, 5, -6, 6):
            ov = est_overlap + delta
            if 1 <= ov <= max_ov and ov not in cands:
                cands.append(ov)
    for ov in range(min(max_ov, 35), 4, -1):
        if ov not in cands:
            cands.append(ov)

    for ov in cands:
        if seq_a[-ov:] == seq_b[:ov]:
            # 无估计支撑时要求至少 12 bp 精确重叠以避免随机碰撞
            if (est_overlap > 0 and abs(ov - est_overlap) <= 6) or ov >= 12:
                return seq_a + seq_b[ov:], ov, "micro_exact"

    # 估计重叠 >= 8 bp 时允许至多 1 个错配
    if est_overlap >= 8:
        for ov in cands:
            if ov < 8 or abs(ov - est_overlap) > 5:
                continue
            mm = sum(1 for a, b in zip(seq_a[-ov:], seq_b[:ov]) if a != b)
            if mm <= 1:
                return seq_a + seq_b[ov:], ov, "micro_1mm"

    return "", 0, "no_overlap"


def _stitch_pair_exact(seq_a: str, seq_b: str, dbg_ovlp: int = 0) -> Tuple[str, int, str]:
    """优先使用 dBG 精确 overlap 或快速容错 overlap 无缝拼接两段序列。"""
    if dbg_ovlp > 0 and len(seq_a) >= dbg_ovlp and len(seq_b) >= dbg_ovlp:
        if seq_a[-dbg_ovlp:] == seq_b[:dbg_ovlp]:
            return seq_a + seq_b[dbg_ovlp:], dbg_ovlp, "dbg_exact"
    exact_ov = _find_exact_dbg_overlap(seq_a, seq_b, min_k=25, max_k=150)
    if exact_ov > 0:
        return seq_a + seq_b[exact_ov:], exact_ov, "exact_overlap"
    ovlp, _ed = find_overlap_edlib(seq_a, seq_b, min_overlap=30, max_divergence=0.03)
    if ovlp > 0:
        return seq_a + seq_b[ovlp:], ovlp, "edlib_overlap"
    return "", 0, "no_overlap"


def _find_dbg_paths(
    start: NodeOri,
    goal: NodeOri,
    out_edges: Dict[NodeOri, Dict[NodeOri, int]],
    unitig_dict: Dict[str, str],
    expected_added_bp: int,
    max_hops: int = 12,
    max_paths: int = 16,
    node_copy_limits: Optional[Dict[str, int]] = None,
) -> List[Tuple[NodeOri, ...]]:
    """
    在精确 dBG overlap 图上有界 DFS 查找连接 start -> ... -> goal 的内部路径。
    以预计新增碱基长度与估计整数拷贝数上限（默认至少 3-7 拷贝）共同约束，避免组合爆炸与串联重复截断。
    """
    tol = max(250, int(abs(expected_added_bp) * 0.25) + 150)
    lo = expected_added_bp - tol
    hi = max(tol, expected_added_bp + tol)
    results: List[Tuple[NodeOri, ...]] = []
    # 状态: (node, path_tuple, added_bp_excluding_goal)
    stack: List[Tuple[NodeOri, Tuple[NodeOri, ...], int]] = [(start, (), 0)]
    visited_states = 0
    max_states = 6000

    while stack and len(results) < max_paths and visited_states < max_states:
        node, mid_path, added_bp = stack.pop()
        visited_states += 1
        nbrs = out_edges.get(node)
        if not nbrs:
            continue
        for nxt, ovlp in nbrs.items():
            if nxt == goal:
                net_added = added_bp - ovlp
                if lo <= net_added <= hi or (not mid_path):
                    results.append(mid_path)
                continue
            if len(mid_path) >= max_hops:
                continue
            # 基于估计整数拷贝数放宽重入次数（至少支持 3-7 拷贝串联重复）
            max_copies = 4
            if node_copy_limits is not None:
                max_copies = max(3, min(7, int(node_copy_limits.get(nxt[0], 4))))
            if mid_path.count(nxt) >= max_copies:
                continue
            nxt_len = len(unitig_dict[nxt[0]])
            step_add = nxt_len - ovlp
            new_added = added_bp + step_add
            if new_added > hi + 200:
                continue
            stack.append((nxt, mid_path + (nxt,), new_added))
    return results


def _estimate_node_copy_numbers(
    unitig_meta: Dict[str, Dict[str, Any]],
    ont_depth: Dict[str, float],
    median_depth: float,
) -> Dict[str, int]:
    """根据相对单拷贝中位深度估计每个 unitig 的整数拷贝数上限（钳制在 [3, 7] 之间）。"""
    base = max(1.0, float(median_depth))
    limits: Dict[str, int] = {}
    for name, rec in unitig_meta.items():
        d_raw = rec.get("sr_depth")
        d = float(d_raw) if (d_raw is not None and float(d_raw) > 0.0) else float(ont_depth.get(name, 0.0))
        if d <= 0.0:
            limits[name] = 4
            continue
        est = round(d / base)
        limits[name] = max(3, min(7, int(est)))
    return limits


def _vote_best_mid_path(mid_counter: Counter) -> Tuple[NodeOri, ...]:
    """
    结合完整路径频次与节点/有向边频次顺序加权投票选择最佳 repeat 中间路径，
    替代在低覆盖或长重复下易碎的完整元组众数。
    """
    if not mid_counter:
        return ()
    total_votes = sum(mid_counter.values())
    if total_votes <= 0:
        return ()
    if len(mid_counter) == 1:
        return next(iter(mid_counter.keys()))

    # 快路径：单一完整路径明显占优（支持 >=2 且占总票 >=50%）
    top_path, top_cnt = mid_counter.most_common(1)[0]
    if top_cnt >= 2 and len(top_path) > 0 and top_cnt * 2 >= total_votes:
        return top_path

    # 统计节点频次与相邻有向边频次（含位置顺序归一化）
    node_freq: Counter = Counter()
    edge_freq: Counter = Counter()
    for path, cnt in mid_counter.items():
        if not path:
            continue
        for node in path:
            node_freq[node] += cnt
        for u, v in zip(path, path[1:]):
            edge_freq[(u, v)] += cnt

    best_path: Tuple[NodeOri, ...] = top_path
    best_score = -1.0
    for path, cnt in mid_counter.items():
        direct_norm = cnt / float(total_votes)
        if not path:
            score = direct_norm * 1.25
        else:
            avg_node = sum(node_freq[n] for n in path) / float(len(path) * total_votes)
            if len(path) >= 2:
                avg_edge = sum(edge_freq[(u, v)] for u, v in zip(path, path[1:])) / float((len(path) - 1) * total_votes)
            else:
                avg_edge = 0.0
            # 综合直接路径支持、节点共现支持与相邻顺序一致性（单节点路径无内部边分）
            score = direct_norm * 1.5 + avg_node * 0.6 + avg_edge * 0.6
        if score > best_score or (abs(score - best_score) < 1e-9 and len(path) > len(best_path)):
            best_score = score
            best_path = path
    return best_path


def _materialize_node_path(
    nodes: List[NodeOri],
    unitig_dict: Dict[str, str],
    out_edges: Dict[NodeOri, Dict[NodeOri, int]],
) -> str:
    """将一条确切存在的 dBG 路径拼成完整 DNA 序列（精确扣除每一段 overlap）。"""
    if not nodes:
        return ""
    seq = _oriented_seq(unitig_dict, nodes[0])
    for prev_n, cur_n in zip(nodes, nodes[1:]):
        ovlp = out_edges.get(prev_n, {}).get(cur_n, 0)
        cur_s = _oriented_seq(unitig_dict, cur_n)
        if ovlp > 0 and seq[-ovlp:] == cur_s[:ovlp]:
            seq += cur_s[ovlp:]
        else:
            stitched, _ov, _kind = _stitch_pair_exact(seq, cur_s, dbg_ovlp=ovlp)
            if stitched:
                seq = stitched
            else:
                seq += cur_s
    return seq


def _resolve_gap_with_dbg(
    src_node: NodeOri,
    dst_node: NodeOri,
    unitig_dict: Dict[str, str],
    out_edges: Dict[NodeOri, Dict[NodeOri, int]],
    expected_gap_bp: int,
    read_gap_seqs: List[str],
    node_copy_limits: Optional[Dict[str, int]] = None,
) -> Tuple[Optional[Tuple[NodeOri, ...]], str]:
    """
    尝试用精确 dBG 路径填补 src_node -> dst_node 间隙；
    多条候选路径时使用差异变异窗口加权 LLR 消歧，避免长共同侧翼稀释少数 SNP 分差。
    """
    cand_paths = _find_dbg_paths(
        src_node,
        dst_node,
        out_edges,
        unitig_dict,
        expected_added_bp=expected_gap_bp,
        node_copy_limits=node_copy_limits,
    )
    if not cand_paths:
        return None, "none"
    if len(cand_paths) == 1:
        return cand_paths[0], "dbg_unique"
    if not read_gap_seqs:
        return None, "dbg_ambiguous_no_reads"

    def _materialize_context_seq(cp: Tuple[NodeOri, ...]) -> str:
        full_path = [src_node, *cp, dst_node]
        src_len = len(unitig_dict[src_node[0]])
        dst_len = len(unitig_dict[dst_node[0]])
        raw_full = _materialize_node_path(full_path, unitig_dict, out_edges)
        left_drop = max(0, src_len - 150)
        right_drop = max(0, dst_len - 150)
        end_idx = len(raw_full) - right_drop if right_drop > 0 else len(raw_full)
        if end_idx > left_drop:
            return raw_full[left_drop:end_idx]
        return raw_full

    full_seqs = [_materialize_context_seq(cp) for cp in cand_paths]
    llr_scores, raw_scores, used_var = _score_candidates_variant_llr(full_seqs, read_gap_seqs, k=15)

    if used_var:
        ranked = sorted(
            ((llr_scores[i], raw_scores[i], cand_paths[i]) for i in range(len(cand_paths))),
            key=lambda x: (-x[0], -x[1]),
        )
        # 差异窗口 LLR 明显领先且整体 k-mer 支持有效
        if ranked[0][1] >= 0.15 and (len(ranked) == 1 or ranked[0][0] >= ranked[1][0] + 0.15):
            return ranked[0][2], "dbg_disambiguated_llr"

    scored = sorted(
        ((raw_scores[i], cand_paths[i]) for i in range(len(cand_paths))),
        key=lambda x: -x[0],
    )
    if scored[0][0] >= 0.25 and (len(scored) == 1 or scored[0][0] >= scored[1][0] + 0.03):
        return scored[0][1], "dbg_disambiguated"
    return None, "dbg_ambiguous"


def _racon_consensus_gap(
    gap_seqs: List[str],
    threads: int,
) -> Optional[str]:
    """
    使用多条独立跨越长读段的间隙子序列（中位数 ±20% 滤波）调用 racon 生成共识补洞序列。
    少于 3 条有效序列返回 None；使用任务隔离临时目录并在 finally 清理。
    """
    clean = [s for s in gap_seqs if len(s) >= 20]
    if len(clean) < 3:
        return None
    med_len = median(len(s) for s in clean)
    lo = max(10, int(med_len * 0.80))
    hi = int(med_len * 1.20) + 20
    filtered = [s for s in clean if lo <= len(s) <= hi]
    if len(filtered) < 3:
        return None

    # 选择长度最接近中位数的序列作为初始模板
    filtered.sort(key=lambda s: abs(len(s) - med_len))
    template = filtered[0]
    if len(template) < 60:
        # 极短间隙走多读段多数投票共识，严禁直接返回未经纠错的单条裸 ONT 模板读段
        return _consensus_short_gap(filtered)

    mm2_cmd, mm2_wsl = resolve_tool_runner("minimap2")
    racon_cmd, racon_wsl = resolve_tool_runner("racon")
    if not mm2_cmd or not racon_cmd:
        return None
    use_wsl = mm2_wsl or racon_wsl
    work_win = tempfile.mkdtemp(prefix="ngcs_gap_")
    tmp_slot = make_task_temp_dir("ngcs_gap", use_wsl=use_wsl)
    try:
        tpl_fa = os.path.join(work_win, "tpl.fa")
        rds_fa = os.path.join(work_win, "reads.fa")
        with open(tpl_fa, "w", encoding="utf-8") as ft:
            ft.write(f">gap_tpl\n{template}\n")
        with open(rds_fa, "w", encoding="utf-8") as fr:
            for idx, s in enumerate(filtered[1:25]):
                fr.write(f">r{idx}\n{s}\n")

        cur_tpl = to_exec_path(tpl_fa, use_wsl=use_wsl)
        rds_arg = to_exec_path(rds_fa, use_wsl=use_wsl)
        t_use = max(1, min(threads, 4))
        cur_seq = template
        consensus: Optional[str] = None
        min_accept_len = max(60, int(med_len * 0.50))
        for r_idx in range(2):
            if r_idx > 0:
                tpl_fa_next = os.path.join(work_win, f"tpl_{r_idx}.fa")
                with open(tpl_fa_next, "w", encoding="utf-8") as ft2:
                    ft2.write(f">gap_tpl_{r_idx}\n{cur_seq}\n")
                cur_tpl = to_exec_path(tpl_fa_next, use_wsl=use_wsl)
            paf_iter = f"{tmp_slot}/ov_{r_idx}.paf"
            mm_cmd = [*mm2_cmd, "-x", "map-ont", "-t", str(t_use), "-o", paf_iter, cur_tpl, rds_arg]
            res_mm = _safe_run(mm_cmd, timeout=60)
            if res_mm.returncode != 0:
                if r_idx == 0:
                    return None
                break

            rc_cmd = [*racon_cmd, "-t", str(t_use), rds_arg, paf_iter, cur_tpl]
            res_rc = _safe_run(rc_cmd, timeout=60)
            if res_rc.returncode != 0 or not res_rc.stdout.strip():
                if r_idx == 0:
                    return None
                break

            lines = [ln.strip() for ln in res_rc.stdout.splitlines() if ln.strip() and not ln.startswith(">")]
            cand_cons = "".join(lines).upper()
            if min_accept_len <= len(cand_cons) <= hi:
                consensus = cand_cons
                cur_seq = cand_cons
            else:
                break
        return consensus
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("racon gap consensus failed: %s", exc)
        return None
    finally:
        shutil.rmtree(work_win, ignore_errors=True)
        remove_task_temp_dir(tmp_slot, use_wsl=use_wsl)


def _consensus_short_gap(gap_seqs: List[str]) -> Optional[str]:
    """对 <60bp 极短物理间隙执行高速多数投票共识（无需拉起外部 racon）。"""
    if len(gap_seqs) < 3:
        return None
    lens = [len(s) for s in gap_seqs]
    med_l = round(median(lens))
    if med_l <= 0:
        return ""
    tol = max(2, int(med_l * 0.25))
    near = [s for s in gap_seqs if abs(len(s) - med_l) <= tol]
    if len(near) < 3:
        return None
    mode_l = Counter(len(s) for s in near).most_common(1)[0][0]
    same_len = [s for s in near if len(s) == mode_l]
    pool = same_len if len(same_len) >= 3 else near
    if mode_l <= 0:
        return ""
    out: List[str] = []
    for i in range(mode_l):
        cnt = Counter(s[i] for s in pool if i < len(s) and s[i] in "ACGT")
        if not cnt:
            return None
        base, hits = cnt.most_common(1)[0]
        if hits < max(2, int(0.55 * len(pool))):
            out.append("N")
        else:
            out.append(base)
    res = "".join(out)
    # 若不确定 N 占比过高则放弃伪共识
    if res.count("N") > max(1, int(0.25 * len(res))):
        return None
    return res


def _extract_gap_seqs_from_cache(
    slices: List[Tuple[str, int, int, bool]],
    read_cache: Dict[str, str],
    limit: int = 30,
) -> List[str]:
    out_seqs: List[str] = []
    for rid, st, en, is_rc in slices[:limit]:
        rseq = read_cache.get(rid)
        if not rseq:
            continue
        if st < 0 or en > len(rseq) or en < st:
            continue
        sub = rseq[st:en]
        out_seqs.append(reverse_complement(sub) if is_rc else sub)
    return out_seqs


def _locate_anchor_cut_left_checked(left_buf: str, cons: str, max_flank: int = 600) -> Tuple[int, bool]:
    """在 cons 首部定位 left_buf 尾部精确结束切口，返回 (跳过前缀长度, 是否成功锚定)。"""
    lw = min(len(left_buf), max_flank)
    cw = min(len(cons), max_flank)
    if lw >= 25 and cw >= 25:
        exact_l, _ = find_overlap_edlib(left_buf[-lw:], cons[:cw], min_overlap=25, max_divergence=0.0)
        if exact_l > 0:
            return exact_l, True
    for probe_len in (min(len(left_buf), 120), min(len(left_buf), 60)):
        search_len = min(len(cons), max_flank)
        if probe_len >= 25 and search_len >= probe_len:
            probe = left_buf[-probe_len:]
            max_ed = max(2, int(probe_len * 0.14))
            aln = edlib.align(probe, cons[:search_len], mode="HW", task="locations", k=max_ed)
            raw_ed = aln.get("editDistance", -1) if isinstance(aln, dict) else -1
            locs = aln.get("locations") if isinstance(aln, dict) else None
            if isinstance(raw_ed, int) and 0 <= raw_ed <= max_ed and locs:
                return min(len(cons), int(locs[-1][1]) + 1), True
    if lw >= 25 and cw >= 25:
        cand_l, _ = find_overlap_edlib(left_buf[-lw:], cons[:cw], min_overlap=25, max_divergence=0.08)
        if cand_l > 0:
            return cand_l, True
    return 0, False


def _locate_anchor_cut_left(left_buf: str, cons: str, max_flank: int = 600) -> int:
    """在 cons 首部定位 left_buf 尾部精确结束切口（返回 cons 中应跳过的左侧翼前缀长度）。"""
    cut_l, _ok = _locate_anchor_cut_left_checked(left_buf, cons, max_flank=max_flank)
    return cut_l


def _locate_anchor_cut_right_checked(cons: str, right_seq: str, max_flank: int = 600) -> Tuple[int, int, bool]:
    """在 cons 尾部定位 right_seq 首部起始切口，返回 (cons_keep_end, right_skip_start=0, 是否成功锚定)。"""
    cw = min(len(cons), max_flank)
    rw = min(len(right_seq), max_flank)
    if cw >= 25 and rw >= 25:
        exact_r, _ = find_overlap_edlib(cons[-cw:], right_seq[:rw], min_overlap=25, max_divergence=0.0)
        if exact_r > 0:
            return max(0, len(cons) - exact_r), 0, True
    for probe_len in (min(len(right_seq), 120), min(len(right_seq), 60)):
        search_len = min(len(cons), max_flank)
        if probe_len >= 25 and search_len >= probe_len:
            probe = right_seq[:probe_len]
            tail_off = len(cons) - search_len
            max_ed = max(2, int(probe_len * 0.14))
            aln = edlib.align(probe, cons[tail_off:], mode="HW", task="locations", k=max_ed)
            raw_ed = aln.get("editDistance", -1) if isinstance(aln, dict) else -1
            locs = aln.get("locations") if isinstance(aln, dict) else None
            if isinstance(raw_ed, int) and 0 <= raw_ed <= max_ed and locs:
                return tail_off + int(locs[0][0]), 0, True
    if cw >= 25 and rw >= 25:
        cand_r, _ = find_overlap_edlib(cons[-cw:], right_seq[:rw], min_overlap=25, max_divergence=0.08)
        if cand_r > 0:
            return max(0, len(cons) - cand_r), 0, True
    return len(cons), 0, False


def _locate_anchor_cut_right(cons: str, right_seq: str, max_flank: int = 600) -> Tuple[int, int]:
    """
    在 cons 尾部定位 right_seq 首部的起始切口，始终裁除 cons 右端含错 ONT 侧翼并 100% 保留 0-Indel right_seq。
    返回: (cons_keep_end, right_skip_start=0)
    """
    cons_end, ov_r, _ok = _locate_anchor_cut_right_checked(cons, right_seq, max_flank=max_flank)
    return cons_end, ov_r


def _try_stitch_cons_into_pair(
    left_buf: str,
    cons: str,
    right_seq: str,
    is_last: bool,
    skip_last_anchor: bool,
    already_trimmed: bool = False,
) -> Optional[Tuple[str, int]]:
    """严格检查双侧锚点后缝合共识序列；任一侧锚点失配时返回 None 防止未裁侧翼造成巨型插入。"""
    if already_trimmed:
        if is_last and skip_last_anchor:
            return left_buf + cons, 0
        return left_buf + cons + right_seq, 0
    if not cons:
        return None
    ov_l, ok_l = _locate_anchor_cut_left_checked(left_buf, cons, max_flank=600)
    cons_end, ov_r, ok_r = _locate_anchor_cut_right_checked(cons, right_seq, max_flank=600)
    if not (ok_l and ok_r):
        return None
    if cons_end < ov_l:
        est_ov = ov_l - cons_end
        micro_st, micro_ov, _ = _stitch_pair_micro_overlap(left_buf, right_seq, est_overlap=est_ov)
        if micro_st:
            return (left_buf, micro_ov) if (is_last and skip_last_anchor) else (micro_st, 0)
        body = ""
    else:
        body = cons[ov_l:cons_end]
    if is_last and skip_last_anchor:
        return left_buf + body, ov_r
    return left_buf + body + right_seq[ov_r:], 0


def _stitch_cons_into_pair(
    left_buf: str,
    cons: str,
    right_seq: str,
    is_last: bool,
    skip_last_anchor: bool,
    already_trimmed: bool = False,
) -> Tuple[str, int]:
    """将侧翼锚定共识补洞序列与左右短读锚点精确对齐修剪边界后无缝缝合，消除硬接缝 Indel 与侧翼污染。"""
    res = _try_stitch_cons_into_pair(
        left_buf, cons, right_seq, is_last, skip_last_anchor, already_trimmed=already_trimmed
    )
    if res is not None:
        return res
    n_pad = "N" * 20
    if is_last and skip_last_anchor:
        return left_buf + n_pad, 0
    return left_buf + n_pad + right_seq, 0


def _expand_edge_chain(
    node_chain: List[NodeOri],
    best_mid: Tuple[NodeOri, ...],
    med_gap: int,
    unitig_dict: Dict[str, str],
    out_edges: Dict[NodeOri, Dict[NodeOri, int]],
    edge_gap_seqs: List[str],
    stats: Dict[str, Any],
    node_copy_limits: Optional[Dict[str, int]],
) -> Tuple[List[NodeOri], List[NodeOri]]:
    """对节点链中未直接精确衔接的相邻跳执行 dBG 多跳补全（含拷贝数上限与 LLR 气泡消歧）。"""
    expanded_chain: List[NodeOri] = [node_chain[0]]
    all_reused: List[NodeOri] = []
    for i in range(len(node_chain) - 1):
        u_a = node_chain[i]
        u_b = node_chain[i + 1]
        seq_a = _oriented_seq(unitig_dict, u_a)
        seq_b = _oriented_seq(unitig_dict, u_b)
        dbg_ov = out_edges.get(u_a, {}).get(u_b, 0)
        stitched_test, _ov, _kind = _stitch_pair_exact(seq_a, seq_b, dbg_ovlp=dbg_ov)
        if not stitched_test:
            if len(node_chain) == 2:
                est_gap = med_gap
            else:
                sum_mid = 0
                for m_idx, mn in enumerate(best_mid):
                    mlen = len(unitig_dict[mn[0]])
                    ov_prev = out_edges.get(node_chain[m_idx], {}).get(mn, 55)
                    sum_mid += max(1, mlen - ov_prev)
                est_gap = max(0, med_gap - sum_mid)
            dbg_mid, _dbg_kind = _resolve_gap_with_dbg(
                u_a,
                u_b,
                unitig_dict,
                out_edges,
                expected_gap_bp=est_gap,
                read_gap_seqs=edge_gap_seqs,
                node_copy_limits=node_copy_limits,
            )
            if dbg_mid is not None:
                expanded_chain.extend(dbg_mid)
                all_reused.extend(dbg_mid)
                stats["dbg_path_filled_hops"] += len(dbg_mid) + 1
        expanded_chain.append(u_b)
    all_reused.extend(best_mid)
    return expanded_chain, all_reused


def _fill_subgap_with_reads(
    use_seqs: List[str],
    est_bp: int,
    threads: int,
    stats: Dict[str, Any],
    enable_racon: bool,
    left_anchor: str = "",
    right_anchor: str = "",
) -> Tuple[Optional[str], bool]:
    """基于携带左右锚点侧翼的长读切片执行短间隙剥离投票或 racon 共识，返回 (序列, 是否已剥离侧翼)。"""
    if len(use_seqs) < 3:
        return None, False
    sub_med = round(median(len(s) for s in use_seqs))
    if sub_med == 0 and abs(est_bp) <= 2:
        return "", True
    # 针对 <60 bp 短物理间隙：先在单读段上剥离左右锚点侧翼，直接走零外部进程多数投票
    if -15 <= est_bp < 60 and left_anchor and right_anchor:
        trimmed_gaps: List[str] = []
        for s in use_seqs:
            cl = _locate_anchor_cut_left(left_anchor, s, max_flank=450)
            cr, _ = _locate_anchor_cut_right(s, right_anchor, max_flank=450)
            if cl > 0 and cr < len(s) and 0 <= (cr - cl) < 60:
                trimmed_gaps.append(s[cl:cr])
        if len(trimmed_gaps) >= 3:
            short_t = _consensus_short_gap(trimmed_gaps)
            if short_t is not None and "N" not in short_t:
                stats["short_consensus_gaps_filled"] = stats.get("short_consensus_gaps_filled", 0) + 1
                return short_t, True
    if enable_racon and sub_med >= 60:
        cons = _racon_consensus_gap(use_seqs, threads=threads)
        if cons:
            stats["racon_consensus_gaps_filled"] += 1
            return cons, False
    if 0 < sub_med < 60:
        short_c = _consensus_short_gap(use_seqs)
        if short_c is not None and "N" not in short_c:
            stats["short_consensus_gaps_filled"] = stats.get("short_consensus_gaps_filled", 0) + 1
            return short_c, False
    if enable_racon and sub_med >= 40:
        cons = _racon_consensus_gap(use_seqs, threads=threads)
        if cons:
            stats["racon_consensus_gaps_filled"] += 1
            return cons, False
    return None, False


def _append_gap_hop(
    cur_buf: str,
    seq_b: str,
    u_a: NodeOri,
    u_b: NodeOri,
    *,
    dbg_ov: int,
    cur_est_gap: int,
    med_gap: int,
    is_last: bool,
    skip_last_anchor: bool,
    sub_seqs: List[str],
    threads: int,
    stats: Dict[str, Any],
    enable_racon: bool,
) -> Tuple[str, int, bool]:
    """拼接单跳相邻节点：依次尝试精确重叠、微重叠闭合、侧翼锚定共识，最后诚实填 N。"""
    del u_a, u_b
    stitched, ov_used, _kind = _stitch_pair_exact(cur_buf, seq_b, dbg_ovlp=dbg_ov)
    if stitched:
        return (cur_buf, ov_used, False) if (is_last and skip_last_anchor) else (stitched, 0, False)

    if cur_est_gap <= 0:
        micro_st, micro_ov, _ = _stitch_pair_micro_overlap(cur_buf, seq_b, est_overlap=max(0, -cur_est_gap))
        if micro_st:
            stats["micro_overlap_closed"] = stats.get("micro_overlap_closed", 0) + 1
            return (cur_buf, micro_ov, False) if (is_last and skip_last_anchor) else (micro_st, 0, False)

    cons, is_trimmed = _fill_subgap_with_reads(
        sub_seqs, cur_est_gap, threads, stats, enable_racon, left_anchor=cur_buf, right_anchor=seq_b
    )
    if cons is not None:
        stitched_cons = _try_stitch_cons_into_pair(
            cur_buf, cons, seq_b, is_last, skip_last_anchor, already_trimmed=is_trimmed
        )
        if stitched_cons is not None:
            joined, dst_trim_c = stitched_cons
            return joined, (dst_trim_c if (is_last and skip_last_anchor) else 0), False

    micro_fb, micro_fb_ov, _ = _stitch_pair_micro_overlap(cur_buf, seq_b, est_overlap=0)
    if micro_fb:
        stats["micro_overlap_closed"] = stats.get("micro_overlap_closed", 0) + 1
        return (cur_buf, micro_fb_ov, False) if (is_last and skip_last_anchor) else (micro_fb, 0, False)

    n_len = max(10, min(med_gap, 200)) if med_gap > 0 else 20
    pad = "N" * n_len
    if is_last and skip_last_anchor:
        return cur_buf + pad, 0, True
    return cur_buf + pad + seq_b, 0, True


def _select_edge_with_consensus(
    pair_key: Tuple[NodeOri, NodeOri],
    transition_midpaths: Dict[Tuple[NodeOri, NodeOri], Counter],
    transition_gaps: Dict[Tuple[NodeOri, NodeOri], Dict[str, int]],
    transition_gap_slices: Dict[Tuple[NodeOri, NodeOri], List[Tuple[str, int, int, bool]]],
    pair_gap_slices: Dict[Tuple[NodeOri, NodeOri], List[Tuple[str, int, int, bool]]],
    read_cache: Dict[str, str],
    unitig_dict: Dict[str, str],
    out_edges: Dict[NodeOri, Dict[NodeOri, int]],
    threads: int,
    stats: Dict[str, Any],
    enable_racon: bool = True,
    skip_first_anchor: bool = True,
    skip_last_anchor: bool = True,
    node_copy_limits: Optional[Dict[str, int]] = None,
) -> Tuple[str, List[NodeOri], int]:
    """
    构造两个唯一锚点 (L, sL) -> (R, sR) 之间的完整过渡序列。
    优先使用节点/顺序加权投票 repeat mid_path + 精确 dBG 多跳寻路（支持 3-7 拷贝与差异窗口 LLR 消歧），
    缺失或负间隙/微重叠时优先精确微重叠闭合或侧翼锚定 racon 共识补洞；
    无充分跨越读段 (<3 条有效) 时诚实返回科学 N 占位。
    """
    src, dst = pair_key
    gap_map = transition_gaps.get(pair_key, {})
    med_gap = int(median(gap_map.values())) if gap_map else 0
    best_mid = _vote_best_mid_path(transition_midpaths.get(pair_key, Counter()))
    edge_gap_seqs = _extract_gap_seqs_from_cache(transition_gap_slices.get(pair_key, []), read_cache)

    expanded_chain, all_reused = _expand_edge_chain(
        [src] + list(best_mid) + [dst],
        best_mid,
        med_gap,
        unitig_dict,
        out_edges,
        edge_gap_seqs,
        stats,
        node_copy_limits,
    )

    cur_buf = _oriented_seq(unitig_dict, expanded_chain[0])
    start_len = len(cur_buf)
    dst_trim = 0
    subgap_failed = False

    for idx in range(len(expanded_chain) - 1):
        u_a = expanded_chain[idx]
        u_b = expanded_chain[idx + 1]
        is_last = idx == len(expanded_chain) - 2
        seq_b = _oriented_seq(unitig_dict, u_b)
        sub_seqs = _extract_gap_seqs_from_cache(pair_gap_slices.get((u_a, u_b), []), read_cache)
        use_seqs = sub_seqs if len(sub_seqs) >= 3 else (edge_gap_seqs if len(expanded_chain) == 2 else [])
        cur_buf, dst_trim, failed_hop = _append_gap_hop(
            cur_buf,
            seq_b,
            u_a,
            u_b,
            dbg_ov=out_edges.get(u_a, {}).get(u_b, 0),
            cur_est_gap=(med_gap if len(expanded_chain) == 2 else 0),
            med_gap=med_gap,
            is_last=is_last,
            skip_last_anchor=skip_last_anchor,
            sub_seqs=use_seqs,
            threads=threads,
            stats=stats,
            enable_racon=enable_racon,
        )
        subgap_failed = subgap_failed or failed_hop

    # 严禁在多跳短读 repeat 链（len(expanded_chain) > 2）因局部单缝失败时用 ONT 共识整段覆写 0-Indel 短读链
    if subgap_failed:
        stats["honest_n_gaps_left"] += 1

    middle_seq = cur_buf[start_len:] if skip_first_anchor else cur_buf
    return middle_seq, all_reused, dst_trim


def _merge_transition_edge(
    dst_map: Dict[NodeOri, Dict[NodeOri, Set[str]]],
    mid_map: Dict[Tuple[NodeOri, NodeOri], Counter],
    gap_map: Dict[Tuple[NodeOri, NodeOri], Dict[str, int]],
    slice_map: Dict[Tuple[NodeOri, NodeOri], List[Tuple[str, int, int, bool]]],
    src: NodeOri,
    dst: NodeOri,
    mid_path: Tuple[NodeOri, ...],
    r_id: str,
    gap_d: int,
    q_slice: Tuple[int, int],
) -> None:
    """向过渡图登记一条有向跨越证据及其严格反向互补对称边。"""
    dst_map[src][dst].add(r_id)
    mid_map[(src, dst)][mid_path] += 1
    gap_map[(src, dst)][r_id] = gap_d
    if q_slice[1] >= q_slice[0] and len(slice_map[(src, dst)]) < 35:
        slice_map[(src, dst)].append((r_id, q_slice[0], q_slice[1], False))

    rc_src = _rc_node(dst)
    rc_dst = _rc_node(src)
    rc_mid = _rc_path(mid_path)
    dst_map[rc_src][rc_dst].add(r_id)
    mid_map[(rc_src, rc_dst)][rc_mid] += 1
    gap_map[(rc_src, rc_dst)][r_id] = gap_d
    if q_slice[1] >= q_slice[0] and len(slice_map[(rc_src, rc_dst)]) < 35:
        slice_map[(rc_src, rc_dst)].append((r_id, q_slice[0], q_slice[1], True))


def _compute_component_median_depths(
    records: List[Dict[str, Any]],
    out_edges: Dict[NodeOri, Dict[NodeOri, int]],
    in_edges: Dict[NodeOri, Dict[NodeOri, int]],
    read_pair_adj: Dict[NodeOri, Set[NodeOri]],
    read_in_adj: Dict[NodeOri, Set[NodeOri]],
    ont_depth: Dict[str, float],
    global_median_depth: float,
) -> Tuple[Dict[str, float], Dict[str, int]]:
    """按无向连通分量独立估算加权中位深度（忽略 <300bp 碎片；代表长度不足时回退全局中位数）。"""
    rec_by_name: Dict[str, Dict[str, Any]] = {r["name"]: r for r in records}
    undir_adj: Dict[str, Set[str]] = defaultdict(set)

    def _link_pair(a_name: str, b_name: str) -> None:
        if a_name != b_name and a_name in rec_by_name and b_name in rec_by_name:
            undir_adj[a_name].add(b_name)
            undir_adj[b_name].add(a_name)

    for src, dsts in out_edges.items():
        for dst in dsts:
            _link_pair(src[0], dst[0])
    for dst, srcs in in_edges.items():
        for src in srcs:
            _link_pair(src[0], dst[0])
    for src, dsts in read_pair_adj.items():
        for dst in dsts:
            _link_pair(src[0], dst[0])
    for dst, srcs in read_in_adj.items():
        for src in srcs:
            _link_pair(src[0], dst[0])

    visited: Set[str] = set()
    comp_median_map: Dict[str, float] = {}
    comp_size_map: Dict[str, int] = {}

    for start_name in rec_by_name:
        if start_name in visited:
            continue
        comp: List[str] = []
        stack = [start_name]
        visited.add(start_name)
        while stack:
            cur = stack.pop()
            comp.append(cur)
            for nb in undir_adj.get(cur, ()):
                if nb not in visited:
                    visited.add(nb)
                    stack.append(nb)

        # 过滤 <300bp 碎片，计算分量内部长度加权中位深度
        pool: List[Tuple[float, int]] = []
        long_total_len = 0
        max_node_len = 0
        for n in comp:
            r = rec_by_name[n]
            length = r["length"]
            if length > max_node_len:
                max_node_len = length
            if length < 300:
                continue
            d = r["sr_depth"] if (r["sr_depth"] is not None and r["sr_depth"] > 0) else ont_depth.get(n, 0.0)
            if d > 0:
                pool.append((d, length))
                long_total_len += length

        has_enough_rep = (
            bool(pool)
            and (long_total_len >= 5000 or max_node_len >= 3000 or (len(pool) >= 2 and long_total_len >= 3000))
        )
        if has_enough_rep:
            pool.sort(key=lambda x: x[0])
            half_w = sum(w for _, w in pool) / 2.0
            acc = 0.0
            comp_med = pool[-1][0]
            for d_val, w_val in pool:
                acc += w_val
                if acc >= half_w:
                    comp_med = d_val
                    break
        else:
            comp_med = global_median_depth

        c_size = len(comp)
        for n in comp:
            comp_median_map[n] = comp_med
            comp_size_map[n] = c_size

    return comp_median_map, comp_size_map


def _build_repeat_and_unique_sets(
    records: List[Dict[str, Any]],
    out_edges: Dict[NodeOri, Dict[NodeOri, int]],
    in_edges: Dict[NodeOri, Dict[NodeOri, int]],
    ont_depth: Dict[str, float],
    circular_spanning: Dict[str, Set[str]],
    read_pair_adj: Dict[NodeOri, Set[NodeOri]],
    read_in_adj: Dict[NodeOri, Set[NodeOri]],
) -> Tuple[Set[str], Set[str], Set[str], float]:
    """
    按连通分量独立基线深度自动分类节点为：
      - independent_circular: 短读长已确认闭环且无外部强冲突的独立质粒/噬菌体；
      - repeat_nodes: 相对所属分量高拷贝（>=1.75x 分量中位深度）且满足拓扑分叉或短重复特征的 unitig；
      - unique_nodes: 可作为长读长桥接锚点的唯一侧翼 unitig。
    """
    median_depth = _weighted_median_depth(records, ont_depth)
    comp_median_map, comp_size_map = _compute_component_median_depths(
        records=records,
        out_edges=out_edges,
        in_edges=in_edges,
        read_pair_adj=read_pair_adj,
        read_in_adj=read_in_adj,
        ont_depth=ont_depth,
        global_median_depth=median_depth,
    )
    repeat_nodes: Set[str] = set()
    independent_circular: Set[str] = set()
    unique_nodes: Set[str] = set()

    rec_by_name_all: Dict[str, Dict[str, Any]] = {rec_i["name"]: rec_i for rec_i in records}

    def _node_depth(nm: str) -> float:
        ri = rec_by_name_all.get(nm)
        if ri is None:
            return 0.0
        return float(ri["sr_depth"]) if (ri["sr_depth"] is not None and ri["sr_depth"] > 0) else float(ont_depth.get(nm, 0.0))

    for r in records:
        name = r["name"]
        length = r["length"]
        sr_circ = r["sr_circular"]
        depth = r["sr_depth"] if (r["sr_depth"] is not None and r["sr_depth"] > 0) else ont_depth.get(name, 0.0)
        base_depth = comp_median_map.get(name, median_depth)
        span_cnt = len(circular_spanning.get(name, set()))

        dbg_out_max = max(len(out_edges.get((name, "+"), {})), len(out_edges.get((name, "-"), {})))
        dbg_in_max = max(len(in_edges.get((name, "+"), {})), len(in_edges.get((name, "-"), {})))
        lr_out_max = max(len(read_pair_adj.get((name, "+"), set())), len(read_pair_adj.get((name, "-"), set())))
        lr_in_max = max(len(read_in_adj.get((name, "+"), set())), len(read_in_adj.get((name, "-"), set())))
        dbg_deg = (
            len(out_edges.get((name, "+"), {}))
            + len(in_edges.get((name, "+"), {}))
            + len(out_edges.get((name, "-"), {}))
            + len(in_edges.get((name, "-"), {}))
        )
        lr_deg = (
            len(read_pair_adj.get((name, "+"), set()))
            + len(read_in_adj.get((name, "+"), set()))
            + len(read_pair_adj.get((name, "-"), set()))
            + len(read_in_adj.get((name, "-"), set()))
        )

        # 独立闭环分子保护（例如 50kb plasmid1, 45kb phage_a, 60kb phage_b）
        if sr_circ and length >= 2000 and (dbg_deg == 0 or span_cnt >= 3):
            independent_circular.add(name)
            unique_nodes.add(name)
            continue

        dbg_branch = (dbg_out_max >= 2) or (dbg_in_max >= 2)
        lr_branch = (lr_out_max >= 2) or (lr_in_max >= 2)
        both_deg_ge2 = (dbg_out_max >= 2 and dbg_in_max >= 2) or (lr_out_max >= 2 and lr_in_max >= 2)
        is_solo_long = comp_size_map.get(name, 1) == 1 and length >= 2000 and dbg_deg == 0 and lr_deg == 0

        # 基于所属分量相对拷贝数判定重复，避免独立高拷贝质粒/噬菌体被误标为宿主重复
        high_depth = False
        if not is_solo_long:
            if base_depth >= 5.0 and depth >= 1.75 * base_depth:
                if both_deg_ge2 or dbg_branch or lr_branch or length <= 1500:
                    high_depth = True
            elif (
                (base_depth >= 5.0 and length <= 1500 and depth >= 1.32 * base_depth and (dbg_branch or lr_branch))
                or (base_depth >= 0.5 and depth >= 2.2 * base_depth and dbg_deg >= 2)
            ):
                high_depth = True

        # Kirchhoff 双侧流守恒识别大型共享重复节点（如 host 40x + phage_c 25x = 65x 共享 25 kb 前噬菌体）
        kirchhoff_repeat = False
        if (dbg_out_max >= 2 and dbg_in_max >= 2) or (lr_out_max >= 2 and lr_in_max >= 2):
            in_nbrs = {
                nb[0] for s in ("+", "-") for nb in in_edges.get((name, s), {}) if nb[0] != name
            } | {
                nb[0] for s in ("+", "-") for nb in read_in_adj.get((name, s), set()) if nb[0] != name
            }
            out_nbrs = {
                nb[0] for s in ("+", "-") for nb in out_edges.get((name, s), {}) if nb[0] != name
            } | {
                nb[0] for s in ("+", "-") for nb in read_pair_adj.get((name, s), set()) if nb[0] != name
            }
            in_depths = [_node_depth(nb) for nb in in_nbrs if _node_depth(nb) > 0.0]
            out_depths = [_node_depth(nb) for nb in out_nbrs if _node_depth(nb) > 0.0]
            if len(in_depths) >= 2 and len(out_depths) >= 2 and depth > 0.0:
                sum_in = sum(in_depths)
                sum_out = sum(out_depths)
                max_nbr = max(max(in_depths), max(out_depths))
                if depth >= 0.70 * min(sum_in, sum_out) and depth >= 1.30 * max_nbr:
                    kirchhoff_repeat = True

        # 高深度孤立长 unitig（>=20kb 且无 dBG/LR 双向分叉）不因高深度误判为 repeat
        if high_depth and length >= 20000 and not dbg_branch and not lr_branch and not kirchhoff_repeat:
            high_depth = False
        if kirchhoff_repeat or high_depth or (dbg_branch and length <= 15000) or (lr_branch and length <= 12000 and depth >= 1.35 * base_depth):
            repeat_nodes.add(name)
        else:
            unique_nodes.add(name)

    return unique_nodes, repeat_nodes, independent_circular, median_depth


def _map_and_parse_unitig_paf(
    active_unitigs_fa: str,
    ont_fq: str,
    unitig_dict: Dict[str, str],
    threads: int,
) -> Tuple[Dict[str, List[Dict[str, Any]]], Dict[str, Dict[str, Any]]]:
    """安全调用 minimap2（无 shell=True，任务隔离临时目录）并解析 PAF 过滤低质噪音。"""
    mm2_cmd, use_wsl = resolve_tool_runner("minimap2")
    host_tmp_dir = tempfile.mkdtemp(prefix="ngcs_hyb_")
    wsl_tmp_dir = make_task_temp_dir("ngcs_hyb", use_wsl=True) if use_wsl else ""
    paf_local = os.path.join(host_tmp_dir, "unitig_bridge.paf")
    paf_out = f"{wsl_tmp_dir}/unitig_bridge.paf" if use_wsl else paf_local

    read_bridges: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    unitig_stats: Dict[str, Dict[str, Any]] = {
        name: {"mapped_bases": 0, "read_count": 0, "length": len(seq)}
        for name, seq in unitig_dict.items()
    }
    try:
        if not mm2_cmd:
            logger.warning("minimap2 not found natively or in WSL")
            return read_bridges, unitig_stats
        mm_cmd = [
            *mm2_cmd, "-x", "map-ont", "-c", "-t", str(threads), "-o", paf_out,
            to_exec_path(active_unitigs_fa, use_wsl=use_wsl),
            to_exec_path(ont_fq, use_wsl=use_wsl),
        ]
        mm_res = _safe_run(mm_cmd, timeout=600)
        if use_wsl and mm_res.returncode == 0 and not os.path.exists(paf_local):
            copy_from_wsl(paf_out, paf_local)
        if mm_res.returncode != 0:
            logger.error("minimap2 exited with rc=%s stderr=%s; aborting PAF parse", mm_res.returncode, mm_res.stderr[-400:])
            return read_bridges, unitig_stats
        if os.path.exists(paf_local):
            malformed_rows = 0
            with open(paf_local, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    parts = line.rstrip("\r\n").split("\t")
                    if len(parts) < 12 or parts[5] not in unitig_dict:
                        continue
                    t_name = parts[5]
                    try:
                        q_len, q_st, q_en, strand = int(parts[1]), int(parts[2]), int(parts[3]), parts[4]
                        t_len, t_st, t_en, nmatch, aln_len, mapq = (
                            int(parts[6]), int(parts[7]), int(parts[8]),
                            int(parts[9]), int(parts[10]), int(parts[11]),
                        )
                    except ValueError as exc:
                        malformed_rows += 1
                        if malformed_rows <= 5:
                            logger.warning("Skipping malformed PAF line for target=%s: %s", t_name, exc)
                        continue
                    unitig_stats[t_name]["mapped_bases"] += aln_len
                    unitig_stats[t_name]["read_count"] += 1
                    unitig_stats[t_name]["length"] = t_len
                    has_cigar = False
                    tp_tag = ""
                    as_score = 0
                    dv_val = -1.0
                    for tok in parts[12:]:
                        if tok.startswith("cg:Z:"):
                            has_cigar = True
                        elif tok.startswith("tp:A:"):
                            tp_tag = tok[5:]
                        elif tok.startswith("AS:i:"):
                            try:
                                as_score = int(tok[5:])
                            except ValueError:
                                as_score = 0
                        elif tok.startswith("dv:f:"):
                            try:
                                dv_val = float(tok[5:])
                            except ValueError:
                                dv_val = -1.0
                    # 过滤 minimap2 次级比对，杜绝低相似旁系/亚株串扰
                    if tp_tag == "S":
                        continue
                    min_ident = 0.80 if has_cigar else 0.55
                    min_ident_edge = 0.85 if has_cigar else 0.60
                    ident = nmatch / max(1, aln_len)
                    if t_len >= 1000:
                        ok = aln_len >= 350 and ident >= min_ident and (
                            mapq >= 10 or aln_len >= 0.60 * t_len or (
                                (t_st <= 150 or t_en >= t_len - 150) and aln_len >= 0.45 * min(t_len, q_len) and ident >= min_ident_edge
                            )
                        )
                    elif t_len >= 500:
                        ok = aln_len >= max(100, int(0.60 * t_len)) and ident >= min_ident
                    else:
                        # 短读极端破碎场景保留有意义的 <500bp 节点命中，支持亚株气泡串接
                        min_aln_short = max(60, int(0.55 * t_len)) if t_len >= 60 else max(40, int(0.85 * t_len))
                        min_ident_short = 0.75 if has_cigar else 0.55
                        ok = t_len >= 40 and aln_len >= min_aln_short and ident >= min_ident_short
                    if ok:
                        read_bridges[parts[0]].append({
                            "q_st": q_st, "q_en": q_en, "q_len": q_len,
                            "target": t_name, "strand": strand, "t_len": t_len,
                            "t_st": t_st, "t_en": t_en, "nmatch": nmatch, "aln_len": aln_len, "mapq": mapq,
                            "is_primary": tp_tag != "S", "as_score": as_score, "dv": dv_val,
                        })
    finally:
        shutil.rmtree(host_tmp_dir, ignore_errors=True)
        if use_wsl and wsl_tmp_dir:
            remove_task_temp_dir(wsl_tmp_dir, use_wsl=True)
    return read_bridges, unitig_stats


def _build_clean_chains_and_adj(read_bridges: Dict[str, List[Dict[str, Any]]]):
    clean_chains: List[Tuple[str, List[Dict[str, Any]]]] = []
    circular_spanning_reads: Dict[str, Set[str]] = defaultdict(set)
    read_out_adj: Dict[NodeOri, Set[NodeOri]] = defaultdict(set)
    read_in_adj: Dict[NodeOri, Set[NodeOri]] = defaultdict(set)
    hairpin_splits_total = 0
    for r_id, raw_hits in read_bridges.items():
        sub_chains, n_splits = _split_hairpin_chain(_dedup_contained_hits(raw_hits))
        hairpin_splits_total += n_splits
        for ch in sub_chains:
            if not ch:
                continue
            clean_chains.append((r_id, ch))
            by_t: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
            for h in ch:
                by_t[h["target"]].append(h)
            for t_name, thits in by_t.items():
                if len(thits) >= 2:
                    t_len = thits[0]["t_len"]
                    flank = max(2500, int(t_len * 0.05))
                    for a, b in zip(thits, thits[1:]):
                        if a["strand"] == b["strand"] and (
                            (a["strand"] == "+" and a["t_en"] >= t_len - flank and b["t_st"] <= flank)
                            or (a["strand"] == "-" and a["t_st"] <= flank and b["t_en"] >= t_len - flank)
                        ):
                            circular_spanning_reads[t_name].add(r_id)
            for h1, h2 in zip(ch, ch[1:]):
                if h1["target"] != h2["target"] and _at_oriented_end(h1, "exit") and _at_oriented_end(h2, "entry"):
                    n1, n2 = (h1["target"], h1["strand"]), (h2["target"], h2["strand"])
                    read_out_adj[n1].add(n2)
                    read_in_adj[n2].add(n1)
                    rc1, rc2 = _rc_node(n2), _rc_node(n1)
                    read_out_adj[rc1].add(rc2)
                    read_in_adj[rc2].add(rc1)
    return clean_chains, circular_spanning_reads, read_out_adj, read_in_adj, hairpin_splits_total


def _anchored_gap_slice(
    h1: Dict[str, Any],
    h2: Dict[str, Any],
    anchor_flank_bp: int = 300,
) -> Optional[Tuple[int, int]]:
    """
    计算包含左右固定短读锚点侧翼（最多各 300 bp）的长读补洞切片区间。
    兼容微重叠或轻度比对延伸造成的负间隙（raw_gap >= -500），避免误弃跨缝证据。
    """
    raw_gap = int(h2["q_st"]) - int(h1["q_en"])
    if raw_gap < -500 or raw_gap > 50000:
        return None
    left_flank = min(anchor_flank_bp, max(0, int(h1["q_en"]) - int(h1["q_st"])))
    right_flank = min(anchor_flank_bp, max(0, int(h2["q_en"]) - int(h2["q_st"])))
    q_len = int(h2.get("q_len") or max(int(h1["q_en"]), int(h2["q_en"])))
    anc_st = max(0, min(int(h1["q_en"]), int(h2["q_st"])) - left_flank)
    anc_en = min(q_len, max(int(h1["q_en"]), int(h2["q_st"])) + right_flank)
    if anc_en <= anc_st:
        return None
    return (anc_st, anc_en)


def _is_bridge_depth_compatible(
    src: NodeOri,
    dst: NodeOri,
    sup: int,
    unitig_meta: Optional[Dict[str, Dict[str, Any]]],
    out_edges: Optional[Dict[NodeOri, Dict[NodeOri, int]]],
) -> bool:
    """防止无 dBG 边且支持度偏低 (<5) 的跨丰度误桥接（如 A1 40x <-> A2 15x 或 B 6x）。"""
    if sup >= 5 or unitig_meta is None:
        return True
    if out_edges is not None and dst in out_edges.get(src, {}):
        return True
    ra = unitig_meta.get(src[0])
    rb = unitig_meta.get(dst[0])
    if not ra or not rb:
        return True
    if int(ra.get("length", 0)) < 3000 or int(rb.get("length", 0)) < 3000:
        return True
    da = float(ra.get("sr_depth") or 0.0)
    db = float(rb.get("sr_depth") or 0.0)
    if da <= 0.0 or db <= 0.0:
        return True
    return (max(da, db) / min(da, db)) < 2.2


def _solve_hybrid_bridges(
    clean_chains,
    unique_nodes,
    repeat_nodes,
    independent_circular,
    circular_spanning_reads,
    unitig_dict,
    unitig_meta: Optional[Dict[str, Dict[str, Any]]] = None,
    out_edges: Optional[Dict[NodeOri, Dict[NodeOri, int]]] = None,
):
    def _collect_transitions():
        t_reads: Dict[NodeOri, Dict[NodeOri, Set[str]]] = defaultdict(lambda: defaultdict(set))
        t_mids: Dict[Tuple[NodeOri, NodeOri], Counter] = defaultdict(Counter)
        t_gaps: Dict[Tuple[NodeOri, NodeOri], Dict[str, int]] = defaultdict(dict)
        t_slices: Dict[Tuple[NodeOri, NodeOri], List[Tuple[str, int, int, bool]]] = defaultdict(list)
        for r_id, ch in clean_chains:
            anchor_indices = [
                idx for idx, h in enumerate(ch)
                if h["target"] in unique_nodes and h["target"] not in independent_circular
            ]
            for pos_a, pos_b in zip(anchor_indices, anchor_indices[1:]):
                h1, h2 = ch[pos_a], ch[pos_b]
                u1, s1, u2, s2 = h1["target"], h1["strand"], h2["target"], h2["strand"]
                anc_sl = _anchored_gap_slice(h1, h2, anchor_flank_bp=300)
                q_slice = anc_sl if anc_sl is not None else (int(h1["q_en"]), int(h2["q_st"]))
                if u1 == u2:
                    mid_hits = ch[pos_a + 1 : pos_b]
                    if s1 == s2 and _at_oriented_end(h1, "exit") and _at_oriented_end(h2, "entry"):
                        circular_spanning_reads[u1].add(r_id)
                        if mid_hits:
                            _merge_transition_edge(
                                t_reads, t_mids, t_gaps, t_slices,
                                (u1, s1), (u2, s2), tuple((mh["target"], mh["strand"]) for mh in mid_hits),
                                r_id, int(h2["q_st"]) - int(h1["q_en"]), q_slice,
                            )
                    continue
                mid_hits = ch[pos_a + 1 : pos_b]
                end_ok = is_terminal_bridge(h1, h2) if not mid_hits else (_at_oriented_end(h1, "exit") and _at_oriented_end(h2, "entry"))
                if end_ok:
                    _merge_transition_edge(
                        t_reads, t_mids, t_gaps, t_slices,
                        (u1, s1), (u2, s2), tuple((mh["target"], mh["strand"]) for mh in mid_hits),
                        r_id, int(h2["q_st"]) - int(h1["q_en"]), q_slice,
                    )
        return t_mids, t_gaps, t_slices, {src: {dst: len(rids) for dst, rids in dsts.items()} for src, dsts in t_reads.items()}

    promoted_repeats = 0
    for _round in range(6):
        transition_midpaths, transition_gaps, transition_gap_slices, transitions = _collect_transitions()
        to_promote = {
            u for u in unique_nodes
            if u not in independent_circular and len(unitig_dict[u]) <= 3000 and (
                any(sum(1 for v in transitions.get((u, s), {}).values() if v >= 3) >= 2 for s in ("+", "-"))
                or any(sum(1 for dmap in transitions.values() if dmap.get((u, s), 0) >= 3) >= 2 for s in ("+", "-"))
            )
        }
        if not to_promote:
            break
        unique_nodes -= to_promote
        repeat_nodes |= to_promote
        promoted_repeats += len(to_promote)
    else:
        transition_midpaths, transition_gaps, transition_gap_slices, transitions = _collect_transitions()

    selected_bridges = select_reciprocal_bridges(transitions, min_support=3, dominance_ratio=2.0)
    selected_bridges = {
        src: dst
        for src, dst in selected_bridges.items()
        if _is_bridge_depth_compatible(src, dst, transitions.get(src, {}).get(dst, 0), unitig_meta, out_edges)
    }
    for _prune_round in range(6):
        locked_out = {src: transitions.get(src, {}).get(dst, 0) for src, dst in selected_bridges.items()}
        locked_in = {dst: transitions.get(src, {}).get(dst, 0) for src, dst in selected_bridges.items()}
        pruned_trans: Dict[NodeOri, Dict[NodeOri, int]] = {}
        for src, dsts in transitions.items():
            s_sup, s_dst = locked_out.get(src, 0), selected_bridges.get(src)
            kept = {
                dst: sup for dst, sup in dsts.items()
                if not (s_dst is not None and dst != s_dst and s_sup >= 6 and s_sup >= 2 * sup)
                and not (locked_in.get(dst, 0) >= 6 and s_dst != dst and locked_in.get(dst, 0) >= 2 * sup)
            }
            if kept:
                pruned_trans[src] = kept
        newly = select_reciprocal_bridges(pruned_trans, min_support=3, dominance_ratio=2.0)
        added = 0
        used_in_sel = set(selected_bridges.values())
        for src, dst in newly.items():
            rc_src, rc_dst = _rc_node(dst), _rc_node(src)
            if src in selected_bridges or dst in used_in_sel or rc_src in selected_bridges or rc_dst in used_in_sel:
                continue
            selected_bridges[src] = dst
            used_in_sel.add(dst)
            added += 1
            if src != rc_src or dst != rc_dst:
                selected_bridges[rc_src] = rc_dst
                used_in_sel.add(rc_dst)
        if added == 0:
            break

    # 允许低丰度独立分子入选（支持度 >= 2 且唯一清胜 >= 2.5x），同时维持对高丰度噪声竞争边的过滤
    tier2 = select_reciprocal_bridges(transitions, min_support=2, dominance_ratio=2.5)
    used_in_sel = set(selected_bridges.values())
    for src, dst in tier2.items():
        if src in selected_bridges or _rc_node(dst) in selected_bridges or dst in used_in_sel or _rc_node(src) in used_in_sel:
            continue
        out_scores = transitions.get(src, {})
        sup = out_scores.get(dst, 0)
        if sup < 2:
            continue
        other_out = [v for t, v in out_scores.items() if t != dst and v >= 2]
        other_in = [dm.get(dst, 0) for s, dm in transitions.items() if s != src and dm.get(dst, 0) >= 2]
        out_clear = (not other_out) or (sup >= 2.5 * max(other_out))
        in_clear = (not other_in) or (sup >= 2.5 * max(other_in))
        if out_clear and in_clear and _is_bridge_depth_compatible(src, dst, sup, unitig_meta, out_edges):
            selected_bridges[src] = dst
            used_in_sel.add(dst)
            rc_src, rc_dst = _rc_node(dst), _rc_node(src)
            if rc_src not in selected_bridges and rc_dst not in used_in_sel:
                selected_bridges[rc_src] = rc_dst
                used_in_sel.add(rc_dst)

    reverse_bridges = {dst: src for src, dst in selected_bridges.items()}
    return selected_bridges, reverse_bridges, transition_midpaths, transition_gaps, transition_gap_slices, transitions, promoted_repeats


def _walk_hybrid_scaffold(
    rec, clean_chains, unitig_dict, unitig_meta, unitig_stats,
    out_edges, in_edges, transitions, selected_bridges, reverse_bridges,
    circular_spanning_reads, used_unique, independent_circular, next_step_fn,
    unitig_strand_counts=None,
    transition_midpaths=None,
):
    name = rec["name"]
    used_unique.add(name)
    if unitig_strand_counts is not None:
        raw_pos, raw_neg = unitig_strand_counts.get(name, (0, 0))
    else:
        raw_pos = sum(1 for _rid, ch in clean_chains for h in ch if h["target"] == name and h["strand"] == "+")
        raw_neg = sum(1 for _rid, ch in clean_chains for h in ch if h["target"] == name and h["strand"] == "-")
    start_node: NodeOri = (name, "-" if raw_neg > raw_pos else "+")
    end_node: NodeOri = start_node
    cur_seq = _oriented_seq(unitig_dict, start_node)
    members: List[str] = [name]
    mapped_bases_acc = unitig_stats[name]["mapped_bases"]
    sr_depth_weighted = (rec["sr_depth"] or 0.0) * rec["length"]
    sr_len_weighted = rec["length"] if rec["sr_depth"] else 0
    is_multi_circular = False
    circ_edge_support = 0

    def _has_self_loop_mid(src_node: NodeOri, dst_node: NodeOri) -> bool:
        if len(members) != 1 or transition_midpaths is None:
            return False
        mid_counter = transition_midpaths.get((src_node, dst_node))
        return bool(mid_counter and any(len(mp) > 0 for mp in mid_counter))

    while True:
        nxt = selected_bridges.get(end_node)
        if nxt is None:
            break
        if nxt == start_node and (len(members) >= 2 or _has_self_loop_mid(end_node, start_node)):
            mid_seq, reused, head_trim = next_step_fn(end_node, start_node)
            circ_edge_support = transitions.get(end_node, {}).get(start_node, 0)
            joined_seq = cur_seq + mid_seq
            start_node_len = len(unitig_dict[start_node[0]])
            if 0 < head_trim < len(joined_seq) and head_trim <= start_node_len:
                cur_seq = joined_seq[:-head_trim]
            else:
                if head_trim > 0:
                    logger.warning(
                        "Skipping invalid circular head_trim=%d for %s->%s (joined=%d, start_len=%d)",
                        head_trim, end_node, start_node, len(joined_seq), start_node_len,
                    )
                cur_seq = joined_seq
            for rn in reused:
                members.append(rn[0])
                mapped_bases_acc += unitig_stats[rn[0]]["mapped_bases"]
            is_multi_circular = True
            break
        if nxt[0] in used_unique or nxt[0] in independent_circular:
            break
        mid_seq, reused, dst_trim = next_step_fn(end_node, nxt)
        cur_seq = cur_seq + mid_seq + _oriented_seq(unitig_dict, nxt)[dst_trim:]
        used_unique.add(nxt[0])
        members.append(nxt[0])
        mapped_bases_acc += unitig_stats[nxt[0]]["mapped_bases"]
        nr = unitig_meta[nxt[0]]
        if nr["sr_depth"]:
            sr_depth_weighted += nr["sr_depth"] * nr["length"]
            sr_len_weighted += nr["length"]
        for rn in reused:
            members.append(rn[0])
            mapped_bases_acc += unitig_stats[rn[0]]["mapped_bases"]
        end_node = nxt

    if not is_multi_circular:
        while True:
            prev = reverse_bridges.get(start_node)
            if prev is None:
                break
            if prev == end_node and (len(members) >= 2 or _has_self_loop_mid(end_node, start_node)):
                mid_seq, reused, head_trim = next_step_fn(end_node, start_node)
                circ_edge_support = transitions.get(end_node, {}).get(start_node, 0)
                joined_seq = cur_seq + mid_seq
                start_node_len = len(unitig_dict[start_node[0]])
                if 0 < head_trim < len(joined_seq) and head_trim <= start_node_len:
                    cur_seq = joined_seq[:-head_trim]
                else:
                    if head_trim > 0:
                        logger.warning(
                            "Skipping invalid circular head_trim=%d for %s->%s (joined=%d, start_len=%d)",
                            head_trim, end_node, start_node, len(joined_seq), start_node_len,
                        )
                    cur_seq = joined_seq
                for rn in reused:
                    members.append(rn[0])
                    mapped_bases_acc += unitig_stats[rn[0]]["mapped_bases"]
                is_multi_circular = True
                break
            if prev[0] in used_unique or prev[0] in independent_circular:
                break
            mid_seq, reused, dst_trim = next_step_fn(prev, start_node)
            cur_seq = _oriented_seq(unitig_dict, prev) + mid_seq + cur_seq[dst_trim:]
            used_unique.add(prev[0])
            members.insert(0, prev[0])
            mapped_bases_acc += unitig_stats[prev[0]]["mapped_bases"]
            pr = unitig_meta[prev[0]]
            if pr["sr_depth"]:
                sr_depth_weighted += pr["sr_depth"] * pr["length"]
                sr_len_weighted += pr["length"]
            for rn in reused:
                members.insert(0, rn[0])
                mapped_bases_acc += unitig_stats[rn[0]]["mapped_bases"]
            start_node = prev

    if is_multi_circular:
        final_circ, span_cnt = True, max(circ_edge_support, 1)
    else:
        single_span = len(circular_spanning_reads.get(name, set())) if len(members) == 1 else 0
        has_ext_links = len(members) == 1 and any((
            out_edges.get((name, "+")), in_edges.get((name, "+")),
            out_edges.get((name, "-")), in_edges.get((name, "-")),
            transitions.get((name, "+")), transitions.get((name, "-")),
        ))
        if single_span >= 5 or not has_ext_links:
            cur_seq, final_circ, span_cnt = resolve_scaffold_circularity(seq=cur_seq, circ_span_reads=single_span, min_support=5, min_period=2000)
        else:
            final_circ, span_cnt = False, single_span

    mean_depth = round(sr_depth_weighted / sr_len_weighted, 1) if sr_len_weighted > 0 else round(mapped_bases_acc / max(1, len(cur_seq)), 1)
    return {
        "name": "", "sequence": cur_seq, "length": len(cur_seq), "circular": final_circ,
        "span_reads": span_cnt, "mean_depth": mean_depth,
        "mapped_reads": unitig_stats[name]["read_count"], "members": members,
    }


def _is_collinear_probe_contained(
    probe_items: List[Tuple[int, str]],
    target_seq: str,
    query_len: int,
    probe_k: int,
    need: int,
    max_hits_per_probe: int = 16,
) -> bool:
    """检查探针在目标长序列上是否满足单调共线偏移与总跨度覆盖，避免分散重复子串误删独立短片段。"""
    events: List[Tuple[int, int, int]] = []  # (offset, q_pos, probe_idx)
    for idx, (q_pos, pr) in enumerate(probe_items):
        start = 0
        hits = 0
        while hits < max_hits_per_probe:
            pos = target_seq.find(pr, start)
            if pos == -1:
                break
            events.append((pos - q_pos, q_pos, idx))
            start = pos + 1
            hits += 1
    if not events:
        return False
    events.sort(key=lambda x: x[0])
    tol = max(50, int(query_len * 0.05))
    min_span = int(query_len * 0.85)
    left = 0
    probe_counts: Dict[int, int] = {}
    for right in range(len(events)):
        _, _, r_idx = events[right]
        probe_counts[r_idx] = probe_counts.get(r_idx, 0) + 1
        while events[right][0] - events[left][0] > tol:
            _, _, l_idx = events[left]
            rem = probe_counts[l_idx] - 1
            if rem <= 0:
                del probe_counts[l_idx]
            else:
                probe_counts[l_idx] = rem
            left += 1
        if len(probe_counts) >= need:
            win = events[left : right + 1]
            min_q = min(item[1] for item in win)
            max_q = max(item[1] for item in win)
            if (max_q + probe_k) - min_q >= min_span:
                return True
    return False


def _dedup_contained_short_scaffolds(final_scaffolds: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    large_seqs = [s["sequence"] for s in final_scaffolds if s["length"] >= 20000]
    if not (large_seqs and any(s["length"] < 1000 and not s["circular"] for s in final_scaffolds)):
        return final_scaffolds
    deduped: List[Dict[str, Any]] = []
    probe_k, n_probes = 31, 12
    for s in final_scaffolds:
        if s["length"] < 1000 and not s["circular"] and s["length"] >= probe_k * 2:
            seq_s = s["sequence"]
            rc_s = reverse_complement(seq_s)
            span = len(seq_s) - probe_k
            step = max(1, span // (n_probes - 1))
            starts = list(range(0, span + 1, step))[:n_probes]
            if starts[-1] != span:
                starts[-1] = span
            probes_f = [(i, seq_s[i : i + probe_k]) for i in starts]
            probes_r = [(i, rc_s[i : i + probe_k]) for i in starts]
            need = max(len(probes_f) - 1, int(len(probes_f) * 0.90))
            if any(
                _is_collinear_probe_contained(probes_f, lseq, len(seq_s), probe_k, need)
                or _is_collinear_probe_contained(probes_r, lseq, len(seq_s), probe_k, need)
                for lseq in large_seqs
            ):
                continue
        deduped.append(s)
    return deduped or final_scaffolds


def _collect_wanted_gap_ids(selected_bridges, transition_midpaths, transition_gap_slices, pair_gap_slices, unitig_dict, out_edges) -> Set[str]:
    wanted: Set[str] = set()
    for src, dst in selected_bridges.items():
        for sl in transition_gap_slices.get((src, dst), [])[:35]:
            wanted.add(sl[0])
        mid_c = transition_midpaths.get((src, dst), Counter())
        for cand_m, _cnt in mid_c.most_common(3):
            chain_tmp = [src] + list(cand_m) + [dst]
            for ua, ub in zip(chain_tmp, chain_tmp[1:]):
                if not _stitch_pair_exact(_oriented_seq(unitig_dict, ua), _oriented_seq(unitig_dict, ub), out_edges.get(ua, {}).get(ub, 0))[0]:
                    for sl in pair_gap_slices.get((ua, ub), [])[:35]:
                        wanted.add(sl[0])
    return wanted


def _write_hybrid_fasta(path: str, items: List[Dict[str, Any]], fallback_type: str) -> None:
    with open(path, "w", encoding="utf-8") as f:
        for s in items:
            circ_str = "true" if s["circular"] else "false"
            f.write(
                f">{s['name']} length={s['length']} circular={circ_str} "
                f"depth={s['mean_depth']}x span_reads={s['span_reads']} "
                f"type={s.get('classification', fallback_type)}\n"
            )
            seq = s["sequence"]
            for i in range(0, len(seq), 80):
                f.write(seq[i : i + 80] + "\n")


def _build_pair_gap_slices(
    clean_chains,
    anchor_flank_bp: int = 300,
) -> Dict[Tuple[NodeOri, NodeOri], List[Tuple[str, int, int, bool]]]:
    """收集相邻 unitig 之间携带左右锚点侧翼（默认各最多 300 bp）的跨缝切片，兼容微重叠负间隙。"""
    pair_gap_slices: Dict[Tuple[NodeOri, NodeOri], List[Tuple[str, int, int, bool]]] = defaultdict(list)
    for r_id, ch in clean_chains:
        for h1, h2 in zip(ch, ch[1:]):
            if h1["target"] == h2["target"]:
                continue
            anc_sl = _anchored_gap_slice(h1, h2, anchor_flank_bp=anchor_flank_bp)
            if anc_sl is None:
                continue
            n1, n2 = (h1["target"], h1["strand"]), (h2["target"], h2["strand"])
            st_q, en_q = anc_sl
            if len(pair_gap_slices[(n1, n2)]) < 30:
                pair_gap_slices[(n1, n2)].append((r_id, st_q, en_q, False))
            rc_key = (_rc_node(n2), _rc_node(n1))
            if len(pair_gap_slices[rc_key]) < 30:
                pair_gap_slices[rc_key].append((r_id, st_q, en_q, True))
    return pair_gap_slices


def _append_unreused_repeats(
    final_scaffolds: List[Dict[str, Any]],
    repeat_nodes: Set[str],
    repeat_reuse_counter: Counter,
    unitig_dict: Dict[str, str],
    unitig_meta: Dict[str, Dict[str, Any]],
    unitig_stats: Dict[str, Dict[str, Any]],
    ont_depth: Dict[str, float],
    circular_spanning_reads: Dict[str, Set[str]],
    used_full_unitigs: bool,
    orig_names: Set[str],
) -> None:
    for r_name in sorted(repeat_nodes, key=lambda n: len(unitig_dict[n]), reverse=True):
        if repeat_reuse_counter.get(r_name, 0) > 0:
            continue
        r_rec = unitig_meta[r_name]
        if used_full_unitigs and r_name not in orig_names and r_rec["length"] < 500:
            continue
        depth_val = r_rec["sr_depth"] if (r_rec["sr_depth"] and r_rec["sr_depth"] > 0) else ont_depth.get(r_name, 0.0)
        final_scaffolds.append({
            "name": f"ngcs_hybrid_scaffold_{len(final_scaffolds) + 1}", "sequence": r_rec["sequence"],
            "length": r_rec["length"], "circular": r_rec["sr_circular"],
            "span_reads": len(circular_spanning_reads.get(r_name, set())),
            "mean_depth": round(depth_val, 1), "mapped_reads": unitig_stats[r_name]["read_count"], "members": [r_name],
        })


def _load_hybrid_gfa(
    gfa_path: str,
) -> Tuple[List[Dict[str, Any]], Dict[NodeOri, Dict[NodeOri, int]], Dict[NodeOri, Dict[NodeOri, int]], int]:
    """
    解析标准 GFA v1 的 S 行（DP:f:、KC:i:、CL:i:）与 L 行（<ovlp>M），
    双向对称构建拓扑边与兼容 _read_fasta_with_meta 的记录列表。
    """
    if not gfa_path or not os.path.exists(gfa_path):
        return [], {}, {}, 0

    records: List[Dict[str, Any]] = []
    valid_names: Set[str] = set()
    raw_links: List[Tuple[str, str, str, str, int]] = []
    k_counter: Counter = Counter()

    try:
        with open(gfa_path, "r", encoding="utf-8", errors="ignore") as fh:
            for raw_line in fh:
                line = raw_line.strip()
                if not line:
                    continue
                if line.startswith("S\t"):
                    parts = line.split("\t")
                    if len(parts) < 3:
                        continue
                    name = parts[1].strip()
                    seq = parts[2].strip().upper()
                    if not name or not seq or seq == "*":
                        continue
                    dp_val: Optional[float] = None
                    kc_val: Optional[int] = None
                    is_circ = False
                    for tok in parts[3:]:
                        if tok.startswith("DP:f:"):
                            try:
                                dp_val = float(tok[5:])
                            except ValueError:
                                dp_val = None
                        elif tok.startswith("KC:i:"):
                            try:
                                kc_val = int(tok[5:])
                            except ValueError:
                                kc_val = None
                        elif tok.startswith("CL:i:"):
                            is_circ = tok[5:].strip() == "1"
                    if (dp_val is None or dp_val <= 0.0) and kc_val is not None and kc_val > 0:
                        dp_val = round(kc_val / float(max(1, len(seq))), 2)
                    circ_tag = "true" if is_circ else "false"
                    depth_tag = f" depth={dp_val:.2f}x" if (dp_val is not None and dp_val > 0.0) else ""
                    records.append({
                        "name": name,
                        "header": f"{name} length={len(seq)} circular={circ_tag}{depth_tag}",
                        "sequence": seq,
                        "length": len(seq),
                        "sr_circular": is_circ,
                        "sr_depth": dp_val if (dp_val is not None and dp_val > 0.0) else None,
                    })
                    valid_names.add(name)
                elif line.startswith("L\t"):
                    parts = line.split("\t")
                    if len(parts) < 6:
                        continue
                    u1, s1, u2, s2, cig = parts[1].strip(), parts[2].strip(), parts[3].strip(), parts[4].strip(), parts[5].strip()
                    if s1 not in ("+", "-") or s2 not in ("+", "-"):
                        continue
                    m_ov = re.match(r"^(\d+)M$", cig)
                    if not m_ov:
                        continue
                    ovlp = int(m_ov.group(1))
                    raw_links.append((u1, s1, u2, s2, ovlp))
    except OSError as exc:
        logger.warning("读取 assembly.gfa 失败 (%s): %s", gfa_path, exc)
        return [], {}, {}, 0

    if not records:
        return [], {}, {}, 0

    out_edges: Dict[NodeOri, Dict[NodeOri, int]] = defaultdict(dict)
    in_edges: Dict[NodeOri, Dict[NodeOri, int]] = defaultdict(dict)
    for u1, s1, u2, s2, ovlp in raw_links:
        if u1 not in valid_names or u2 not in valid_names:
            continue
        src: NodeOri = (u1, s1)
        dst: NodeOri = (u2, s2)
        if ovlp > out_edges[src].get(dst, -1):
            out_edges[src][dst] = ovlp
            in_edges[dst][src] = ovlp
        rc_src = _rc_node(src)
        rc_dst = _rc_node(dst)
        if ovlp > out_edges[rc_dst].get(rc_src, -1):
            out_edges[rc_dst][rc_src] = ovlp
            in_edges[rc_src][rc_dst] = ovlp
        if ovlp > 0:
            k_counter[ovlp] += 1

    dominant_k = k_counter.most_common(1)[0][0] if k_counter else 0
    return records, out_edges, in_edges, dominant_k


def _write_gfa_nodes_fasta(path: str, records: List[Dict[str, Any]]) -> None:
    """将 GFA S 节点序列写出为供 minimap2 比对的临时 FASTA，确保节点 ID 严格对齐。"""
    with open(path, "w", encoding="utf-8") as fh:
        for r in records:
            fh.write(f">{r['name']}\n")
            seq = r["sequence"]
            for i in range(0, len(seq), 80):
                fh.write(seq[i : i + 80] + "\n")


def _load_hybrid_unitigs(unitigs_fa: str, prefer_full_unitigs: bool):
    orig_records = _read_fasta_with_meta(unitigs_fa)
    if not orig_records:
        return [], set(), unitigs_fa, False
    orig_names = {r["name"] for r in orig_records}
    if prefer_full_unitigs and os.path.basename(unitigs_fa) == "assembly.fasta":
        cand_full = os.path.join(os.path.dirname(os.path.abspath(unitigs_fa)), "assembly.unitigs.fasta")
        if os.path.exists(cand_full):
            full_records = _read_fasta_with_meta(cand_full)
            if len(full_records) > len(orig_records):
                return full_records, orig_names, cand_full, True
    return orig_records, orig_names, unitigs_fa, False


def _resolve_gfa_orig_names(unitigs_fa: str, gfa_records: List[Dict[str, Any]]) -> Set[str]:
    """为 GFA 真图保留非空 orig_names，至少保护 GFA 中的主长节点或环化节点。"""
    gfa_names = {r["name"] for r in gfa_records}
    orig_recs = _read_fasta_with_meta(unitigs_fa)
    orig_names = {r["name"] for r in orig_recs} & gfa_names
    if orig_names:
        return orig_names
    return {r["name"] for r in gfa_records if r["length"] >= 500 or r["sr_circular"]} or gfa_names


def _try_load_gfa_graph(unitigs_fa: str, prefer_full_unitigs: bool):
    """尝试加载同目录含真实 L 边的 assembly.gfa，并融合补救 assembly.fasta 中独有的低-k 伴生 contig。"""
    if not prefer_full_unitigs:
        return None
    gfa_path = os.path.join(os.path.dirname(os.path.abspath(unitigs_fa)), "assembly.gfa")
    if not os.path.exists(gfa_path):
        return None
    gfa_records, gfa_out, gfa_in, gfa_k = _load_hybrid_gfa(gfa_path)
    if gfa_records and (gfa_out or gfa_in):
        orig_names = _resolve_gfa_orig_names(unitigs_fa, gfa_records)
        # 融合 ExSpander 后 assembly.fasta 中独有的 >=1 kb 序列（如低-k 补救的 6x 伴生菌 contig）
        orig_recs = _read_fasta_with_meta(unitigs_fa)
        long_orig_cands = [r for r in orig_recs if r["length"] >= 1000]
        if long_orig_cands:
            k_val = 21
            gfa_kmers: Set[str] = set()
            for gr in gfa_records:
                gseq = gr["sequence"]
                if len(gseq) < k_val:
                    continue
                for i in range(0, len(gseq) - k_val + 1):
                    gfa_kmers.add(gseq[i : i + k_val])
                rc_g = reverse_complement(gseq)
                for i in range(0, len(rc_g) - k_val + 1):
                    gfa_kmers.add(rc_g[i : i + k_val])
            existing_names = {r["name"] for r in gfa_records}
            for orec in long_orig_cands:
                frac = _compute_covered_fraction_kmer(orec["sequence"], gfa_kmers, k=k_val)
                if frac < 0.50:
                    add_name = orec["name"]
                    if add_name in existing_names:
                        add_name = f"rescued_{add_name}"
                    existing_names.add(add_name)
                    new_rec = dict(orec)
                    new_rec["name"] = add_name
                    gfa_records.append(new_rec)
                    orig_names.add(add_name)
        gfa_tmp_dir = tempfile.mkdtemp(prefix="ngcs_gfa_fa_")
        active_fa = os.path.join(gfa_tmp_dir, "gfa_nodes.fasta")
        _write_gfa_nodes_fasta(active_fa, gfa_records)
        return gfa_records, gfa_out, gfa_in, gfa_k, orig_names, gfa_tmp_dir, active_fa
    if gfa_records:
        logger.info(
            "assembly.gfa (%s) contains %d nodes but no L edges; falling back to unitigs FASTA + exact overlap graph",
            gfa_path, len(gfa_records),
        )
    return None


def assemble_hybrid_from_unitigs(
    unitigs_fa: str,
    ont_fq: str,
    output_fasta: str,
    threads: int = 0,
    cpu_ratio: float = 0.90,
    sr_r1: Optional[str] = None,
    sr_r2: Optional[str] = None,
    enable_racon: bool = True,
    prefer_full_unitigs: bool = True,
) -> dict:
    """
    以二代 0-Indel 高保真 GFA 真图/Unitigs 为骨架，通过三代长读长重复单元复用穿透、
    5'+3' 双向延伸、多 unitig 闭环、Zero-N 共识补洞及 Polypolish-lite 短读抛光，
    产出高精度混合组装全基因组。
    """
    t0 = time.time()
    threads = _clamp_threads(threads, cpu_ratio)
    stage_timings: Dict[str, float] = {}

    used_gfa_graph = False
    gfa_tmp_dir = ""
    out_edges: Dict[NodeOri, Dict[NodeOri, int]] = {}
    in_edges: Dict[NodeOri, Dict[NodeOri, int]] = {}
    dominant_k = 0
    records: List[Dict[str, Any]] = []
    orig_names: Set[str] = set()
    active_unitigs_fa = unitigs_fa
    used_full_unitigs = False

    t_dbg = time.time()
    gfa_loaded = _try_load_gfa_graph(unitigs_fa, prefer_full_unitigs)
    if gfa_loaded is not None:
        records, out_edges, in_edges, dominant_k, orig_names, gfa_tmp_dir, active_unitigs_fa = gfa_loaded
        used_gfa_graph = True
        used_full_unitigs = True

    if not used_gfa_graph:
        records, orig_names, active_unitigs_fa, used_full_unitigs = _load_hybrid_unitigs(unitigs_fa, prefer_full_unitigs)
        if not records:
            return {"output_fasta": output_fasta, "total_contigs": 0, "total_length_bp": 0}
        unitig_dict_tmp: Dict[str, str] = {r["name"]: r["sequence"] for r in records}
        out_edges, in_edges, dominant_k = _build_exact_overlap_graph(unitig_dict_tmp, min_k=25, max_k=150)
    stage_timings["dbg_overlap_build_s"] = round(time.time() - t_dbg, 3)

    unitig_dict: Dict[str, str] = {r["name"]: r["sequence"] for r in records}
    unitig_meta: Dict[str, Dict[str, Any]] = {r["name"]: r for r in records}
    out_dir = os.path.dirname(os.path.abspath(output_fasta))
    os.makedirs(out_dir, exist_ok=True)

    t_mm = time.time()
    try:
        read_bridges, unitig_stats = _map_and_parse_unitig_paf(active_unitigs_fa, ont_fq, unitig_dict, threads)
    finally:
        if gfa_tmp_dir:
            shutil.rmtree(gfa_tmp_dir, ignore_errors=True)
    stage_timings["minimap2_s"] = round(time.time() - t_mm, 3)

    t_parse = time.time()
    ont_depth = {name: round(unitig_stats[name]["mapped_bases"] / max(1, len(seq)), 2) for name, seq in unitig_dict.items()}
    clean_chains, circular_spanning_reads, read_out_adj, read_in_adj, hairpin_splits_total = _build_clean_chains_and_adj(read_bridges)
    unique_nodes, repeat_nodes, independent_circular, median_depth = _build_repeat_and_unique_sets(
        records=records, out_edges=out_edges, in_edges=in_edges, ont_depth=ont_depth,
        circular_spanning=circular_spanning_reads, read_pair_adj=read_out_adj, read_in_adj=read_in_adj,
    )
    pair_gap_slices = _build_pair_gap_slices(clean_chains)
    (
        selected_bridges, reverse_bridges, transition_midpaths, transition_gaps,
        transition_gap_slices, transitions, promoted_repeats,
    ) = _solve_hybrid_bridges(
        clean_chains, unique_nodes, repeat_nodes, independent_circular, circular_spanning_reads, unitig_dict,
        unitig_meta=unitig_meta, out_edges=out_edges,
    )
    stage_timings["graph_bridging_s"] = round(time.time() - t_parse, 3)

    t_walk = time.time()
    wanted_gap_ids = _collect_wanted_gap_ids(selected_bridges, transition_midpaths, transition_gap_slices, pair_gap_slices, unitig_dict, out_edges)
    read_cache = _iter_fastq_subset(ont_fq, wanted_gap_ids) if (wanted_gap_ids and os.path.exists(ont_fq)) else {}
    stage_timings["fastq_prefetch_s"] = round(time.time() - t_walk, 3)

    bridge_stats: Dict[str, Any] = {
        "direct_bridges_selected": 0, "repeat_bridges_selected": 0, "dbg_path_filled_hops": 0,
        "short_consensus_gaps_filled": 0, "racon_consensus_gaps_filled": 0, "honest_n_gaps_left": 0,
        "hairpin_reads_split": hairpin_splits_total, "promoted_repeats_count": promoted_repeats,
        "used_full_unitigs_graph": used_full_unitigs, "used_gfa_graph": used_gfa_graph,
        "dominant_dbg_overlap_k": dominant_k,
        "median_single_depth": round(median_depth, 2), "repeat_nodes_count": len(repeat_nodes),
        "unique_nodes_count": len(unique_nodes), "independent_circular_count": len(independent_circular),
    }
    repeat_reuse_counter: Counter = Counter()
    node_copy_limits = _estimate_node_copy_numbers(unitig_meta, ont_depth, median_depth)

    def _next_step_with_seq(src: NodeOri, dst: NodeOri) -> Tuple[str, List[NodeOri], int]:
        mid_seq, reused, dst_trim = _select_edge_with_consensus(
            (src, dst), transition_midpaths, transition_gaps, transition_gap_slices,
            pair_gap_slices, read_cache, unitig_dict, out_edges, threads, bridge_stats,
            enable_racon=enable_racon, skip_first_anchor=True, skip_last_anchor=True,
            node_copy_limits=node_copy_limits,
        )
        if reused:
            bridge_stats["repeat_bridges_selected"] += 1
            for rn in reused:
                repeat_reuse_counter[rn[0]] += 1
        else:
            bridge_stats["direct_bridges_selected"] += 1
        return mid_seq, reused, dst_trim

    used_unique: Set[str] = set()
    final_scaffolds: List[Dict[str, Any]] = []
    # 一次性预统计每个 unitig 的正负链命中计数，避免走链循环内 O(U*R) 扫描
    strand_acc: Dict[str, List[int]] = defaultdict(lambda: [0, 0])
    for _rid, ch in clean_chains:
        for h in ch:
            if h["strand"] == "+":
                strand_acc[h["target"]][0] += 1
            elif h["strand"] == "-":
                strand_acc[h["target"]][1] += 1
    unitig_strand_counts: Dict[str, Tuple[int, int]] = {k: (v[0], v[1]) for k, v in strand_acc.items()}

    for rec in sorted((unitig_meta[n] for n in unique_nodes), key=lambda r: r["length"], reverse=True):
        name = rec["name"]
        if name in used_unique:
            continue
        if name in independent_circular:
            used_unique.add(name)
            depth_val = rec["sr_depth"] if (rec["sr_depth"] and rec["sr_depth"] > 0) else ont_depth.get(name, 0.0)
            final_scaffolds.append({
                "name": f"ngcs_hybrid_scaffold_{len(final_scaffolds) + 1}", "sequence": rec["sequence"],
                "length": len(rec["sequence"]), "circular": True,
                "span_reads": max(len(circular_spanning_reads.get(name, set())), 1),
                "mean_depth": round(depth_val, 1), "mapped_reads": unitig_stats[name]["read_count"], "members": [name],
            })
            continue
        sc = _walk_hybrid_scaffold(
            rec, clean_chains, unitig_dict, unitig_meta, unitig_stats, out_edges, in_edges,
            transitions, selected_bridges, reverse_bridges, circular_spanning_reads,
            used_unique, independent_circular, _next_step_with_seq,
            unitig_strand_counts=unitig_strand_counts,
            transition_midpaths=transition_midpaths,
        )
        sc["name"] = f"ngcs_hybrid_scaffold_{len(final_scaffolds) + 1}"
        final_scaffolds.append(sc)

    _append_unreused_repeats(
        final_scaffolds, repeat_nodes, repeat_reuse_counter, unitig_dict, unitig_meta,
        unitig_stats, ont_depth, circular_spanning_reads, used_full_unitigs, orig_names,
    )
    if used_full_unitigs:
        final_scaffolds = [
            s for s in final_scaffolds if s["length"] >= 500 or s["circular"] or (len(s["members"]) == 1 and s["members"][0] in orig_names)
        ] or final_scaffolds
    final_scaffolds = _dedup_contained_short_scaffolds(final_scaffolds)
    stage_timings["scaffolding_s"] = round(time.time() - t_walk, 3)

    final_scaffolds = classify_scaffolds_by_coverage(final_scaffolds)
    final_scaffolds.sort(key=lambda x: (x.get("is_primary", False), x["length"]), reverse=True)
    for idx, s in enumerate(final_scaffolds, start=1):
        s["name"] = f"ngcs_hybrid_scaffold_{idx}"

    # 短读防嵌合抛光（延迟导入 polypolish_lite，故障仅告警不中断产出）
    polypolish_stats: Dict[str, Any] = {"status": "skipped", "reason": "no_short_reads"}
    if sr_r1 and os.path.exists(sr_r1):
        t_pol = time.time()
        try:
            from src.assembly.ngcs.shortread.polypolish_lite import polish_scaffolds_polypolish

            sr_r2_use = sr_r2 if (sr_r2 and sr_r2 != "-" and os.path.exists(sr_r2)) else None
            final_scaffolds, polypolish_stats = polish_scaffolds_polypolish(
                scaffolds=final_scaffolds,
                sr_r1=sr_r1,
                sr_r2=sr_r2_use,
                threads=threads,
                logger_fn=logger.info,
            )
            for s in final_scaffolds:
                if "sequence" in s:
                    s["length"] = len(s["sequence"])
            if isinstance(polypolish_stats, dict):
                polypolish_stats.setdefault("status", "ok")
        except ImportError as exc:
            logger.warning("polypolish_lite 不可用，跳过短读抛光 (r1=%s, scaffolds=%d): %s", sr_r1, len(final_scaffolds), exc)
            polypolish_stats = {"status": "skipped", "fallback_used": True, "reason": f"import_error: {exc}"}
        except Exception as exc:
            logger.warning(
                "polypolish_lite 抛光失败，保留原 scaffold (r1=%s, r2=%s, scaffolds=%d, type=%s): %s",
                sr_r1, sr_r2, len(final_scaffolds), type(exc).__name__, exc,
                exc_info=True,
            )
            polypolish_stats = {
                "status": "failed",
                "fallback_used": True,
                "error_type": type(exc).__name__,
                "error": str(exc),
            }
        stage_timings["polypolish_s"] = round(time.time() - t_pol, 3)

    _write_hybrid_fasta(output_fasta, final_scaffolds, "Contig")
    primary_fa = os.path.join(out_dir, "assembly.primary.fasta")
    primary_scaffolds = [s for s in final_scaffolds if s.get("is_primary", False)] or ([final_scaffolds[0]] if final_scaffolds else [])
    _write_hybrid_fasta(primary_fa, primary_scaffolds, "Primary")

    dur = round(time.time() - t0, 2)
    stage_timings["total_s"] = dur
    bridge_stats["repeat_unitigs_reused"] = dict(repeat_reuse_counter)
    bridge_stats["circular_scaffolds"] = sum(1 for s in final_scaffolds if s["circular"])
    repeat_report_path = os.path.join(out_dir, "repeat_resolvability.json")
    with open(repeat_report_path, "w", encoding="utf-8") as f_rep:
        json.dump(bridge_stats, f_rep, ensure_ascii=False, indent=2)

    manifest_data = {
        "engine": "NGCS Hybrid Engine v4", "output_fasta": output_fasta, "primary_fasta": primary_fa,
        "repeat_report": repeat_report_path, "total_contigs": len(final_scaffolds),
        "primary_contigs": len(primary_scaffolds), "total_length_bp": sum(s["length"] for s in final_scaffolds),
        "primary_length_bp": sum(s["length"] for s in primary_scaffolds), "duration_seconds": dur,
        "stage_timings": stage_timings, "bridge_stats": bridge_stats,
        "polypolish_stats": polypolish_stats,
        "scaffolds": [
            {
                "name": s["name"], "length": s["length"], "circular": s["circular"],
                "mean_depth": s["mean_depth"], "span_reads": s["span_reads"],
                "is_primary": s.get("is_primary", True), "classification": s.get("classification", ""),
                "sequence": s["sequence"],
            }
            for s in final_scaffolds
        ],
    }
    with open(os.path.join(out_dir, "hybrid_assembly_manifest.json"), "w", encoding="utf-8") as f:
        json.dump(
            {k: v for k, v in manifest_data.items() if k != "scaffolds"}
            | {"scaffolds": [{sk: sv for sk, sv in sc.items() if sk != "sequence"} for sc in manifest_data["scaffolds"]]},
            f, ensure_ascii=False, indent=2,
        )
    return manifest_data


def _parse_unitig_header_lens_depths(unitigs_fa: str) -> List[Tuple[int, float]]:
    """快速扫描短读 unitigs FASTA header 提取 (length, depth) 供多丰度复制子同质性检验（不加载大序列）。"""
    if not unitigs_fa or not os.path.exists(unitigs_fa):
        return []
    items: List[Tuple[int, float]] = []
    cur_hdr = ""
    cur_seq_len = 0
    try:
        with open(unitigs_fa, "r", encoding="utf-8", errors="ignore") as fh:
            for raw in fh:
                s = raw.strip()
                if not s:
                    continue
                if s.startswith(">"):
                    if cur_hdr:
                        m_len = re.search(r"(?:length|len)=([0-9]+)", cur_hdr)
                        m_dep = re.search(r"(?:depth|dp|cov)=([0-9.]+)", cur_hdr)
                        u_len = int(m_len.group(1)) if m_len else cur_seq_len
                        u_dep = float(m_dep.group(1)) if m_dep else 0.0
                        if u_len > 0 and u_dep > 0.0:
                            items.append((u_len, u_dep))
                    cur_hdr = s[1:]
                    cur_seq_len = 0
                else:
                    cur_seq_len += len(s)
            if cur_hdr:
                m_len = re.search(r"(?:length|len)=([0-9]+)", cur_hdr)
                m_dep = re.search(r"(?:depth|dp|cov)=([0-9.]+)", cur_hdr)
                u_len = int(m_len.group(1)) if m_len else cur_seq_len
                u_dep = float(m_dep.group(1)) if m_dep else 0.0
                if u_len > 0 and u_dep > 0.0:
                    items.append((u_len, u_dep))
    except OSError:
        return []
    return items


def select_hybrid_strategy(
    *,
    ont_n50: float,
    ont_est_cov: float,
    sr_mode: str,
    strategy: str = "auto",
    unitigs_fa: Optional[str] = None,
) -> str:
    """
    自适应混合组装策略路由器：
    - strategy 显式指定为 "ont_first" 或 "sr_first" 时直接返回；
    - "auto" 时：若非 metagenome 家族单菌模式且 ont_est_cov >= 25 且 ont_n50 >= 5000，
      进一步核验短读大型复制子（>=20 kb，排除 <20 kb 高拷贝小质粒与短重复元件）的丰度同质性：
      若存在多丰度大复制子共组装（如宿主+噬菌体+前噬菌体，深度偏离长度加权中位 >=2.5x 或 <=0.65x，
      或按丰度反演的最低大复制子预期 ONT 覆盖度 <25x），路由 "sr_first" 保护 0-Indel 分相骨架；
      否则均质单菌返回 "ont_first"（长读高连续性主干 + 短读小质粒补救 + Polypolish 抛光）。
    """
    norm = (strategy or "auto").strip().lower()
    if norm in ("ont_first", "sr_first"):
        return norm
    mode_low = (sr_mode or "isolate").strip().lower()
    if "metagenome" in mode_low or float(ont_est_cov) < 25.0 or float(ont_n50) < 5000.0:
        return "sr_first"
    if unitigs_fa:
        ld_items = _parse_unitig_header_lens_depths(unitigs_fa)
        large = sorted(
            [(u_len, u_dep) for u_len, u_dep in ld_items if u_len >= 20000 and u_dep > 0.0],
            key=lambda x: x[1],
        )
        if len(large) < 2:
            large = sorted(
                [(u_len, u_dep) for u_len, u_dep in ld_items if u_len >= 5000 and u_dep > 0.0],
                key=lambda x: x[1],
            )
        if len(large) >= 2:
            tot_large_bp = sum(u_len for u_len, _ in large)
            acc_bp = 0
            d_med = large[-1][1]
            for u_len, u_dep in large:
                acc_bp += u_len
                if acc_bp * 2 >= tot_large_bp:
                    d_med = u_dep
                    break
            d_min = large[0][1]
            d_max = large[-1][1]
            if d_med > 0.0 and (d_max >= 2.5 * d_med or d_min <= 0.65 * d_med):
                return "sr_first"
            tot_all_bp = sum(u_len for u_len, _ in ld_items)
            tot_all_mass = sum(u_len * u_dep for u_len, u_dep in ld_items)
            if tot_all_bp > 0 and tot_all_mass > 0.0:
                mean_sr_dep = tot_all_mass / float(tot_all_bp)
                est_min_large_ont = float(ont_est_cov) * (d_min / mean_sr_dep)
                if est_min_large_ont < 25.0:
                    return "sr_first"
    return "ont_first"


def _compute_covered_fraction_kmer(query_seq: str, ref_kmer_set: Set[str], k: int = 21) -> float:
    """使用 k-mer 命中率估算短读 unitig 在 ONT 主干上的覆盖比例（无 minimap2 时的离线降级）。"""
    q_len = len(query_seq)
    if q_len < k or not ref_kmer_set:
        return 0.0
    step = max(1, (q_len - k) // 400) if q_len > 2000 else 2
    total = 0
    hits = 0
    for i in range(0, q_len - k + 1, step):
        km = query_seq[i : i + k]
        total += 1
        if km in ref_kmer_set:
            hits += 1
    return (hits / float(total)) if total > 0 else 0.0


def _rescue_unmapped_sr_plasmids(
    unitigs_fa: str,
    ont_backbone_fa: str,
    ont_scaffolds: List[Dict[str, Any]],
    threads: int,
) -> List[Dict[str, Any]]:
    """
    从短读 unitigs 中补救未覆盖到 ONT 长读主干上的独立小环质粒/噬菌体（长度 >= 1000 bp 或圆环）。
    优先使用 minimap2 区间合并计算覆盖度，缺失时自动降级至 k-mer 覆盖率检测。
    """
    if not unitigs_fa or not os.path.exists(unitigs_fa):
        return []
    sr_records = _read_fasta_with_meta(unitigs_fa)
    candidates = [r for r in sr_records if r["length"] >= 1000 or r["sr_circular"]]
    if not candidates:
        return []

    cov_fracs: Dict[str, float] = {}
    used_mm2 = False
    mm2_cmd, use_wsl = resolve_tool_runner("minimap2")
    if mm2_cmd and os.path.exists(ont_backbone_fa):
        host_tmp = tempfile.mkdtemp(prefix="ngcs_rescue_")
        wsl_tmp = make_task_temp_dir("ngcs_rescue", use_wsl=True) if use_wsl else ""
        cand_fa_local = os.path.join(host_tmp, "sr_cands.fasta")
        paf_local = os.path.join(host_tmp, "rescue.paf")
        paf_out = f"{wsl_tmp}/rescue.paf" if use_wsl else paf_local
        try:
            _write_gfa_nodes_fasta(cand_fa_local, candidates)
            mm_cmd = [
                *mm2_cmd,
                "-x",
                "asm10",
                "-t",
                str(max(1, threads)),
                "-o",
                paf_out,
                to_exec_path(ont_backbone_fa, use_wsl=use_wsl),
                to_exec_path(cand_fa_local, use_wsl=use_wsl),
            ]
            mm_res = _safe_run(mm_cmd, timeout=300)
            if use_wsl and mm_res.returncode == 0 and not os.path.exists(paf_local):
                copy_from_wsl(paf_out, paf_local)
            if mm_res.returncode == 0 and os.path.exists(paf_local):
                intervals_by_q: Dict[str, List[Tuple[int, int]]] = defaultdict(list)
                len_by_q = {r["name"]: r["length"] for r in candidates}
                with open(paf_local, "r", encoding="utf-8", errors="ignore") as f_paf:
                    for line in f_paf:
                        parts = line.rstrip("\r\n").split("\t")
                        if len(parts) < 12 or parts[0] not in len_by_q:
                            continue
                        try:
                            q_st, q_en = int(parts[2]), int(parts[3])
                            nmatch, aln_len = int(parts[9]), int(parts[10])
                        except ValueError:
                            continue
                        if aln_len > 0 and (nmatch / float(aln_len)) >= 0.85 and q_en > q_st:
                            intervals_by_q[parts[0]].append((q_st, q_en))
                for q_name, q_len in len_by_q.items():
                    ivs = sorted(intervals_by_q.get(q_name, []))
                    if not ivs or q_len <= 0:
                        cov_fracs[q_name] = 0.0
                        continue
                    merged_bp = 0
                    cur_s, cur_e = ivs[0]
                    for s, e in ivs[1:]:
                        if s <= cur_e:
                            if e > cur_e:
                                cur_e = e
                        else:
                            merged_bp += cur_e - cur_s
                            cur_s, cur_e = s, e
                    merged_bp += cur_e - cur_s
                    cov_fracs[q_name] = merged_bp / float(q_len)
                used_mm2 = True
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning("minimap2 质粒补救比对失败，将回退 k-mer 检测: %s", exc)
        finally:
            shutil.rmtree(host_tmp, ignore_errors=True)
            if use_wsl and wsl_tmp:
                remove_task_temp_dir(wsl_tmp, use_wsl=True)

    if not used_mm2:
        k_val = 21
        ref_kmers: Set[str] = set()
        for sc in ont_scaffolds:
            seq = str(sc.get("sequence") or "").upper()
            if len(seq) < k_val:
                continue
            for i in range(0, len(seq) - k_val + 1):
                ref_kmers.add(seq[i : i + k_val])
            rc_seq = reverse_complement(seq)
            for i in range(0, len(rc_seq) - k_val + 1):
                ref_kmers.add(rc_seq[i : i + k_val])
        for r in candidates:
            cov_fracs[r["name"]] = _compute_covered_fraction_kmer(r["sequence"], ref_kmers, k=k_val)

    rescued: List[Dict[str, Any]] = []
    for r in candidates:
        frac = cov_fracs.get(r["name"], 0.0)
        if frac < 0.50:
            depth_val = float(r["sr_depth"] or 0.0)
            rescued.append({
                "name": f"rescued_sr_{r['name']}",
                "sequence": r["sequence"],
                "length": r["length"],
                "circular": bool(r["sr_circular"]),
                "span_reads": 0,
                "mean_depth": round(depth_val, 1),
                "classification": "Rescued SR Plasmid/Phage",
                "rescued_from_sr": True,
                "ont_coverage_frac": round(frac, 4),
            })
    return rescued


def assemble_hybrid_ont_first(
    unitigs_fa: str,
    ont_fq: str,
    output_fasta: str,
    threads: int = 0,
    cpu_ratio: float = 0.90,
    sr_r1: Optional[str] = None,
    sr_r2: Optional[str] = None,
    min_read_len: int = 1000,
    mode: str = "isolate",
    max_reads: Optional[int] = None,
    max_backbone_reads: Optional[int] = None,
    min_contig_len: Optional[int] = None,
    min_containment_identity: Optional[float] = None,
    verbose: bool = True,
) -> dict:
    """
    ONT-first 混合组装流水线（适用于高深度长读长单菌）：
    1. 复用现有 ONT 长读流水线（DirectedStringGraphAssembler / HierarchicalPolisher）构建主干；
    2. 从短读 unitigs 补救未被 ONT 主干覆盖的独立小环质粒/噬菌体（>=1000 bp 或圆环）；
    3. 调用 Polypolish（闭环接缝旋转 + 1/n 等权 + C++20 加速）执行短读抛光并输出 FASTA 与 manifest。
    """
    t0 = time.time()
    threads = _clamp_threads(threads, cpu_ratio)
    out_dir = os.path.dirname(os.path.abspath(output_fasta))
    os.makedirs(out_dir, exist_ok=True)
    ont_out_dir = os.path.join(out_dir, "ont_backbone")
    os.makedirs(ont_out_dir, exist_ok=True)
    stage_timings: Dict[str, float] = {}

    t_ont = time.time()
    from src.assembly.ngcs.pipeline import NGCSAssembler

    ont_mode = mode if mode in ("isolate", "metagenome", "metagenome_deep", "unconstrained") else "isolate"
    assembler = NGCSAssembler(
        min_read_len=max(100, int(min_read_len)),
        mode=ont_mode,
        max_reads=max_reads,
        max_backbone_reads=max_backbone_reads,
        min_contig_len=min_contig_len,
        min_containment_identity=min_containment_identity,
        threads=threads,
        verbose=verbose,
    )
    ont_res = assembler.assemble(ont_fq, ont_out_dir)
    ont_fa = str(ont_res.get("assembly_fasta") or os.path.join(ont_out_dir, "assembly.fasta"))
    stage_timings["ont_backbone_s"] = round(time.time() - t_ont, 3)

    ont_scaffolds: List[Dict[str, Any]] = []
    raw_contigs = ont_res.get("contigs") or []
    if raw_contigs:
        for idx, c in enumerate(raw_contigs, start=1):
            if isinstance(c, dict):
                seq = str(c.get("sequence") or "").upper()
                if not seq:
                    continue
                ont_scaffolds.append({
                    "name": str(c.get("name") or f"ont_contig_{idx}"),
                    "sequence": seq,
                    "length": len(seq),
                    "circular": bool(c.get("circular", False)),
                    "span_reads": int(c.get("span_reads", 0) or 0),
                    "mean_depth": round(float(c.get("depth") or c.get("mean_depth") or 0.0), 1),
                    "classification": "ONT Backbone",
                })
    if not ont_scaffolds and os.path.exists(ont_fa):
        for r in _read_fasta_with_meta(ont_fa):
            ont_scaffolds.append({
                "name": r["name"],
                "sequence": r["sequence"],
                "length": r["length"],
                "circular": bool(r["sr_circular"]),
                "span_reads": 0,
                "mean_depth": round(float(r["sr_depth"] or 0.0), 1),
                "classification": "ONT Backbone",
            })

    if not ont_scaffolds:
        logger.warning("ONT-first 主干为空，自动回退 SR-first 混合组装")
        return assemble_hybrid_from_unitigs(
            unitigs_fa=unitigs_fa,
            ont_fq=ont_fq,
            output_fasta=output_fasta,
            threads=threads,
            cpu_ratio=cpu_ratio,
            sr_r1=sr_r1,
            sr_r2=sr_r2,
        )

    t_rescue = time.time()
    rescued_sr = _rescue_unmapped_sr_plasmids(unitigs_fa, ont_fa, ont_scaffolds, threads)
    stage_timings["sr_rescue_s"] = round(time.time() - t_rescue, 3)

    final_scaffolds = ont_scaffolds + rescued_sr
    final_scaffolds = classify_scaffolds_by_coverage(final_scaffolds)
    final_scaffolds.sort(key=lambda x: (x.get("is_primary", False), x["length"]), reverse=True)
    for idx, s in enumerate(final_scaffolds, start=1):
        s["name"] = f"ngcs_hybrid_scaffold_{idx}"

    polypolish_stats: Dict[str, Any] = {"status": "skipped", "reason": "no_short_reads"}
    if sr_r1 and os.path.exists(sr_r1):
        t_pol = time.time()
        try:
            from src.assembly.ngcs.shortread.polypolish_lite import polish_scaffolds_polypolish

            sr_r2_use = sr_r2 if (sr_r2 and sr_r2 != "-" and os.path.exists(sr_r2)) else None
            final_scaffolds, polypolish_stats = polish_scaffolds_polypolish(
                scaffolds=final_scaffolds,
                sr_r1=sr_r1,
                sr_r2=sr_r2_use,
                threads=threads,
                max_rounds=2,
                logger_fn=logger.info,
            )
            for s in final_scaffolds:
                if "sequence" in s:
                    s["length"] = len(s["sequence"])
            if isinstance(polypolish_stats, dict):
                polypolish_stats.setdefault("status", "ok")
        except ImportError as exc:
            logger.warning("polypolish_lite 不可用，跳过短读抛光: %s", exc)
            polypolish_stats = {"status": "skipped", "fallback_used": True, "reason": f"import_error: {exc}"}
        except Exception as exc:
            logger.warning("polypolish_lite 抛光失败，保留原 scaffold: %s", exc, exc_info=True)
            polypolish_stats = {"status": "failed", "fallback_used": True, "error": str(exc)}
        stage_timings["polypolish_s"] = round(time.time() - t_pol, 3)

    _write_hybrid_fasta(output_fasta, final_scaffolds, "Contig")
    primary_fa = os.path.join(out_dir, "assembly.primary.fasta")
    primary_scaffolds = [s for s in final_scaffolds if s.get("is_primary", False)] or ([final_scaffolds[0]] if final_scaffolds else [])
    _write_hybrid_fasta(primary_fa, primary_scaffolds, "Primary")

    dur = round(time.time() - t0, 2)
    stage_timings["total_s"] = dur
    bridge_stats = {
        "strategy": "ont_first",
        "ont_backbone_contigs": len(ont_scaffolds),
        "rescued_sr_contigs": len(rescued_sr),
        "circular_scaffolds": sum(1 for s in final_scaffolds if s["circular"]),
    }
    repeat_report_path = os.path.join(out_dir, "repeat_resolvability.json")
    with open(repeat_report_path, "w", encoding="utf-8") as f_rep:
        json.dump(bridge_stats, f_rep, ensure_ascii=False, indent=2)

    manifest_data = {
        "engine": "NGCS Hybrid Engine v4 (ONT-first)",
        "hybrid_strategy": "ont_first",
        "output_fasta": output_fasta,
        "primary_fasta": primary_fa,
        "repeat_report": repeat_report_path,
        "total_contigs": len(final_scaffolds),
        "primary_contigs": len(primary_scaffolds),
        "total_length_bp": sum(s["length"] for s in final_scaffolds),
        "primary_length_bp": sum(s["length"] for s in primary_scaffolds),
        "duration_seconds": dur,
        "stage_timings": stage_timings,
        "bridge_stats": bridge_stats,
        "polypolish_stats": polypolish_stats,
        "scaffolds": [
            {
                "name": s["name"],
                "length": s["length"],
                "circular": s["circular"],
                "mean_depth": s["mean_depth"],
                "span_reads": s["span_reads"],
                "is_primary": s.get("is_primary", True),
                "classification": s.get("classification", ""),
                "sequence": s["sequence"],
            }
            for s in final_scaffolds
        ],
    }
    with open(os.path.join(out_dir, "hybrid_assembly_manifest.json"), "w", encoding="utf-8") as f:
        json.dump(
            {k: v for k, v in manifest_data.items() if k != "scaffolds"}
            | {"scaffolds": [{sk: sv for sk, sv in sc.items() if sk != "sequence"} for sc in manifest_data["scaffolds"]]},
            f,
            ensure_ascii=False,
            indent=2,
        )
    return manifest_data
