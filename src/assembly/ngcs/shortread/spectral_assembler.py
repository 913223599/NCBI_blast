# -*- coding: utf-8 -*-
# NGCS Short-Read Package: Spectral Manifold Backbone Scaffolder & Circular Closer

import math
from collections import defaultdict
from typing import Dict, List, Optional, Tuple

import networkx as nx

from src.assembly.ngcs.utils.edlib_compat import edlib


def reverse_complement(seq: str) -> str:
    tbl = str.maketrans("ACGTNacgtn", "TGCANtgcan")
    return seq.translate(tbl)[::-1]


def _try_circularize_sequence(seq: str) -> Tuple[str, bool]:
    if len(seq) < 1500:
        return seq, False
    probe = min(300, len(seq) // 5)
    head = seq[:probe]
    circ = edlib.align(head, seq[probe:], mode="HW", task="locations")
    if circ["editDistance"] != -1 and circ["editDistance"] <= 8 and circ["locations"]:
        cut = probe + circ["locations"][0][0]
        if cut >= max(1000, len(seq) // 2):
            return seq[:cut], True
    return seq, False


def _dedup_contained_scaffolds(scaffolds: List[Dict]) -> List[Dict]:
    scaffolds.sort(key=lambda item: item["length"], reverse=True)
    final: List[Dict] = []
    seen = set()
    for scaffold in scaffolds:
        orbit = min(scaffold["sequence"], reverse_complement(scaffold["sequence"]))
        if orbit in seen:
            continue
        contained = False
        for existing in final[:10]:
            if scaffold["length"] <= existing["length"] * 0.8 and scaffold["length"] <= 3000:
                aln = edlib.align(scaffold["sequence"], existing["sequence"], mode="HW", task="distance")
                if aln["editDistance"] != -1 and aln["editDistance"] <= scaffold["length"] * 0.05:
                    contained = True
                    break
        if not contained:
            final.append(scaffold)
            seen.add(orbit)
    return final


def _filter_negative_gap_edges(graph: nx.Graph, unitigs: List[Dict]) -> None:
    """Reject links that predict overlap but have no sequence evidence."""
    for port_a, port_b, data in list(graph.edges(data=True)):
        gap = data["info"].get("gap_est", data["info"].get("mean_gap", 20.0))
        if gap >= 0:
            continue
        idx_a, end_a = port_a
        idx_b, end_b = port_b
        seq_a = unitigs[idx_a]["sequence"]
        seq_b = unitigs[idx_b]["sequence"]
        if end_a == "L":
            seq_a = reverse_complement(seq_a)
        if end_b == "R":
            seq_b = reverse_complement(seq_b)
        probe = min(200, len(seq_a), len(seq_b))
        overlap = edlib.align(seq_a[-probe:], seq_b[:probe], mode="HW", task="locations")
        if overlap["editDistance"] == -1 or overlap["editDistance"] > 6 or not overlap["locations"]:
            graph.remove_edge(port_a, port_b)


def _compute_bridge_utilities(graph: nx.Graph) -> Dict:
    """Score each bridge using direct support and opposite-end continuation evidence."""
    utility = {}
    for port_a, port_b, data in graph.edges(data=True):
        continuations = []
        edge_id = frozenset((port_a, port_b))
        for port, other in ((port_a, port_b), (port_b, port_a)):
            opposite = (other[0], "R" if other[1] == "L" else "L")
            continuation_supports = sorted(
                (graph[opposite][nxt]["support"] for nxt in graph.neighbors(opposite))
                if opposite in graph
                else (),
                reverse=True,
            )
            continuation = continuation_supports[0] if continuation_supports else 0
            if len(continuation_supports) > 1 and continuation < 2 * continuation_supports[1]:
                continuation = 0
            continuations.append(continuation)
            utility[(edge_id, port)] = math.log1p(data["support"]) + 0.5 * math.log1p(continuation)
        data["weight"] = (
            1.0 + math.log1p(data["support"]) + 0.25 * sum(map(math.log1p, continuations))
        )
    return utility


def _prune_ambiguous_ports(graph: nx.Graph, utility: Dict) -> None:
    """Keep only bridges that are a clear winner at both physical ends."""
    margin = math.log(2.0)
    ambiguous = set()
    for port in list(graph.nodes):
        neighbors = list(graph.neighbors(port))
        if len(neighbors) < 2:
            continue
        scored = sorted(
            ((utility[(frozenset((port, other)), port)], other) for other in neighbors),
            reverse=True,
        )
        best_score = scored[0][0]
        second_score = scored[1][0]
        if best_score - second_score < margin:
            ambiguous.update(
                frozenset((port, other)) for score, other in scored if best_score - score < margin
            )
        else:
            ambiguous.update(frozenset((port, other)) for _score, other in scored[1:])
    for edge in ambiguous:
        if graph.has_edge(*edge):
            graph.remove_edge(*edge)


class ShortReadManifoldAssembler:
    """
    Continuous Manifold Short-Read De Novo Scaffolder & Circular Closer.
    """

    def __init__(self, min_pe_support: int = 3, min_scaffold_len: int = 128, max_gap_n: int = 50):
        self.min_pe_support = min_pe_support
        self.min_scaffold_len = min_scaffold_len
        self.max_gap_n = max_gap_n

    def _port_graph(self, unitigs: List[Dict], pe_links: Dict) -> nx.Graph:
        """Build an undirected, orientation-aware graph over the two ends of each unitig."""
        graph = nx.Graph()
        for source, targets in pe_links.items():
            if source < 0 or source >= len(unitigs):
                continue
            for target, info in targets.items():
                support = info.get("weight", info.get("count", 0))
                if target < 0 or target >= len(unitigs) or source == target or support < self.min_pe_support:
                    continue
                orientation = info.get("orientation", (False, True))
                if orientation[0] == orientation[1]:
                    continue

                source_port = (source, "L" if orientation[0] else "R")
                target_reverse = not orientation[1]
                target_port = (target, "R" if target_reverse else "L")
                edge = tuple(sorted((source_port, target_port)))
                prior = graph.get_edge_data(*edge)
                if prior is None or support > prior["support"]:
                    weight = math.log1p(support) + 1.0
                    graph.add_edge(*edge, support=support, weight=weight, info=dict(info))

        _filter_negative_gap_edges(graph, unitigs)
        utility = _compute_bridge_utilities(graph)
        _prune_ambiguous_ports(graph, utility)
        return graph

    @staticmethod
    def _select_port_matching(graph: nx.Graph) -> List[Tuple[Tuple[int, str], Tuple[int, str], Dict]]:
        """Solve maximum-weight matching per bridge component, with a bounded large-component fallback."""
        selected = []
        for component in nx.connected_components(graph):
            subgraph = graph.subgraph(component)
            if len(component) <= 128:
                matching = nx.max_weight_matching(subgraph, maxcardinality=False, weight="weight")
            else:
                used = set()
                matching = set()
                ordered = sorted(
                    subgraph.edges(data=True),
                    key=lambda edge: (-edge[2]["weight"], edge[0], edge[1]),
                )
                for a, b, _ in ordered:
                    if a not in used and b not in used:
                        used.update((a, b))
                        matching.add((a, b))
            for a, b in matching:
                selected.append((a, b, subgraph[a][b]))
        return selected

    def _merge_next_unitig(self, curr_seq: str, nxt_seq: str, edge_info: Dict) -> Optional[str]:
        probe = min(200, len(curr_seq), len(nxt_seq))
        overlap = edlib.align(curr_seq[-probe:], nxt_seq[:probe], mode="HW", task="locations")
        if overlap["editDistance"] != -1 and overlap["editDistance"] <= 6 and overlap["locations"]:
            overlap_end = overlap["locations"][0][1] + 1
            return curr_seq + nxt_seq[overlap_end:]
        gap_est = edge_info.get("gap_est", edge_info.get("mean_gap", 20.0))
        if gap_est < 0:
            return None
        return curr_seq + "N" * min(self.max_gap_n, max(0, int(round(gap_est)))) + nxt_seq

    def _walk_global_component(
        self, seed: int, unitigs: List[Dict], adjacency: Dict
    ) -> Tuple[List[int], str, bool]:
        component = set()
        stack = [seed]
        while stack:
            node = stack.pop()
            if node in component:
                continue
            component.add(node)
            stack.extend(nxt for nxt, _, _, _, _ in adjacency.get(node, ()))

        ends = [node for node in component if len(adjacency.get(node, ())) < 2]
        start = max(
            ends or component, key=lambda i: (unitigs[i]["length"], unitigs[i].get("coverage", 1.0))
        )
        first_edges = adjacency.get(start, ())
        first_edge = first_edges[0] if first_edges else None
        curr_reverse = bool(first_edge and first_edge[1] == "L")
        curr_seq = unitigs[start]["sequence"]
        if curr_reverse:
            curr_seq = reverse_complement(curr_seq)
        path_nodes = [start]
        path_edges = set()
        curr = start
        circular = False

        while True:
            available = [edge for edge in adjacency.get(curr, ()) if edge[4] not in path_edges]
            if not available:
                break
            nxt, own_end, target_end, edge_info, edge_key = available[0]
            if curr_reverse != (own_end == "L"):
                break
            if nxt in path_nodes:
                circular = nxt == start
                break

            nxt_reverse = target_end == "R"
            nxt_seq = unitigs[nxt]["sequence"]
            if nxt_reverse:
                nxt_seq = reverse_complement(nxt_seq)
            merged = self._merge_next_unitig(curr_seq, nxt_seq, edge_info["info"])
            if merged is None:
                break
            curr_seq = merged
            path_edges.add(edge_key)
            path_nodes.append(nxt)
            curr = nxt
            curr_reverse = nxt_reverse
        return path_nodes, curr_seq, circular

    def _solve_global(self, unitigs: List[Dict], pe_links: Dict) -> List[Dict]:
        if not unitigs:
            return []
        port_graph = self._port_graph(unitigs, pe_links)
        selected = self._select_port_matching(port_graph)
        adjacency = defaultdict(list)
        for port_a, port_b, info in selected:
            a, end_a = port_a
            b, end_b = port_b
            edge_key = tuple(sorted((port_a, port_b)))
            adjacency[a].append((b, end_a, end_b, info, edge_key))
            adjacency[b].append((a, end_b, end_a, info, edge_key))

        order = sorted(
            range(len(unitigs)),
            key=lambda i: (unitigs[i]["length"], unitigs[i].get("coverage", 1.0)),
            reverse=True,
        )
        visited = set()
        scaffolds: List[Dict] = []

        for seed in order:
            if seed in visited:
                continue
            path_nodes, curr_seq, circular = self._walk_global_component(seed, unitigs, adjacency)
            visited.update(path_nodes)
            if len(curr_seq) < self.min_scaffold_len:
                continue
            curr_seq, detected_circ = _try_circularize_sequence(curr_seq)
            if detected_circ:
                circular = True
            scaffolds.append(
                {
                    "id": f"ngcs_scaffold_{len(scaffolds) + 1}",
                    "sequence": curr_seq,
                    "length": len(curr_seq),
                    "circular": circular,
                }
            )

        return _dedup_contained_scaffolds(scaffolds)

    def solve_scaffolds(self, unitigs: List[Dict], pe_links: Dict) -> List[Dict]:
        """Resolve paired bridges as a global maximum-weight matching over oriented unitig ends."""
        return self._solve_global(unitigs, pe_links)

    def _pick_greedy_next(
        self,
        curr: int,
        curr_reverse: bool,
        visited: set,
        unitigs: List[Dict],
        pe_links: Dict,
        incoming_links: Dict,
    ) -> Optional[Tuple[int, Dict, bool]]:
        cands = pe_links.get(curr, {})
        if not cands:
            return None
        eligible = []
        for nxt, link_info in cands.items():
            support = link_info.get("weight", link_info.get("count", 0))
            orientation = link_info.get("orientation", (False, True))
            if nxt in visited or support < self.min_pe_support or orientation[0] != curr_reverse:
                continue
            if orientation[0] == orientation[1]:
                continue
            eligible.append((nxt, link_info, support))
        eligible.sort(key=lambda item: (item[2], unitigs[item[0]]["length"]), reverse=True)
        if not eligible:
            return None
        if len(eligible) > 1 and eligible[0][2] < 2 * eligible[1][2]:
            return None

        nxt, link_info, support = eligible[0]
        nxt_reverse = not link_info.get("orientation", (False, True))[1]
        target_competitors = []
        for other, incoming in incoming_links.get(nxt, ()):
            if other == curr or other in visited:
                continue
            incoming_orientation = incoming.get("orientation", (False, True))
            incoming_target_reverse = not incoming_orientation[1]
            incoming_support = incoming.get("weight", incoming.get("count", 0))
            if incoming_target_reverse == nxt_reverse and incoming_support >= self.min_pe_support:
                target_competitors.append(incoming_support)
        if target_competitors and support < 2 * max(target_competitors):
            return None
        return nxt, link_info, nxt_reverse

    def _solve_scaffolds_greedy(self, unitigs: List[Dict], pe_links: Dict) -> List[Dict]:
        """Solves continuous genomic scaffolds from simplified unitigs and paired gauge links."""
        if not unitigs:
            return []

        visited = set()
        scaffolds: List[Dict] = []
        incoming_links = defaultdict(list)
        for source, targets in pe_links.items():
            for target, link_info in targets.items():
                incoming_links[target].append((source, link_info))

        seed_indices = sorted(
            range(len(unitigs)),
            key=lambda i: (unitigs[i]["length"], unitigs[i].get("coverage", 1.0)),
            reverse=True,
        )

        for seed in seed_indices:
            if seed in visited:
                continue
            curr = seed
            seed_candidates = sorted(
                (
                    (nxt, info)
                    for nxt, info in pe_links.get(seed, {}).items()
                    if info.get("weight", info.get("count", 0)) >= self.min_pe_support
                ),
                key=lambda item: (item[1].get("weight", item[1].get("count", 0)), unitigs[item[0]]["length"]),
                reverse=True,
            )
            curr_reverse = False
            if seed_candidates:
                first_weight = seed_candidates[0][1].get("weight", seed_candidates[0][1].get("count", 0))
                second_weight = (
                    seed_candidates[1][1].get("weight", seed_candidates[1][1].get("count", 0))
                    if len(seed_candidates) > 1
                    else 0
                )
                if first_weight >= 2 * second_weight:
                    curr_reverse = seed_candidates[0][1].get("orientation", (False, True))[0]
            curr_seq = unitigs[curr]["sequence"]
            if curr_reverse:
                curr_seq = reverse_complement(curr_seq)
            visited.add(curr)

            while True:
                step = self._pick_greedy_next(curr, curr_reverse, visited, unitigs, pe_links, incoming_links)
                if step is None:
                    break
                nxt, link_info, nxt_reverse = step
                nxt_seq = unitigs[nxt]["sequence"]
                if nxt_reverse:
                    nxt_seq = reverse_complement(nxt_seq)
                merged = self._merge_next_unitig(curr_seq, nxt_seq, link_info)
                if merged is None:
                    break
                curr_seq = merged
                visited.add(nxt)
                curr = nxt
                curr_reverse = nxt_reverse

            if len(curr_seq) >= self.min_scaffold_len:
                curr_seq, is_circular = _try_circularize_sequence(curr_seq)
                scaffolds.append(
                    {
                        "id": f"ngcs_scaffold_{len(scaffolds) + 1}",
                        "sequence": curr_seq,
                        "length": len(curr_seq),
                        "circular": is_circular,
                    }
                )

        return _dedup_contained_scaffolds(scaffolds)
