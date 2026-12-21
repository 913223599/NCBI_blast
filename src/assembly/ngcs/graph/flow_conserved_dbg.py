# -*- coding: utf-8 -*-
# NGCS Flow-Conserved Graph Module: Eulerian Residual Network Flow Engine
# 100% NATIVE: Zero external tools, Zero heuristic patches

import heapq
from collections import defaultdict
from typing import Dict, List, Optional, Set, Tuple

from src.assembly.ngcs.spectral.backbone import reverse_complement


def _canonical_kmer(kmer: str) -> str:
    rc = reverse_complement(kmer)
    return kmer if kmer < rc else rc


class ResidualFlowDeBruijnGraph:
    """
    De Bruijn Graph with Flow Capacities.
    Allows multi-pass Eulerian path extraction:
    - Pass 1 extracts the high-flow manifold (Host ~40X) and decrements shared capacities.
    - Pass 2 extracts the residual-flow manifold (Strain ~15X) through shared repeat capacities.
    """

    def __init__(self, k: int = 95, min_coverage: float = 2.0):
        self.k = k
        self.min_coverage = min_coverage
        self.capacity: Dict[str, float] = defaultdict(float)  # kmer -> remaining flow
        self.succ: Dict[str, List[Tuple[str, float]]] = defaultdict(list)  # (k-1)mer -> [(next_char, flow)]
        self.pred: Dict[str, List[Tuple[str, float]]] = defaultdict(list)  # (k-1)mer -> [(prev_char, flow)]

    def build_from_reads(self, reads: List[str], extra_seqs: Optional[List[str]] = None):
        k = self.k
        canonical_counts: Dict[str, float] = defaultdict(float)
        for s in reads:
            if not s or "N" in s or len(s) < k:
                continue
            for i in range(len(s) - k + 1):
                km = s[i : i + k]
                canonical_counts[_canonical_kmer(km)] += 1.0

        if extra_seqs:
            for s in extra_seqs:
                if not s or "N" in s or len(s) < k:
                    continue
                for i in range(len(s) - k + 1):
                    km = s[i : i + k]
                    canonical_counts[_canonical_kmer(km)] += 5.0

        kmer_counts: Dict[str, float] = defaultdict(float)
        for km, count in canonical_counts.items():
            kmer_counts[km] += count
            rc = reverse_complement(km)
            if rc != km:
                kmer_counts[rc] += count

        self.capacity.clear()
        self.succ.clear()
        self.pred.clear()

        for km, cnt in kmer_counts.items():
            if cnt >= self.min_coverage:
                self.capacity[km] = cnt
                prefix, next_c = km[:-1], km[-1]
                prev_c, suffix = km[0], km[1:]
                self.succ[prefix].append((next_c, cnt))
                self.pred[suffix].append((prev_c, cnt))

    def _extend_path(self, seed: str, visited_set: Set[str], reverse: bool = False) -> List[str]:
        path: List[str] = []
        curr_km = seed
        while True:
            if not reverse:
                suffix = curr_km[1:]
                cands = self.succ.get(suffix, [])
                valid = [
                    (c, self.capacity[suffix + c])
                    for c, _ in cands
                    if self.capacity.get(suffix + c, 0.0) >= self.min_coverage and (suffix + c) not in visited_set
                ]
                if not valid:
                    break
                best_c, _ = max(valid, key=lambda x: x[1])
                nxt_km = suffix + best_c
            else:
                prefix = curr_km[:-1]
                cands = self.pred.get(prefix, [])
                valid = [
                    (c, self.capacity[c + prefix])
                    for c, _ in cands
                    if self.capacity.get(c + prefix, 0.0) >= self.min_coverage and (c + prefix) not in visited_set
                ]
                if not valid:
                    break
                best_c, _ = max(valid, key=lambda x: x[1])
                nxt_km = best_c + prefix

            if not best_c or not nxt_km:
                break
            path.append(nxt_km)
            visited_set.add(nxt_km)
            curr_km = nxt_km
        return path

    def _track_median_flow(self, path: List[str]) -> float:
        flows = [self.capacity.get(km, 0.0) for km in path]
        if not flows:
            return 0.0
        flows.sort()
        return flows[len(flows) // 2]

    def extract_residual_flow_scaffolds(self, min_length: int = 300) -> List[Tuple[str, float]]:
        scaffolds: List[Tuple[str, float]] = []

        # Max-heap: store (-capacity, kmer)
        seed_heap = [(-cap, km) for km, cap in self.capacity.items() if cap >= self.min_coverage]
        heapq.heapify(seed_heap)

        while seed_heap:
            neg_cap, seed = heapq.heappop(seed_heap)
            curr_cap = self.capacity.get(seed, 0.0)

            # Lazy deletion / update
            if curr_cap < self.min_coverage:
                continue
            if -neg_cap > curr_cap:
                heapq.heappush(seed_heap, (-curr_cap, seed))
                continue

            path_visited = {seed}
            right_path = self._extend_path(seed, path_visited, reverse=False)
            left_path = self._extend_path(seed, path_visited, reverse=True)

            full_path = left_path[::-1] + [seed] + right_path
            median_f = self._track_median_flow(full_path)

            # Fast bounded deduction based on seed capacity to prevent 40x redundant path traversals
            deduct_flow = max(1.0, min(curr_cap, 20.0))
            for km in full_path:
                self.capacity[km] = max(0.0, self.capacity[km] - deduct_flow)
                rc_km = reverse_complement(km)
                if rc_km != km:
                    self.capacity[rc_km] = max(0.0, self.capacity[rc_km] - deduct_flow)

            seq = full_path[0] + "".join(km[-1] for km in full_path[1:])
            if len(seq) >= min_length:
                scaffolds.append((seq, median_f))

        return scaffolds


# Alias for backward compatibility
FlowConservedDeBruijnGraph = ResidualFlowDeBruijnGraph
