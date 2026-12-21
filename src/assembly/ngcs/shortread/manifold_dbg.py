# -*- coding: utf-8 -*-
# NGCS Short-Read Package: Multi-scale Manifold de Bruijn Graph with True Multi-Process Acceleration

import gzip
import os
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from typing import Any, Dict, List, Optional, Tuple

from src.assembly.ngcs.shortread.parallel_engine import (
    canonical_kmer,
    get_default_threads,
    reverse_complement,
    worker_count_kmers,
)


def _read_fastq_record(handle, path: str) -> Optional[str]:
    header = handle.readline()
    if not header:
        return None
    seq, plus, quality = handle.readline(), handle.readline(), handle.readline()
    if not seq or not plus or not quality or not header.startswith("@") or not plus.startswith("+"):
        raise ValueError(f"Malformed or truncated FASTQ record in {path}")
    seq, quality = seq.strip().upper(), quality.strip()
    if len(seq) != len(quality):
        raise ValueError(f"FASTQ sequence/quality length mismatch in {path}")
    return seq


def _read_fastq_sequences(
    fq1_path: str,
    fq2_path: Optional[str],
    max_reads: Optional[int],
) -> List[str]:
    if not fq1_path or not os.path.exists(fq1_path):
        raise FileNotFoundError(f"FASTQ R1 does not exist: {fq1_path}")
    paths = [fq1_path] + ([fq2_path] if fq2_path else [])
    if fq2_path and not os.path.exists(fq2_path):
        raise FileNotFoundError(f"FASTQ R2 does not exist: {fq2_path}")
    openers = [gzip.open if path.endswith(".gz") else open for path in paths]

    reads: List[str] = []
    with openers[0](paths[0], "rt", encoding="utf-8", errors="strict") as f1:
        if len(paths) == 1:
            while max_reads is None or max_reads <= 0 or len(reads) < max_reads:
                seq = _read_fastq_record(f1, paths[0])
                if seq is None:
                    break
                reads.append(seq)
        else:
            with openers[1](paths[1], "rt", encoding="utf-8", errors="strict") as f2:
                while max_reads is None or max_reads <= 0 or len(reads) // 2 < max_reads:
                    seq1 = _read_fastq_record(f1, paths[0])
                    seq2 = _read_fastq_record(f2, paths[1])
                    if seq1 is None or seq2 is None:
                        if seq1 is not None or seq2 is not None:
                            raise ValueError("Paired FASTQ files contain different numbers of records")
                        break
                    reads.extend((seq1, seq2))
    return reads


class ManifoldDeBruijnGraph:
    """
    Topologically simplified compact de Bruijn graph with Tip Clipper, Bulge Remover, and Multi-k Escalation.
    Supports multi-process Fastq parsing and k-mer accumulation.
    """

    def __init__(
        self,
        k: int = 55,
        min_coverage: int = 3,
        tip_length_ratio: float = 2.0,
        threads: Optional[int] = None,
        pool: Optional[Any] = None,
    ):
        self.k = k
        self.min_coverage = min_coverage
        self.tip_len_limit = int(k * tip_length_ratio)
        self.threads = threads if threads is not None else get_default_threads()
        self.pool = pool
        self.edges: Dict[str, Dict[str, int]] = defaultdict(dict)  # u -> {v: count}
        self.in_edges: Dict[str, Dict[str, int]] = defaultdict(dict)  # v -> {u: count}
        self.nodes = set()

    def add_kmer(self, kmer: str, count: int = 1) -> None:
        if "N" in kmer:
            return
        u = kmer[:-1]
        v = kmer[1:]
        self.edges[u][v] = self.edges[u].get(v, 0) + count
        self.in_edges[v][u] = self.in_edges[v].get(u, 0) + count
        self.nodes.add(u)
        self.nodes.add(v)

    def _count_reads_kmers(self, reads: List[str]) -> Counter:
        k = self.k
        kmer_counts: Counter = Counter()
        if reads and self.threads > 1 and len(reads) >= 10000:
            chunk_size = max(10000, len(reads) // self.threads)
            chunks = [(reads[i : i + chunk_size], k) for i in range(0, len(reads), chunk_size)]
            if self.pool is not None:
                for partial_dict in self.pool.map(worker_count_kmers, chunks):
                    kmer_counts.update(partial_dict)
            else:
                with ProcessPoolExecutor(max_workers=self.threads) as local_pool:
                    for partial_dict in local_pool.map(worker_count_kmers, chunks):
                        kmer_counts.update(partial_dict)
        else:
            kmer_counts.update(worker_count_kmers((reads, k)))
        return kmer_counts

    def load_from_reads(
        self,
        reads: List[str],
        extra_sequences: Optional[List[str]] = None,
        path_priors: Optional[List[str]] = None,
    ) -> None:
        k = self.k
        kmer_counts = self._count_reads_kmers(reads)

        # Extra sequences can lower the cutoff only for k-mers seen in the
        # raw reads; they never add read depth.
        guided_kmers = set()
        if extra_sequences:
            for extra_seq in extra_sequences:
                length = len(extra_seq)
                for i in range(length - k + 1):
                    kmer = extra_seq[i : i + k]
                    if "N" not in kmer and kmer_counts.get(kmer, 0) > 0:
                        guided_kmers.add(kmer)

        # A path assembled at a lower k can bridge a higher-k window that no
        # individual read spans. Represent that topology with unit support,
        # never with fabricated multi-read coverage. The path came from the
        # read graph, so its edges remain distinguishable from raw depth by
        # their capped support value of one.
        if path_priors:
            for path in path_priors:
                for i in range(len(path) - k + 1):
                    kmer = path[i : i + k]
                    if "N" in kmer:
                        continue
                    for oriented_kmer in (kmer, reverse_complement(kmer)):
                        if kmer_counts.get(oriented_kmer, 0) == 0:
                            kmer_counts[oriented_kmer] = 1
                        guided_kmers.add(oriented_kmer)

        # Filter solid kmers and build graph
        for kmer, count in kmer_counts.items():
            if count >= self.min_coverage or (count > 0 and kmer in guided_kmers):
                self.add_kmer(kmer, count)

        del kmer_counts

    def load_from_fastq(
        self,
        fq1_path: str,
        fq2_path: str,
        extra_sequences: Optional[List[str]] = None,
        max_reads: int = 2000000,
    ) -> None:
        reads = _read_fastq_sequences(fq1_path, fq2_path, max_reads)
        self.load_from_reads(reads, extra_sequences=extra_sequences)

    def remove_edge(self, u: str, v: str) -> None:
        if u in self.edges and v in self.edges[u]:
            del self.edges[u][v]
            if not self.edges[u]:
                del self.edges[u]
        if v in self.in_edges and u in self.in_edges[v]:
            del self.in_edges[v][u]
            if not self.in_edges[v]:
                del self.in_edges[v]
        if u not in self.edges and u not in self.in_edges:
            self.nodes.discard(u)
        if v not in self.edges and v not in self.in_edges:
            self.nodes.discard(v)

    def _trace_tip_edges(self, branch_node: str, start_node: str, *, forward: bool) -> List[Tuple[str, str]]:
        curr = start_node
        path_len = 1
        path_edges = [(branch_node, start_node)] if forward else [(start_node, branch_node)]
        primary_map = self.edges if forward else self.in_edges
        secondary_map = self.in_edges if forward else self.edges
        while path_len <= self.tip_len_limit:
            neighbors = primary_map.get(curr, {})
            if len(neighbors) == 0:
                return path_edges
            if len(neighbors) == 1:
                nxt_node, _nxt_cov = next(iter(neighbors.items()))
                if len(secondary_map.get(nxt_node, {})) == 1:
                    path_edges.append((curr, nxt_node) if forward else (nxt_node, curr))
                    curr = nxt_node
                    path_len += 1
                    continue
            break
        return []

    def _collect_tip_removals(self, min_tip_ratio: float) -> List[Tuple[str, str]]:
        tips_to_remove: List[Tuple[str, str]] = []
        for u in list(self.edges.keys()):
            outs = self.edges.get(u, {})
            if len(outs) > 1:
                max_cov = max(outs.values())
                for v, cov in list(outs.items()):
                    if cov < max_cov * min_tip_ratio:
                        tips_to_remove.extend(self._trace_tip_edges(u, v, forward=True))

        for v in list(self.in_edges.keys()):
            ins = self.in_edges.get(v, {})
            if len(ins) > 1:
                max_cov = max(ins.values())
                for u, cov in list(ins.items()):
                    if cov < max_cov * min_tip_ratio:
                        tips_to_remove.extend(self._trace_tip_edges(v, u, forward=False))
        return tips_to_remove

    def simplify_tips(self, max_iterations: int = 5, min_tip_ratio: float = 0.5) -> int:
        if not 0.0 <= min_tip_ratio <= 1.0:
            raise ValueError("min_tip_ratio must be between 0 and 1")
        total_pruned = 0
        for _ in range(max_iterations):
            tips_to_remove = self._collect_tip_removals(min_tip_ratio)
            if not tips_to_remove:
                break
            for u, v in set(tips_to_remove):
                self.remove_edge(u, v)
                total_pruned += 1
        return total_pruned

    def _trace_bulge_branch(self, start_node: str, start_cov: int) -> Tuple[List[str], List[Tuple[str, str]], List[int]]:
        path = [start_node]
        edges: List[Tuple[str, str]] = []
        covs = [start_cov]
        curr = start_node
        while len(path) <= self.k + 5:
            outs = self.edges.get(curr, {})
            if len(outs) != 1:
                break
            nxt, cov = next(iter(outs.items()))
            edges.append((curr, nxt))
            path.append(nxt)
            covs.append(cov)
            curr = nxt
        return path, edges, covs

    def _compare_bulge_pair(
        self, u: str, v1: str, v2: str, outs: Dict[str, int], min_minor_ratio: float
    ) -> List[Tuple[str, str]]:
        p1, e1, c1_values = self._trace_bulge_branch(v1, outs[v1])
        p2, e2, c2_values = self._trace_bulge_branch(v2, outs[v2])
        common = set(p1) & set(p2)
        if not common:
            return []
        rejoin = next(n for n in p1 if n in common)
        idx1 = p1.index(rejoin)
        idx2 = p2.index(rejoin)
        c1_mean = sum(c1_values[: max(1, idx1)]) / max(1, idx1)
        c2_mean = sum(c2_values[: max(1, idx2)]) / max(1, idx2)
        major_mean = max(c1_mean, c2_mean)
        minor_mean = min(c1_mean, c2_mean)
        if major_mean <= 0 or minor_mean / major_mean >= min_minor_ratio:
            return []
        if c1_mean >= c2_mean:
            return [(u, v2)] + e2[:idx2]
        return [(u, v1)] + e1[:idx1]

    def simplify_bulges(self, max_iterations: int = 5, min_minor_ratio: float = 0.5) -> int:
        """Remove a weaker bubble path only when its mean support is decisively lower.

        Metagenome callers can lower ``min_minor_ratio`` to preserve real
        low-abundance branches; path means avoid biasing the decision toward
        longer alleles.
        """
        if not 0.0 <= min_minor_ratio <= 1.0:
            raise ValueError("min_minor_ratio must be between 0 and 1")
        total_merged = 0
        for _ in range(max_iterations):
            bulges_to_remove: List[Tuple[str, str]] = []
            for u in list(self.edges.keys()):
                outs = self.edges.get(u, {})
                if len(outs) < 2:
                    continue
                out_nodes = list(outs.keys())
                for i in range(len(out_nodes)):
                    for j in range(i + 1, len(out_nodes)):
                        bulges_to_remove.extend(
                            self._compare_bulge_pair(u, out_nodes[i], out_nodes[j], outs, min_minor_ratio)
                        )
            if not bulges_to_remove:
                break
            for u_edge, v_edge in set(bulges_to_remove):
                self.remove_edge(u_edge, v_edge)
                total_merged += 1
        return total_merged

    def _extend_linear_unitig(self, u: str, v: str, cov: int, visited_edges: set) -> Tuple[str, List[int]]:
        visited_edges.add((u, v))
        path_seq = u + v[-1]
        path_covs = [cov]
        curr_v = v
        while len(self.in_edges.get(curr_v, {})) == 1 and len(self.edges.get(curr_v, {})) == 1:
            next_nodes = list(self.edges.get(curr_v, {}).items())
            if not next_nodes:
                break
            next_u, next_cov = next_nodes[0]
            next_edge = (curr_v, next_u)
            if next_edge in visited_edges:
                break
            visited_edges.add(next_edge)
            path_seq += next_u[-1]
            path_covs.append(next_cov)
            curr_v = next_u
        return path_seq, path_covs

    def extract_unitigs(self, min_length: int = 0) -> List[Dict]:
        visited_edges = set()
        unitigs: List[Dict] = []

        start_nodes = {
            n
            for n in list(self.nodes)
            if len(self.edges.get(n, {})) > 0
            and (len(self.in_edges.get(n, {})) != 1 or len(self.edges.get(n, {})) != 1)
        }

        for u in list(start_nodes):
            for v, cov in list(self.edges.get(u, {}).items()):
                if (u, v) in visited_edges:
                    continue
                path_seq, path_covs = self._extend_linear_unitig(u, v, cov, visited_edges)
                if len(path_seq) >= min_length:
                    unitigs.append(
                        {
                            "id": f"unitig_{len(unitigs) + 1}",
                            "sequence": path_seq,
                            "length": len(path_seq),
                            "coverage": sum(path_covs) / max(1, len(path_covs)),
                        }
                    )

        for u in list(self.edges.keys()):
            for v, cov in list(self.edges.get(u, {}).items()):
                if (u, v) in visited_edges:
                    continue
                path_seq, path_covs = self._extend_linear_unitig(u, v, cov, visited_edges)
                if len(path_seq) >= min_length:
                    unitigs.append(
                        {
                            "id": f"unitig_{len(unitigs) + 1}",
                            "sequence": path_seq,
                            "length": len(path_seq),
                            "coverage": sum(path_covs) / max(1, len(path_covs)),
                        }
                    )

        # The graph stores both read orientations. Without quotienting by
        # reverse-complement equivalence, every linear path is emitted twice
        # and downstream PE scaffolding spends evidence on duplicate nodes.
        unique_unitigs: Dict[str, Dict] = {}
        for unitig in unitigs:
            sequence = unitig["sequence"]
            canonical_sequence = min(sequence, reverse_complement(sequence))
            current = unique_unitigs.get(canonical_sequence)
            if current is None or unitig.get("coverage", 0.0) > current.get("coverage", 0.0):
                unique_unitigs[canonical_sequence] = {
                    **unitig,
                    "sequence": canonical_sequence,
                    "length": len(canonical_sequence),
                }

        result = sorted(
            unique_unitigs.values(),
            key=lambda x: (-x["length"], x["sequence"]),
        )
        for idx, unitig in enumerate(result, start=1):
            unitig["id"] = f"unitig_{idx}"
        return result


class MultiKManifoldEscalator:
    """
    Progressive multi-stage k-mer de Bruijn graph builder with True Multi-Process Acceleration.
    """

    def __init__(
        self,
        k_schedule: Optional[List[int]] = None,
        min_cov_schedule: Optional[List[int]] = None,
        threads: Optional[int] = None,
        pool: Optional[Any] = None,
    ):
        self.k_schedule = k_schedule or [21, 33, 55, 77]
        self.min_cov_schedule = min_cov_schedule or [2, 2, 3, 3]
        self.threads = threads if threads is not None else get_default_threads()
        self.pool = pool

    def _merge_low_abundance_unitigs(self, tier_unitigs: List[Tuple[int, List[Dict]]]) -> List[Dict]:
        """Keep novel lower-k paths while suppressing reverse-complement and near-total duplicates."""
        if not tier_unitigs:
            return []

        ordered_tiers = sorted(tier_unitigs, key=lambda item: item[0], reverse=True)
        highest_k = ordered_tiers[0][0]
        min_k = min(self.k_schedule)
        covered_kmers = set()
        seen_orbits = set()
        merged: List[Dict] = []

        for tier_k, candidates in ordered_tiers:
            for unitig in sorted(
                candidates,
                key=lambda item: (-item["length"], -item.get("coverage", 0.0), item["sequence"]),
            ):
                sequence = unitig["sequence"]
                orbit = min(sequence, reverse_complement(sequence))
                if orbit in seen_orbits:
                    continue

                kmers = {
                    canonical_kmer(sequence[pos : pos + min_k])
                    for pos in range(len(sequence) - min_k + 1)
                    if "N" not in sequence[pos : pos + min_k]
                }
                if tier_k < highest_k and kmers:
                    novel_count = len(kmers - covered_kmers)
                    required_novel = max(5, int(len(kmers) * 0.01))
                    if novel_count < required_novel:
                        continue

                merged.append({**unitig, "source_k": tier_k})
                seen_orbits.add(orbit)
                covered_kmers.update(kmers)

        merged.sort(key=lambda item: (-item["length"], -item.get("coverage", 0.0), item["sequence"]))
        for idx, unitig in enumerate(merged, start=1):
            unitig["id"] = f"unitig_{idx}"
        return merged

    def build_hierarchical_unitigs(
        self,
        fq1_path: str,
        fq2_path: Optional[str],
        max_reads: Optional[int] = 2000000,
        preserve_low_abundance: bool = False,
    ) -> List[Dict]:
        cached_reads = _read_fastq_sequences(fq1_path, fq2_path, max_reads)
        accumulated_sequences: List[str] = []
        tier_unitigs: List[Tuple[int, List[Dict]]] = []
        stage_unitigs: List[Dict] = []

        for k, min_cov in zip(self.k_schedule, self.min_cov_schedule):
            dbg = ManifoldDeBruijnGraph(k=k, min_coverage=min_cov, threads=self.threads, pool=self.pool)
            dbg.load_from_reads(cached_reads, path_priors=accumulated_sequences)

            min_minor_ratio = 0.005 if preserve_low_abundance else 0.5
            dbg.simplify_tips(max_iterations=5, min_tip_ratio=min_minor_ratio)
            dbg.simplify_bulges(
                max_iterations=5,
                min_minor_ratio=min_minor_ratio,
            )

            stage_unitigs = dbg.extract_unitigs(min_length=0)
            tier_unitigs.append((k, stage_unitigs))
            accumulated_sequences = [u["sequence"] for u in stage_unitigs if u["length"] >= k * 2]

        del cached_reads
        if preserve_low_abundance:
            return self._merge_low_abundance_unitigs(tier_unitigs)
        return stage_unitigs
