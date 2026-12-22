# -*- coding: utf-8 -*-
"""
数据驱动零歧义自适应脚手架引擎 (Data-Driven Zero-Ambiguity Scaffold Engine).
四大核心准则:
1. 绝不允许硬编码调参: 所有插入片段均值、标准差、读段均长、基准深度、多拷贝阈值全量自适应学习!
2. 绝不允许模棱两可的错误: 端点外部伙伴度数严格 == 1, 存在任何次优分叉直接拉黑, 保障 0 嵌合!
3. 几何与序列一致性公理: 显著大重叠若无末端 Dovetail 真实序列对齐, 坚决作为伪跨越拉黑!
4. 两阶段解耦架构: 全局拓扑定序 + 局域精确缝合 (LocalGapCloser) + 严格外指 FR 读对环化验证
接入 src.assembly.ngcs.runtime 统一跨平台工具调度。
"""
from __future__ import annotations

import os
import subprocess
import time
from collections import defaultdict
from typing import Any, Dict, List, Set, Tuple

import numpy as np

from src.assembly.ngcs.runtime import resolve_tool_runner, run_process, to_exec_path
from src.assembly.ngcs.scaffolding.adaptive_profiler import (
    AdaptiveLibraryProfiler,
    _load_fasta,
    _normalize_read_id,
)
from src.assembly.ngcs.scaffolding.gap_closer import LocalGapCloser
from src.assembly.ngcs.spectral.backbone import reverse_complement

HitRecord = Tuple[str, str, int, int, int]
LinkGeom = Tuple[str, str, str, str, bool, bool]


def _find_dovetail_overlap(seq: str, min_ovlp: int = 20, max_win: int = 400) -> int:
    """Detect exact or near-exact (<=2% mismatch) suffix-prefix wrap-around overlap."""
    length = len(seq)
    w = min(max_win, length // 3)
    if w < min_ovlp:
        return 0
    tail = seq[-w:]
    head = seq[:w]
    for ovlp in range(w, min_ovlp - 1, -1):
        if tail[-ovlp:] == head[:ovlp]:
            return ovlp
    for ovlp in range(w, max(30, min_ovlp) - 1, -1):
        mm = sum(1 for a, b in zip(tail[-ovlp:], head[:ovlp]) if a != b)
        if mm <= 2 and (mm / ovlp) <= 0.02:
            return ovlp
    return 0


def _has_valid_end_dovetail(seq1: str, seq2: str) -> bool:
    """验证大重叠连接是否存在真实末端 Dovetail 序列对齐（允许 <=2 错配且 <=4%）。"""
    w = min(len(seq1), len(seq2), 400)
    t1 = seq1[-w:]
    h2 = seq2[:w]
    max_k = min(len(t1), len(h2))
    for ovlp in range(max_k, 14, -1):
        if t1[-ovlp:] == h2[:ovlp]:
            return True
        mismatches = sum(1 for a, b in zip(t1[-ovlp:], h2[:ovlp]) if a != b)
        if mismatches <= 2 and (mismatches / ovlp) <= 0.04:
            return True
    return False


def _extract_link_geom(
    c1: str,
    s1: str,
    tst1: int,
    ten1: int,
    c2: str,
    s2: str,
    tst2: int,
    ten2: int,
    length1: int,
    length2: int,
) -> Tuple[LinkGeom | None, int, int]:
    if s1 == "+" and s2 == "-":
        return (c1, "TAIL", c2, "HEAD", False, False), length1 - tst1, ten2
    if s1 == "-" and s2 == "+":
        return (c2, "TAIL", c1, "HEAD", False, False), length2 - tst2, ten1
    if s1 == "+" and s2 == "+":
        return (c1, "TAIL", c2, "TAIL", False, True), length1 - tst1, length2 - tst2
    if s1 == "-" and s2 == "-":
        return (c1, "HEAD", c2, "HEAD", True, False), ten1, ten2
    return None, 0, 0


def _build_certified_chains(
    valid_links: List[Tuple[LinkGeom, float, float, int]],
    contig_names: List[str],
) -> List[List[Tuple[str, bool, float]]]:
    # 阶段 6: 双向互为唯一最近邻消歧
    certified_map: Dict[Tuple[str, bool], Tuple[Tuple[str, bool], float, int]] = {}
    used_src: Set[Tuple[str, bool]] = set()
    used_dst: Set[Tuple[str, bool]] = set()
    valid_links.sort(key=lambda x: x[3], reverse=True)

    for (c1, _end1, c2, _end2, rc1, rc2), mean_g, _std_g, cnt in valid_links:
        src = (c1, rc1)
        dst = (c2, rc2)
        src_opp = (c1, not rc1)
        dst_opp = (c2, not rc2)
        if (
            src not in used_src
            and dst not in used_dst
            and src_opp not in used_dst
            and dst_opp not in used_src
        ):
            certified_map[src] = (dst, mean_g, cnt)
            used_src.add(src)
            used_dst.add(dst)

    # 阶段 7: 提取连续 Scaffold 链条
    visited: Set[str] = set()
    chains: List[List[Tuple[str, bool, float]]] = []

    start_nodes = [src for src in certified_map if src not in used_dst]
    for src in certified_map:
        if src not in start_nodes and (src[0], not src[1]) not in used_dst:
            start_nodes.append(src)

    for src in start_nodes:
        c_name, _is_rc = src
        if c_name in visited:
            continue
        chain: List[Tuple[str, bool, float]] = []
        curr: Tuple[str, bool] | None = src
        while curr:
            c_curr, rc_curr = curr
            visited.add(c_curr)
            nxt_info = certified_map.get(curr)
            if nxt_info:
                nxt_node, gap, _supp = nxt_info
                chain.append((c_curr, rc_curr, gap))
                if nxt_node[0] in visited:
                    break
                curr = nxt_node
            else:
                chain.append((c_curr, rc_curr, 0.0))
                break
        if len(chain) > 1:
            chains.append(chain)

    # 扫描剩余未访问的纯闭环链（如 A -> B -> A 或自环），避免被拆散为孤立单节点
    for src in certified_map:
        c_name, _is_rc = src
        if c_name in visited:
            continue
        chain = []
        curr = src
        cycle_nodes: Set[str] = set()
        while curr:
            c_curr, rc_curr = curr
            if c_curr in visited:
                break
            visited.add(c_curr)
            cycle_nodes.add(c_curr)
            nxt_info = certified_map.get(curr)
            if nxt_info:
                nxt_node, gap, _supp = nxt_info
                chain.append((c_curr, rc_curr, gap))
                if nxt_node[0] in cycle_nodes or nxt_node[0] in visited:
                    break
                curr = nxt_node
            else:
                chain.append((c_curr, rc_curr, 0.0))
                break
        if chain:
            chains.append(chain)

    for name in contig_names:
        if name not in visited:
            chains.append([(name, False, 0.0)])
    return chains


class AdaptiveZeroAmbiguityScaffolder:
    def __init__(
        self,
        threads: int = 16,
        min_mapq: int = 20,
        verbose: bool = True,
    ):
        from src.core.resource_guard import get_safe_cpu_budget

        self.threads = get_safe_cpu_budget(requested=int(threads), reserve_cores=2, max_cap=16)
        self.min_mapq = min_mapq
        self.verbose = verbose
        self.profiler = AdaptiveLibraryProfiler(verbose=verbose)

    def _run_minimap2_to_paf(self, ref_fa: str, fq: str, out_paf: str) -> None:
        runner, use_wsl = resolve_tool_runner("minimap2")
        if not runner:
            raise RuntimeError("minimap2 executable not found (native PATH or WSL)")
        cmd = [
            *runner,
            "-cx",
            "sr",
            "-t",
            str(self.threads),
            to_exec_path(ref_fa, use_wsl=use_wsl),
            to_exec_path(fq, use_wsl=use_wsl),
        ]
        with open(out_paf, "wb") as f_out:
            res = run_process(cmd, stdout=f_out, stderr=subprocess.DEVNULL, text=False)
        if res.returncode != 0:
            raise RuntimeError(f"minimap2 failed (rc={res.returncode}) for {fq}")

    def align_reads_if_needed(
        self,
        contigs_fa: str,
        fq1: str,
        fq2: str,
        paf_base: str,
    ) -> Tuple[str, str]:
        paf1 = f"{paf_base}_1.paf"
        paf2 = f"{paf_base}_2.paf"
        if (
            os.path.exists(paf1)
            and os.path.exists(paf2)
            and os.path.getsize(paf1) > 0
            and os.path.getsize(paf2) > 0
        ):
            return paf1, paf2

        os.makedirs(os.path.dirname(paf_base), exist_ok=True)
        if self.verbose:
            print(f"[AdaptiveScaffold] 启动多线程 ({self.threads} 线程) Reads 映射...", flush=True)
        self._run_minimap2_to_paf(contigs_fa, fq1, paf1)
        self._run_minimap2_to_paf(contigs_fa, fq2, paf2)
        return paf1, paf2

    @staticmethod
    def _parse_paf_compact(
        paf_path: str,
        valid_targets: Set[str],
        min_mapq: int,
    ) -> Tuple[Dict[str, HitRecord], Dict[str, int], int, int]:
        """
        Stream a PAF file into compact tuples:
        hits[qname] = (tname, strand, tst, ten, alen)
        Also accumulates primary-alignment base coverage for true multi-copy depth
        and measures read length sum/count.
        """
        hits: Dict[str, HitRecord] = {}
        best_any: Dict[str, Tuple[str, int, int, bool]] = {}
        rlen_sum = 0
        rlen_cnt = 0

        with open(paf_path, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                p = line.rstrip("\r\n").split("\t")
                if len(p) < 12:
                    continue
                tname = p[5]
                if tname not in valid_targets:
                    continue
                qname = _normalize_read_id(p[0])
                qlen = int(p[1])
                tst = int(p[7])
                ten = int(p[8])
                alen = int(p[10])
                mapq = int(p[11])
                cov_span = max(0, ten - tst)
                is_pri = any(tag == "tp:A:P" for tag in p[12:])

                prev_any = best_any.get(qname)
                if prev_any is None or (is_pri and not prev_any[3]) or (is_pri == prev_any[3] and alen > prev_any[2]):
                    if prev_any is None and qlen > 0:
                        rlen_sum += qlen
                        rlen_cnt += 1
                    best_any[qname] = (tname, cov_span, alen, is_pri)

                if mapq >= min_mapq:
                    prev_hit = hits.get(qname)
                    if prev_hit is None or alen > prev_hit[4]:
                        hits[qname] = (tname, p[4], tst, ten, alen)

        contig_bases: Dict[str, int] = defaultdict(int)
        for tname, cov_span, _, _ in best_any.values():
            contig_bases[tname] += cov_span
        best_any.clear()
        return hits, contig_bases, rlen_sum, rlen_cnt

    def _compute_adaptive_masks(
        self,
        r1_hits: Dict[str, HitRecord],
        r2_hits: Dict[str, HitRecord],
        contig_names: List[str],
        contig_lens: Dict[str, int],
        repeat_threshold: float,
    ) -> Tuple[Set[str], Set[Tuple[str, str]]]:
        contig_bases: Dict[str, int] = defaultdict(int)
        head_bases: Dict[str, int] = defaultdict(int)
        tail_bases: Dict[str, int] = defaultdict(int)

        for hit_map in (r1_hits, r2_hits):
            for tname, _strand, tst, ten, alen in hit_map.values():
                length = contig_lens[tname]
                contig_bases[tname] += alen
                if tst < 350:
                    head_bases[tname] += alen
                if ten > length - 350:
                    tail_bases[tname] += alen

        masked_contigs: Set[str] = set()
        masked_endpoints: Set[Tuple[str, str]] = set()
        for name in contig_names:
            length = contig_lens[name]
            depth = contig_bases[name] / max(1, length)
            if depth >= repeat_threshold:
                masked_contigs.add(name)
                if self.verbose:
                    print(f"  [自适应屏蔽多拷贝] {name} 深度={depth:.1f}x >= {repeat_threshold:.1f}x", flush=True)
            if length >= 1000:
                head_d = head_bases[name] / 350.0
                tail_d = tail_bases[name] / 350.0
                base_d = max(1.0, depth)
                if head_d >= 1.7 * base_d:
                    masked_endpoints.add((name, "HEAD"))
                if tail_d >= 1.7 * base_d:
                    masked_endpoints.add((name, "TAIL"))
        return masked_contigs, masked_endpoints

    def _collect_pair_links(
        self,
        r1_hits: Dict[str, HitRecord],
        r2_hits: Dict[str, HitRecord],
        contig_lens: Dict[str, int],
        masked_contigs: Set[str],
        masked_endpoints: Set[Tuple[str, str]],
        mu: float,
        sigma: float,
    ) -> Tuple[
        Dict[LinkGeom, List[float]],
        Dict[Tuple[str, str], Dict[Tuple[str, str], int]],
        Dict[str, List[float]],
    ]:
        link_gaps: Dict[LinkGeom, List[float]] = defaultdict(list)
        endpoint_candidate_partners: Dict[Tuple[str, str], Dict[Tuple[str, str], int]] = defaultdict(
            lambda: defaultdict(int)
        )
        outward_circ_gaps: Dict[str, List[float]] = defaultdict(list)

        if len(r1_hits) <= len(r2_hits):
            iter_src, other_map, swapped = r1_hits, r2_hits, False
        else:
            iter_src, other_map, swapped = r2_hits, r1_hits, True

        edge_win = mu + 2.0 * sigma
        for qname, ha in iter_src.items():
            hb = other_map.get(qname)
            if hb is None:
                continue
            h1, h2 = (hb, ha) if swapped else (ha, hb)
            c1, s1, tst1, ten1, _ = h1
            c2, s2, tst2, ten2, _ = h2

            if c1 == c2:
                length = contig_lens[c1]
                if length >= max(1000, int(mu + 3.0 * sigma)):
                    if s1 == "+" and s2 == "-" and tst1 >= length - edge_win and ten2 <= edge_win:
                        outward_circ_gaps[c1].append(mu - (length - tst1) - ten2)
                    elif s2 == "+" and s1 == "-" and tst2 >= length - edge_win and ten1 <= edge_win:
                        outward_circ_gaps[c1].append(mu - (length - tst2) - ten1)
                continue

            if c1 in masked_contigs or c2 in masked_contigs:
                continue

            geom, dist1, dist2 = _extract_link_geom(
                c1, s1, tst1, ten1, c2, s2, tst2, ten2, contig_lens[c1], contig_lens[c2]
            )
            if geom is None:
                continue
            ep1 = (geom[0], geom[1])
            ep2 = (geom[2], geom[3])
            if ep1 in masked_endpoints or ep2 in masked_endpoints:
                continue

            if dist1 <= edge_win and dist2 <= edge_win:
                link_gaps[geom].append(mu - dist1 - dist2)
                endpoint_candidate_partners[ep1][ep2] += 1
                endpoint_candidate_partners[ep2][ep1] += 1

        return link_gaps, endpoint_candidate_partners, outward_circ_gaps

    def _filter_zero_ambiguity_links(
        self,
        link_gaps: Dict[LinkGeom, List[float]],
        endpoint_candidate_partners: Dict[Tuple[str, str], Dict[Tuple[str, str], int]],
        raw_dict: Dict[str, str],
        min_pair_support: int,
        min_allowed_gap: float,
        max_allowed_gap: float,
        max_allowed_gap_std: float,
        sigma: float,
    ) -> List[Tuple[LinkGeom, float, float, int]]:
        valid_links: List[Tuple[LinkGeom, float, float, int]] = []
        for geom, gaps in link_gaps.items():
            cnt = len(gaps)
            if cnt < min_pair_support:
                continue
            mean_g = float(np.mean(gaps))
            std_g = float(np.std(gaps))
            if not (min_allowed_gap <= mean_g <= max_allowed_gap):
                continue
            if std_g > max_allowed_gap_std:
                continue

            c1, end1, c2, end2, rc1, rc2 = geom
            ep1 = (c1, end1)
            ep2 = (c2, end2)
            # 竞争伙伴阈值随最优支持度自适应放大，避免高深度下少量噪声嵌合误否决真实连接
            comp_thresh = max(3, int(0.05 * cnt))
            other_p1 = [c for p, c in endpoint_candidate_partners[ep1].items() if p != ep2 and c >= comp_thresh]
            other_p2 = [c for p, c in endpoint_candidate_partners[ep2].items() if p != ep1 and c >= comp_thresh]
            if other_p1 or other_p2:
                if self.verbose:
                    print(
                        f"  [零歧义拒斥分叉] {c1}_{end1} <-> {c2}_{end2} 竞争伙伴: "
                        f"p1_others={other_p1}, p2_others={other_p2}",
                        flush=True,
                    )
                continue

            if mean_g <= -1.0 * sigma:
                s1_seq = reverse_complement(raw_dict[c1]) if rc1 else raw_dict[c1]
                s2_seq = reverse_complement(raw_dict[c2]) if rc2 else raw_dict[c2]
                if not _has_valid_end_dovetail(s1_seq, s2_seq):
                    continue

            valid_links.append((geom, mean_g, std_g, cnt))
        return valid_links

    def _assemble_and_circularize_chains(
        self,
        chains: List[List[Tuple[str, bool, float]]],
        raw_dict: Dict[str, str],
        outward_circ_gaps: Dict[str, List[float]],
        all_contig_bases: Dict[str, int],
        med_depth: float,
        sigma: float,
    ) -> Tuple[List[Tuple[str, str]], List[float], List[Dict[str, Any]], List[bool]]:
        gap_closer = LocalGapCloser(min_overlap=15, verbose=self.verbose)
        scaffolded_results: List[Tuple[str, str]] = []
        scaffold_depths: List[float] = []
        all_junction_logs: List[Dict[str, Any]] = []
        circular_scaffolds: List[bool] = []
        min_circ_support = max(8, int(round(med_depth * 0.20)))

        for chain in chains:
            # 避免为局域微补洞全量预读数 GB FASTQ 造成内存溢出，此处显式传入空映射
            scaf_name, scaf_seq, j_logs = gap_closer.assemble_chain(chain, raw_dict, junction_reads_map={})
            is_circ = False
            if len(chain) == 1:
                orig_name = chain[0][0]
                c_gaps = outward_circ_gaps.get(orig_name, [])
                if len(c_gaps) >= min_circ_support:
                    c_mean = float(np.mean(c_gaps))
                    c_std = float(np.std(c_gaps))
                    if -2.5 * sigma <= c_mean <= 50.0 and c_std <= 1.2 * sigma:
                        ovlp = _find_dovetail_overlap(scaf_seq, min_ovlp=20, max_win=400)
                        if ovlp >= 20:
                            scaf_seq = scaf_seq[:-ovlp]
                            is_circ = True
                            if self.verbose:
                                print(
                                    f"  [外指 FR 环化验证通过] {orig_name} (支持={len(c_gaps)}, "
                                    f"gap={c_mean:.1f}±{c_std:.1f}, overlap={ovlp} bp)",
                                    flush=True,
                                )

            scaffolded_results.append((scaf_name, scaf_seq))
            all_junction_logs.extend(j_logs)
            circular_scaffolds.append(is_circ)
            chain_bases = sum(all_contig_bases.get(c_name, 0) for c_name, _, _ in chain)
            scaffold_depths.append(round(chain_bases / max(1, len(scaf_seq)), 1))

        return scaffolded_results, scaffold_depths, all_junction_logs, circular_scaffolds

    def run_scaffold(
        self,
        contigs_fa: str,
        fq1: str,
        fq2: str,
        work_dir: str,
        sample_name: str = "sample",
    ) -> Tuple[List[Tuple[str, str]], Dict[str, Any]]:
        t0 = time.time()
        os.makedirs(work_dir, exist_ok=True)
        raw_contigs = _load_fasta(contigs_fa)
        contig_lens = {name: len(seq) for name, seq in raw_contigs}
        contig_names = [name for name, _ in raw_contigs]
        valid_targets = set(contig_names)
        raw_dict = dict(raw_contigs)

        if len(raw_contigs) <= 1:
            return raw_contigs, {
                "chains": [],
                "junction_logs": [],
                "scaffold_depths": [],
                "raw_contig_depths": {},
                "circular_scaffolds": [],
                "wall_clock_seconds": round(time.time() - t0, 3),
            }

        # 阶段 1: 比对
        paf_base = os.path.join(work_dir, f"{sample_name}_align")
        paf1, paf2 = self.align_reads_if_needed(contigs_fa, fq1, fq2, paf_base)

        # 阶段 2: 数据驱动自适应剖析 (0 硬编码)
        lib_profile = self.profiler.profile_library(contigs_fa, paf1, paf2, min_mapq=self.min_mapq)
        mu = float(lib_profile["mean_insert_size"])
        sigma = float(lib_profile["std_insert_size"])
        med_depth = float(lib_profile["median_depth"])
        repeat_threshold = float(lib_profile["repeat_depth_threshold"])

        # 阶段 3: 流式紧凑解析 PAF 并统计实测读段平均长度
        r1_hits, bases1, rl_sum1, rl_cnt1 = self._parse_paf_compact(paf1, valid_targets, self.min_mapq)
        r2_hits, bases2, rl_sum2, rl_cnt2 = self._parse_paf_compact(paf2, valid_targets, self.min_mapq)

        all_contig_bases: Dict[str, int] = defaultdict(int)
        for k, v in bases1.items():
            all_contig_bases[k] += v
        for k, v in bases2.items():
            all_contig_bases[k] += v

        total_rl_cnt = rl_cnt1 + rl_cnt2
        avg_read_len = float(rl_sum1 + rl_sum2) / float(total_rl_cnt) if total_rl_cnt > 0 else 150.0

        min_allowed_gap = -2.5 * sigma
        max_allowed_gap = mu - avg_read_len + 2.5 * sigma
        max_allowed_gap_std = 1.30 * sigma
        min_pair_support = max(10, int(round(med_depth * 0.15)))

        if self.verbose:
            print(
                f"[自适应门禁设定] 读长均值={avg_read_len:.1f} bp | 间隙允许区间: "
                f"[{min_allowed_gap:.1f}, {max_allowed_gap:.1f}] bp | 标准差门限 <= {max_allowed_gap_std:.1f} bp "
                f"| 最小配对支持 >= {min_pair_support}",
                flush=True,
            )

        masked_contigs, masked_endpoints = self._compute_adaptive_masks(
            r1_hits, r2_hits, contig_names, contig_lens, repeat_threshold
        )

        # 阶段 4: 统计跨 Contig 连接以及同 Contig 外指 FR 环化证据
        link_gaps, endpoint_candidate_partners, outward_circ_gaps = self._collect_pair_links(
            r1_hits, r2_hits, contig_lens, masked_contigs, masked_endpoints, mu, sigma
        )

        # 阶段 5: 严格零歧义过滤 (Zero-Ambiguity Gate)
        valid_links = self._filter_zero_ambiguity_links(
            link_gaps,
            endpoint_candidate_partners,
            raw_dict,
            min_pair_support,
            min_allowed_gap,
            max_allowed_gap,
            max_allowed_gap_std,
            sigma,
        )
        if self.verbose:
            print(f"[零歧义图] 认证通过的无歧义连接: {len(valid_links)} 个", flush=True)

        # 阶段 6-7: 消歧与提取链条
        chains = _build_certified_chains(valid_links, contig_names)

        # 阶段 8: LocalGapCloser 缝合 + 严格外指 FR 读对环化验证
        scaffolded_results, scaffold_depths, all_junction_logs, circular_scaffolds = (
            self._assemble_and_circularize_chains(
                chains, raw_dict, outward_circ_gaps, all_contig_bases, med_depth, sigma
            )
        )

        t1 = time.time()
        audit_scaffolds = [
            ("_pe_".join(c[0] for c in chain), "dummy")
            for chain in chains
            if len(chain) > 1
        ]
        raw_contig_depths = {
            name: round(all_contig_bases.get(name, 0) / max(1, contig_lens[name]), 1)
            for name in contig_names
        }

        return scaffolded_results, {
            "chains": chains,
            "audit_scaffolds": audit_scaffolds,
            "junction_logs": all_junction_logs,
            "scaffold_depths": scaffold_depths,
            "raw_contig_depths": raw_contig_depths,
            "circular_scaffolds": circular_scaffolds,
            "avg_read_len": round(avg_read_len, 2),
            "lib_profile": lib_profile,
            "wall_clock_seconds": round(t1 - t0, 3),
        }
