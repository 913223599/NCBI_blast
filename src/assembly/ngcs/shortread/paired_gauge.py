# -*- coding: utf-8 -*-
# NGCS Short-Read Package: Paired-End Gaussian Physical Gauge & Likelihood Resolver with Multi-Process Support

import gzip
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from statistics import median
from typing import Any, Dict, List, Optional

from src.assembly.ngcs.shortread.parallel_engine import (
    get_default_threads,
    reverse_complement,
    worker_extract_pe_batch,
)


def _read_pe_pairs(fq1_path: str, fq2_path: str, max_pairs: Optional[int]) -> List[tuple]:
    read_pairs: List[tuple] = []
    n_pairs = 0
    open_fn1 = gzip.open if fq1_path.endswith(".gz") else open
    open_fn2 = gzip.open if fq2_path.endswith(".gz") else open

    with (
        open_fn1(fq1_path, "rt", encoding="utf-8", errors="ignore") as f1,
        open_fn2(fq2_path, "rt", encoding="utf-8", errors="ignore") as f2,
    ):
        while True:
            h1, s1, _, _ = f1.readline(), f1.readline().strip(), f1.readline(), f1.readline()
            h2, s2, _, _ = f2.readline(), f2.readline().strip(), f2.readline(), f2.readline()
            if not h1 or not h2:
                break
            read_pairs.append((s1, s2))
            n_pairs += 1
            if max_pairs and n_pairs >= max_pairs:
                break
    return read_pairs


def _aggregate_pe_events(raw_events: List[tuple]) -> tuple:
    pe_links = defaultdict(
        lambda: defaultdict(
            lambda: {
                "count": 0,
                "distances": [],
                "orientations": Counter(),
                "oriented_distances": defaultdict(list),
            }
        )
    )
    observed_inserts: List[float] = []

    for u1, u2, dist, orient, is_intra in raw_events:
        if is_intra:
            if 100 <= dist <= 1000:
                observed_inserts.append(dist)
        else:
            pe_links[u1][u2]["count"] += 1
            pe_links[u1][u2]["distances"].append(dist)
            pe_links[u1][u2]["orientations"][orient] += 1
            pe_links[u1][u2]["oriented_distances"][orient].append(dist)

            rev_orient = (orient[1], orient[0])
            pe_links[u2][u1]["count"] += 1
            pe_links[u2][u1]["distances"].append(dist)
            pe_links[u2][u1]["orientations"][rev_orient] += 1
            pe_links[u2][u1]["oriented_distances"][rev_orient].append(dist)

    return pe_links, observed_inserts


def _format_resolved_links(pe_links: Dict) -> Dict:
    resolved_links = defaultdict(dict)
    for u1, targets in pe_links.items():
        for u2, data in targets.items():
            best_orient = data["orientations"].most_common(1)[0][0]
            cnt = data["orientations"][best_orient]
            if cnt < 2:
                continue
            dists = data["oriented_distances"][best_orient]
            mean_d = float(median(dists))
            resolved_links[u1][u2] = {
                "count": cnt,
                "weight": cnt,
                "mean_gap": mean_d,
                "gap_est": mean_d,
                "orientation": best_orient,
            }
    return resolved_links


def _apply_transitive_closure(resolved_links: Dict, unitigs: List[Dict]) -> None:
    for u1 in list(resolved_links.keys()):
        for u_mid in list(resolved_links[u1].keys()):
            mid_len = unitigs[u_mid]["length"]
            if mid_len >= 300:
                continue
            for u2 in list(resolved_links.get(u_mid, {}).keys()):
                link1 = resolved_links[u1][u_mid]
                link2 = resolved_links[u_mid][u2]
                # The two physical links must agree on the orientation
                # of the shared intermediate unitig before composing.
                if (
                    u2 != u1
                    and u2 not in resolved_links[u1]
                    and (not link1["orientation"][1]) == link2["orientation"][0]
                ):
                    d1 = link1["mean_gap"]
                    d2 = link2["mean_gap"]
                    total_gap = d1 + mid_len + d2
                    combined_count = min(link1["count"], link2["count"])
                    combined_orientation = (link1["orientation"][0], link2["orientation"][1])
                    resolved_links[u1][u2] = {
                        "count": combined_count,
                        "weight": combined_count,
                        "mean_gap": total_gap,
                        "gap_est": total_gap,
                        "orientation": combined_orientation,
                        "transitive": True,
                    }


class PairedEndGaussianGauge:
    """
    Constructs long-range physical gauge constraints across Unitigs using Paired-End reads (Insert Size ~350bp).
    Implements Gaussian distance likelihood and multi-step path disambiguation.
    Supports true multi-process parallel extraction.
    """

    def __init__(
        self,
        unitigs: List[Dict],
        k_index: int = 27,
        mean_insert: float = 345.0,
        std_insert: float = 45.0,
        threads: Optional[int] = None,
        pool: Optional[Any] = None,
    ):
        self.unitigs = unitigs
        self.k_index = k_index
        self.mean_insert = mean_insert
        self.std_insert = std_insert
        self.threads = threads if threads is not None else get_default_threads()
        self.pool = pool
        self.kmer_to_unitig: Dict = {}
        self._build_unitig_index()

    def _build_unitig_index(self) -> None:
        ambiguous = set()
        for idx, u_dict in enumerate(self.unitigs):
            u = u_dict["sequence"]
            length = len(u)
            step = 6
            for pos in range(0, length - self.k_index + 1, step):
                kmer = u[pos : pos + self.k_index]
                rc_kmer = reverse_complement(kmer)
                if rc_kmer == kmer:
                    continue
                for key, value in (
                    (kmer, (idx, pos, False, length)),
                    (rc_kmer, (idx, length - pos - self.k_index, True, length)),
                ):
                    if key in self.kmer_to_unitig and self.kmer_to_unitig[key] != value:
                        ambiguous.add(key)
                    else:
                        self.kmer_to_unitig[key] = value
        for key in ambiguous:
            self.kmer_to_unitig.pop(key, None)

    def _map_read_pairs(self, read_pairs: List[tuple]) -> List[tuple]:
        if len(read_pairs) >= 10000 and self.threads > 1:
            chunk_size = max(10000, len(read_pairs) // self.threads)
            chunks = [
                (
                    read_pairs[i : i + chunk_size],
                    self.kmer_to_unitig,
                    self.k_index,
                    self.mean_insert,
                )
                for i in range(0, len(read_pairs), chunk_size)
            ]
            raw_events: List[tuple] = []
            if self.pool is not None:
                for batch in self.pool.map(worker_extract_pe_batch, chunks):
                    raw_events.extend(batch)
            else:
                with ProcessPoolExecutor(max_workers=self.threads) as pool:
                    for batch in pool.map(worker_extract_pe_batch, chunks):
                        raw_events.extend(batch)
            return raw_events
        return worker_extract_pe_batch(
            (read_pairs, self.kmer_to_unitig, self.k_index, self.mean_insert)
        )

    def extract_paired_bridges(
        self, fq1_path: str, fq2_path: str, max_pairs: Optional[int] = 2000000
    ) -> Dict:
        """
        Extracts directional bridging links with physical gap distance distributions.
        """
        initial_mean_insert = self.mean_insert
        read_pairs = _read_pe_pairs(fq1_path, fq2_path, max_pairs)
        raw_events = self._map_read_pairs(read_pairs)
        del read_pairs

        pe_links, observed_inserts = _aggregate_pe_events(raw_events)

        if observed_inserts and len(observed_inserts) >= 50:
            self.mean_insert = float(median(observed_inserts))
            mad = median([abs(value - self.mean_insert) for value in observed_inserts])
            self.std_insert = float(max(15.0, 1.4826 * mad))
            mean_shift = self.mean_insert - initial_mean_insert
            if mean_shift:
                raw_events = [
                    (u1, u2, dist if is_intra else dist + mean_shift, orient, is_intra)
                    for u1, u2, dist, orient, is_intra in raw_events
                ]
        del raw_events

        resolved_links = _format_resolved_links(pe_links)
        _apply_transitive_closure(resolved_links, self.unitigs)
        return resolved_links
