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
    仅在存在兼容自重叠或明确首尾微重叠验证时标闭环，避免无自重叠证据时强标闭环。
    返回: (trimmed_seq, is_circular, span_count)
    """
    if not seq or len(seq) < min_period:
        return seq, False, 0

    if circ_span_reads >= min_support:
        check_w = min(len(seq) // 4, 5000)
        tail_probe = seq[-check_w:]
        head_probe = seq[:check_w]
        ovlp, _ed = find_overlap_edlib(tail_probe, head_probe, min_overlap=40, max_divergence=0.03)
        if ovlp > 0:
            return seq[:-ovlp], True, circ_span_reads

    trimmed_seq, is_circ, _period = trim_circular_wrap(seq, min_period=min_period, min_overhang=40)
    if is_circ:
        return trimmed_seq, True, circ_span_reads

    if circ_span_reads >= min_support:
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
    """移除读段坐标上被更优比对严重包裹的冗余重叠命中。"""
    if len(hits) <= 1:
        return hits
    ordered = sorted(
        hits,
        key=lambda h: (-(h["aln_len"]), -(h["nmatch"] / max(1, h["aln_len"])), -h["mapq"], h["q_st"]),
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
) -> List[Tuple[NodeOri, ...]]:
    """
    在精确 dBG overlap 图上有界 DFS 查找连接 start -> ... -> goal 的内部路径。
    以预计新增碱基长度约束剪枝，避免组合爆炸。
    """
    tol = max(250, int(abs(expected_added_bp) * 0.25) + 150)
    lo = expected_added_bp - tol
    hi = max(tol, expected_added_bp + tol)
    results: List[Tuple[NodeOri, ...]] = []
    # 状态: (node, path_tuple, added_bp_excluding_goal)
    stack: List[Tuple[NodeOri, Tuple[NodeOri, ...], int]] = [(start, (), 0)]
    visited_states = 0
    max_states = 4000

    while stack and len(results) < max_paths and visited_states < max_states:
        node, mid_path, added_bp = stack.pop()
        visited_states += 1
        nbrs = out_edges.get(node)
        if not nbrs:
            continue
        for nxt, ovlp in nbrs.items():
            if nxt == goal:
                # 到达目标时只扣除了 goal 的前缀 overlap，总新增长度 ≈ added_bp - ovlp
                net_added = added_bp - ovlp
                if lo <= net_added <= hi or (not mid_path):
                    results.append(mid_path)
                continue
            if len(mid_path) >= max_hops:
                continue
            # 防止无限自环，但允许在长跨度下重复经过同一节点最多 2 次
            if mid_path.count(nxt) >= 2:
                continue
            nxt_len = len(unitig_dict[nxt[0]])
            step_add = nxt_len - ovlp
            new_added = added_bp + step_add
            if new_added > hi + 200:
                continue
            stack.append((nxt, mid_path + (nxt,), new_added))
    return results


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
) -> Tuple[Optional[Tuple[NodeOri, ...]], str]:
    """尝试用精确 dBG 路径填补 src_node -> dst_node 间隙，必要时用长读长 k-mer 消歧。"""
    cand_paths = _find_dbg_paths(
        src_node, dst_node, out_edges, unitig_dict, expected_added_bp=expected_gap_bp
    )
    if not cand_paths:
        return None, "none"
    if len(cand_paths) == 1:
        return cand_paths[0], "dbg_unique"
    if not read_gap_seqs:
        return None, "dbg_ambiguous_no_reads"

    scored: List[Tuple[float, Tuple[NodeOri, ...]]] = []
    for cp in cand_paths:
        seq_cp = _materialize_node_path(list(cp), unitig_dict, out_edges) if cp else ""
        # 加上两侧锚点各 100bp 作为上下文提高气泡 k-mer 区分度
        left_ctx = _oriented_seq(unitig_dict, src_node)[-100:]
        right_ctx = _oriented_seq(unitig_dict, dst_node)[:100]
        sc = _kmer_score(left_ctx + seq_cp + right_ctx, read_gap_seqs, k=15)
        scored.append((sc, cp))
    scored.sort(key=lambda x: -x[0])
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
        # 极短间隙直接用逐位保守共识或模板，避免 racon 窗口过小报错
        return template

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
        consensus = template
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
            if lo <= len(cand_cons) <= hi:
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


def _stitch_cons_into_pair(
    left_buf: str,
    cons: str,
    right_seq: str,
    is_last: bool,
    skip_last_anchor: bool,
) -> Tuple[str, int]:
    """将共识补洞序列与左右锚点精确对齐修剪重叠后缝合，避免产生重复侧翼 Indel。"""
    ov_l = 0
    ov_r = 0
    if cons:
        lw = min(len(left_buf), 300)
        cw = min(len(cons), 300)
        if lw >= 25 and cw >= 25:
            cand_l, _ = find_overlap_edlib(left_buf[-lw:], cons[:cw], min_overlap=25, max_divergence=0.06)
            ov_l = cand_l
        rw = min(len(right_seq), 300)
        if rw >= 25 and cw >= 25:
            cand_r, _ = find_overlap_edlib(cons[-cw:], right_seq[:rw], min_overlap=25, max_divergence=0.06)
            ov_r = cand_r
    body = cons[ov_l:] if ov_l < len(cons) else ""
    if is_last and skip_last_anchor:
        return left_buf + body, ov_r
    return left_buf + body + right_seq[ov_r:], 0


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
) -> Tuple[str, List[NodeOri], int]:
    """
    构造两个唯一锚点 (L, sL) -> (R, sR) 之间的完整过渡序列。
    优先使用高支持 repeat mid_path + 精确 dBG 多跳寻路，
    缺失间隙使用预取读段缓存执行 <60bp 极速多数投票或 >=60bp racon 共识补洞；
    无充分跨越读段 (<3 条有效) 时诚实返回科学 N 占位。
    返回: (middle_seq, used_repeat_nodes, right_trim_ovlp)
    """
    src, dst = pair_key
    mid_counter = transition_midpaths.get(pair_key, Counter())
    gap_map = transition_gaps.get(pair_key, {})
    med_gap = int(median(gap_map.values())) if gap_map else 0

    best_mid: Tuple[NodeOri, ...] = ()
    if mid_counter:
        ranked = sorted(
            mid_counter.items(),
            key=lambda kv: (kv[1] >= 2 and len(kv[0]) > 0, kv[1], len(kv[0])),
            reverse=True,
        )
        best_mid = ranked[0][0]

    edge_gap_seqs = _extract_gap_seqs_from_cache(transition_gap_slices.get(pair_key, []), read_cache)

    def _fill_subgap(u_a: NodeOri, u_b: NodeOri, est_bp: int) -> Optional[str]:
        sub_seqs = _extract_gap_seqs_from_cache(pair_gap_slices.get((u_a, u_b), []), read_cache)
        use_seqs = sub_seqs if len(sub_seqs) >= 3 else (edge_gap_seqs if len(expanded_chain) == 2 else [])
        if len(use_seqs) < 3:
            return None
        sub_med = round(median(len(s) for s in use_seqs))
        if sub_med == 0 and abs(est_bp) <= 2:
            return ""
        if 0 < sub_med < 60:
            short_c = _consensus_short_gap(use_seqs)
            if short_c is not None and "N" not in short_c:
                stats["short_consensus_gaps_filled"] = stats.get("short_consensus_gaps_filled", 0) + 1
                return short_c
        if enable_racon and sub_med >= 40:
            cons = _racon_consensus_gap(use_seqs, threads=threads)
            if cons:
                stats["racon_consensus_gaps_filled"] += 1
                return cons
        return None

    node_chain: List[NodeOri] = [src] + list(best_mid) + [dst]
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
                sum_mid = sum(len(unitig_dict[n[0]]) for n in best_mid)
                est_gap = max(0, med_gap - sum_mid)
            dbg_mid, _dbg_kind = _resolve_gap_with_dbg(
                u_a, u_b, unitig_dict, out_edges, expected_gap_bp=est_gap, read_gap_seqs=edge_gap_seqs
            )
            if dbg_mid is not None:
                expanded_chain.extend(dbg_mid)
                all_reused.extend(dbg_mid)
                stats["dbg_path_filled_hops"] += len(dbg_mid) + 1
        expanded_chain.append(u_b)

    all_reused.extend(best_mid)

    # 优先保留已精确拼好的 0-Indel Illumina Unitig 序列，仅对缺失的小子间隙做局部共识填补！
    # 避免用 ONT racon 共识粗暴覆写整段 5kb 高保真 rRNA unitig。
    cur_buf = _oriented_seq(unitig_dict, expanded_chain[0])
    start_len = len(cur_buf)
    dst_trim = 0
    subgap_failed = False

    for idx in range(len(expanded_chain) - 1):
        u_a = expanded_chain[idx]
        u_b = expanded_chain[idx + 1]
        is_last = idx == len(expanded_chain) - 2
        seq_b = _oriented_seq(unitig_dict, u_b)
        dbg_ov = out_edges.get(u_a, {}).get(u_b, 0)

        stitched, ov_used, _kind = _stitch_pair_exact(cur_buf, seq_b, dbg_ovlp=dbg_ov)
        if stitched:
            if is_last and skip_last_anchor:
                dst_trim = ov_used
            else:
                cur_buf = stitched
        else:
            cons = _fill_subgap(u_a, u_b, est_bp=med_gap if len(expanded_chain) == 2 else 0)
            if cons is not None:
                cur_buf, dst_trim_c = _stitch_cons_into_pair(cur_buf, cons, seq_b, is_last, skip_last_anchor)
                if is_last and skip_last_anchor:
                    dst_trim = dst_trim_c
            else:
                subgap_failed = True
                n_len = max(10, min(med_gap, 200)) if med_gap > 0 else 20
                pad = "N" * n_len
                if is_last and skip_last_anchor:
                    cur_buf = cur_buf + pad
                    dst_trim = 0
                else:
                    cur_buf = cur_buf + pad + seq_b

    # 若逐子间隙修补仍留下未解决的 N 断口（例如高度破碎的 VNTR 微卫星），
    # 且整条大边自身有充足完整跨越长读段，才退回整段 racon 共识一次性无缝填补
    if subgap_failed and len(expanded_chain) > 2 and enable_racon and len(edge_gap_seqs) >= 3:
        sub_med = round(median(len(s) for s in edge_gap_seqs))
        if sub_med >= 40:
            full_cons = _racon_consensus_gap(edge_gap_seqs, threads=threads)
            if full_cons:
                src_seq = _oriented_seq(unitig_dict, src)
                dst_seq = _oriented_seq(unitig_dict, dst)
                joined, dst_trim_f = _stitch_cons_into_pair(src_seq, full_cons, dst_seq, skip_last_anchor, skip_last_anchor)
                stats["racon_consensus_gaps_filled"] += 1
                mid_out = joined[len(src_seq):] if skip_first_anchor else joined
                return mid_out, all_reused, dst_trim_f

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

        # 高深度孤立长 unitig（>=20kb 且无 dBG/LR 双向分叉）不因高深度误判为 repeat
        if high_depth and length >= 20000 and not dbg_branch and not lr_branch:
            high_depth = False
        if high_depth or (dbg_branch and length <= 15000) or (lr_branch and length <= 12000 and depth >= 1.35 * base_depth):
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
                    has_cigar = any(tok.startswith("cg:Z:") for tok in parts[12:])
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


def _solve_hybrid_bridges(
    clean_chains, unique_nodes, repeat_nodes, independent_circular, circular_spanning_reads, unitig_dict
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
                if u1 == u2:
                    mid_hits = ch[pos_a + 1 : pos_b]
                    if s1 == s2 and _at_oriented_end(h1, "exit") and _at_oriented_end(h2, "entry"):
                        circular_spanning_reads[u1].add(r_id)
                        if mid_hits:
                            _merge_transition_edge(
                                t_reads, t_mids, t_gaps, t_slices,
                                (u1, s1), (u2, s2), tuple((mh["target"], mh["strand"]) for mh in mid_hits),
                                r_id, int(h2["q_st"]) - int(h1["q_en"]), (int(h1["q_en"]), int(h2["q_st"])),
                            )
                    continue
                mid_hits = ch[pos_a + 1 : pos_b]
                end_ok = is_terminal_bridge(h1, h2) if not mid_hits else (_at_oriented_end(h1, "exit") and _at_oriented_end(h2, "entry"))
                if end_ok:
                    _merge_transition_edge(
                        t_reads, t_mids, t_gaps, t_slices,
                        (u1, s1), (u2, s2), tuple((mh["target"], mh["strand"]) for mh in mid_hits),
                        r_id, int(h2["q_st"]) - int(h1["q_en"]), (int(h1["q_en"]), int(h2["q_st"])),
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
        if out_clear and in_clear:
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
        mid_c = transition_midpaths.get((src, dst), Counter())
        best_m = sorted(mid_c.items(), key=lambda kv: (kv[1] >= 2 and len(kv[0]) > 0, kv[1], len(kv[0])), reverse=True)[0][0] if mid_c else ()
        chain_tmp = [src] + list(best_m) + [dst]
        needs_reads = False
        for ua, ub in zip(chain_tmp, chain_tmp[1:]):
            if not _stitch_pair_exact(_oriented_seq(unitig_dict, ua), _oriented_seq(unitig_dict, ub), out_edges.get(ua, {}).get(ub, 0))[0]:
                needs_reads = True
                for sl in pair_gap_slices.get((ua, ub), [])[:30]:
                    wanted.add(sl[0])
        if needs_reads:
            for sl in transition_gap_slices.get((src, dst), [])[:30]:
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


def _build_pair_gap_slices(clean_chains) -> Dict[Tuple[NodeOri, NodeOri], List[Tuple[str, int, int, bool]]]:
    pair_gap_slices: Dict[Tuple[NodeOri, NodeOri], List[Tuple[str, int, int, bool]]] = defaultdict(list)
    for r_id, ch in clean_chains:
        for h1, h2 in zip(ch, ch[1:]):
            if h1["target"] == h2["target"]:
                continue
            n1, n2 = (h1["target"], h1["strand"]), (h2["target"], h2["strand"])
            st_q, en_q = int(h1["q_en"]), int(h2["q_st"])
            if en_q >= st_q and (en_q - st_q) <= 50000:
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
    """尝试加载同目录含真实 L 边的 assembly.gfa；无 L 边时记录日志并交由调用方回退。"""
    if not prefer_full_unitigs:
        return None
    gfa_path = os.path.join(os.path.dirname(os.path.abspath(unitigs_fa)), "assembly.gfa")
    if not os.path.exists(gfa_path):
        return None
    gfa_records, gfa_out, gfa_in, gfa_k = _load_hybrid_gfa(gfa_path)
    if gfa_records and (gfa_out or gfa_in):
        orig_names = _resolve_gfa_orig_names(unitigs_fa, gfa_records)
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
    ) = _solve_hybrid_bridges(clean_chains, unique_nodes, repeat_nodes, independent_circular, circular_spanning_reads, unitig_dict)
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

    def _next_step_with_seq(src: NodeOri, dst: NodeOri) -> Tuple[str, List[NodeOri], int]:
        mid_seq, reused, dst_trim = _select_edge_with_consensus(
            (src, dst), transition_midpaths, transition_gaps, transition_gap_slices,
            pair_gap_slices, read_cache, unitig_dict, out_edges, threads, bridge_stats,
            enable_racon=enable_racon, skip_first_anchor=True, skip_last_anchor=True,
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
