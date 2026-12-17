# -*- coding: utf-8 -*-
"""
湿实验配型表型相似度与尾丝/受体一致性推测引擎。
- 仅在双方共同测试过的靶标上计算，自动排除全阴性与孤立低支持样本；
- 计算谱重合率（Jaccard）与裂解强度一致率（余弦），通过 UPGMA 切树分组防止链式假簇。
"""
from __future__ import annotations

import math
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

import numpy as np

from ....core.bio_runtime.upgma import upgma_cluster_from_distance
from .matching_analytics import (
    AssayStoreProtocol,
    _aggregate_cell_metrics,
    _is_cell_positive,
    _natural_sort_key,
    _resolve_phage_labels,
    filter_assays_by_host_species,
    resolve_pair_consensus,
)

ALLOWED_ENTITY_TYPES: Tuple[str, ...] = ("phage", "host")
MAX_RETURNED_PAIRS = 300
MAX_SHARED_TARGETS_PREVIEW = 12


def _effective_intensity(mean_score: Optional[float], mean_eop: Optional[float]) -> float:
    """将聚合后的裂解分或 EOP 归一化至 0-5 可比强度量纲。"""
    if mean_score is not None and mean_score > 0.0:
        return float(mean_score)
    if mean_eop is not None and mean_eop > 0.0:
        return max(0.2, min(5.0, math.log10(max(1e-6, float(mean_eop))) + 6.0))
    return 0.0


def _collect_entity_profiles(
    assays: Sequence[Mapping[str, Any]],
    store: AssayStoreProtocol,
    *,
    entity_type: str,
    min_lysis_score: int,
    min_eop: float,
) -> List[Dict[str, Any]]:
    """按噬菌体或宿主菌视角汇总每个实体的实测靶标强度向量与阳性靶标集合。"""
    _, pid_to_label = _resolve_phage_labels(assays, store)

    pair_buckets: Dict[Tuple[str, str], List[Mapping[str, Any]]] = {}
    host_species_map: Dict[str, str] = {}
    host_id_map: Dict[str, str] = {}

    for assay in assays:
        pid = str(assay["phage_sample_id"])
        h_name = str(assay["host_name"]).strip()
        if not h_name:
            continue
        pair_buckets.setdefault((pid, h_name), []).append(assay)
        sp = str(assay.get("host_species") or "").strip()
        if h_name not in host_species_map or (sp and not host_species_map[h_name]):
            host_species_map[h_name] = sp
        h_sid = str(assay.get("host_strain_id") or "").strip()
        if h_name not in host_id_map or (h_sid and host_id_map[h_name].startswith("ext:")):
            host_id_map[h_name] = h_sid or f"ext:{h_name}"

    profiles: Dict[str, Dict[str, Any]] = {}

    for (pid, h_name), cell_assays in pair_buckets.items():
        consensus_rows = resolve_pair_consensus(cell_assays)["latest_batch_rows"]
        mean_score, mean_eop = _aggregate_cell_metrics(consensus_rows)
        is_pos = _is_cell_positive(consensus_rows, min_lysis_score=min_lysis_score, min_eop=min_eop)
        intensity = _effective_intensity(mean_score, mean_eop) if is_pos else 0.0

        if entity_type == "phage":
            eid = pid
            ename = pid_to_label[pid]
            especies = ""
            target_key = h_name
        else:
            eid = host_id_map[h_name]
            ename = h_name
            especies = host_species_map.get(h_name, "")
            target_key = pid_to_label[pid]

        entry = profiles.get(eid)
        if entry is None:
            entry = {
                "id": eid,
                "name": ename,
                "species": especies,
                "tested": {},
                "positives": set(),
            }
            profiles[eid] = entry

        entry["tested"][target_key] = intensity
        if is_pos:
            entry["positives"].add(target_key)

    result = list(profiles.values())
    result.sort(key=lambda item: _natural_sort_key(item["name"]))
    return result


def _cosine_on_keys(vec_a: Mapping[str, float], vec_b: Mapping[str, float], keys: Set[str]) -> float:
    """计算量纲敏感的连续 Dice-Cosine 强度一致率（2*a·b / (||a||^2 + ||b||^2)），防止弱斑与强斑等比缩放虚高为 100%。"""
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for key in keys:
        va = float(vec_a.get(key, 0.0))
        vb = float(vec_b.get(key, 0.0))
        dot += va * vb
        norm_a += va * va
        norm_b += vb * vb
    denom = norm_a + norm_b
    if norm_a <= 1e-12 or norm_b <= 1e-12 or denom <= 1e-12:
        return 0.0
    return max(0.0, min(1.0, (2.0 * dot) / denom))


def _extract_upgma_clusters(tree_dict: Mapping[str, Any], max_height: float) -> List[List[str]]:
    """按 UPGMA 树高阈值切分出所有成员数 >= 2 的相似聚类组。"""
    clusters: List[List[str]] = []

    def _collect_leaves(node: Mapping[str, Any], out: List[str]) -> None:
        children = node.get("children") or []
        if not children:
            out.append(str(node["name"]))
            return
        for child in children:
            _collect_leaves(child, out)

    def _walk(node: Mapping[str, Any]) -> None:
        children = node.get("children") or []
        if not children:
            return
        height = float(node.get("height", 0.0))
        count = int(node.get("count", 1))
        if count >= 2 and height <= max_height + 1e-6:
            leaves: List[str] = []
            _collect_leaves(node, leaves)
            if len(leaves) >= 2:
                clusters.append(leaves)
            return
        for child in children:
            _walk(child)

    _walk(tree_dict)
    return clusters


def _load_cached_rbp_pair_map(store: AssayStoreProtocol) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """从 strain.db 轻量读取已缓存的噬菌体 RBP 同源相似度映射（无缓存表或空表零开销返回空）。"""
    raw_path = getattr(store, "db_path", None)
    if not raw_path:
        return {}
    db_path = Path(raw_path)
    if not db_path.is_file():
        return {}
    out: Dict[Tuple[str, str], Dict[str, Any]] = {}
    try:
        with closing(sqlite3.connect(db_path)) as conn:
            conn.row_factory = sqlite3.Row
            has_tbl = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='biobank_rbp_homology_cache'"
            ).fetchone()
            if not has_tbl:
                return {}
            rows = conn.execute(
                """
                SELECT phage_a_id, phage_b_id, rbp_score, c_term_matched, n_term_only
                FROM biobank_rbp_homology_cache
                ORDER BY CASE WHEN engine = 'blastp' THEN 0 ELSE 1 END, updated_at DESC
                """
            ).fetchall()
            for r in rows:
                a, b = str(r["phage_a_id"]), str(r["phage_b_id"])
                key = (a, b) if a <= b else (b, a)
                if key not in out:
                    out[key] = {
                        "rbp_homology_pct": round(float(r["rbp_score"] or 0.0) * 100.0, 1),
                        "rbp_c_term_matched": bool(r["c_term_matched"]),
                        "rbp_n_term_only": bool(r["n_term_only"]),
                    }
    except Exception:
        return {}
    return out


def compute_phenotype_similarity(
    store: AssayStoreProtocol,
    *,
    entity_type: str = "phage",
    panel_id: Optional[str] = None,
    host_species: Optional[str] = None,
    min_lysis_score: int = 2,
    min_eop: float = 0.01,
    min_similarity: float = 0.90,
    min_shared_positives: int = 2,
) -> Dict[str, Any]:
    """基于湿实验配型矩阵计算噬菌体或宿主菌表型相似度与聚类分组。"""
    clean_entity = (entity_type or "phage").strip().lower()
    if clean_entity not in ALLOWED_ENTITY_TYPES:
        raise ValueError(f"不支持的分析视角: {entity_type}，仅支持 phage / host")

    sim_threshold = max(0.50, min(1.0, float(min_similarity)))
    min_shared = max(1, int(min_shared_positives))

    all_assays = store.list_assays(panel_id=panel_id, limit=50000)
    cleaned_species, assays = filter_assays_by_host_species(all_assays, host_species)

    base_payload: Dict[str, Any] = {
        "panel_id": panel_id,
        "entity_type": clean_entity,
        "host_species": cleaned_species,
        "min_lysis_score": min_lysis_score,
        "min_eop": min_eop,
        "min_similarity": round(sim_threshold, 4),
        "min_shared_positives": min_shared,
        "total_entities": 0,
        "evaluated_entities": 0,
        "excluded_low_positive_count": 0,
        "clusters": [],
        "pairs": [],
        "total_pairs": 0,
    }
    if not assays:
        return base_payload

    all_profiles = _collect_entity_profiles(
        assays,
        store,
        entity_type=clean_entity,
        min_lysis_score=min_lysis_score,
        min_eop=min_eop,
    )
    evaluated = [p for p in all_profiles if len(p["positives"]) >= min_shared]
    base_payload["total_entities"] = len(all_profiles)
    base_payload["evaluated_entities"] = len(evaluated)
    base_payload["excluded_low_positive_count"] = len(all_profiles) - len(evaluated)

    n = len(evaluated)
    if n < 2:
        return base_payload

    dist_matrix = np.ones((n, n), dtype=np.float64)
    np.fill_diagonal(dist_matrix, 0.0)
    pair_metrics: Dict[Tuple[int, int], Tuple[float, float, float]] = {}
    pairs_out: List[Dict[str, Any]] = []
    rbp_cache_map = _load_cached_rbp_pair_map(store) if clean_entity == "phage" else {}

    for i in range(n):
        prof_a = evaluated[i]
        tested_a: Dict[str, float] = prof_a["tested"]
        pos_a_all: Set[str] = prof_a["positives"]
        tested_a_keys = set(tested_a.keys())

        for j in range(i + 1, n):
            prof_b = evaluated[j]
            tested_b: Dict[str, float] = prof_b["tested"]
            shared_tested = tested_a_keys & set(tested_b.keys())
            if len(shared_tested) < min_shared:
                continue

            pos_a = pos_a_all & shared_tested
            pos_b = prof_b["positives"] & shared_tested
            shared_pos = pos_a & pos_b
            if len(shared_pos) < min_shared:
                continue

            union_pos = pos_a | pos_b
            jaccard = len(shared_pos) / len(union_pos)
            cosine = _cosine_on_keys(tested_a, tested_b, union_pos)
            similarity = 0.6 * jaccard + 0.4 * cosine

            dist_matrix[i, j] = max(0.0, 1.0 - similarity)
            dist_matrix[j, i] = dist_matrix[i, j]
            pair_metrics[(i, j)] = (similarity, jaccard, cosine)

            if similarity >= sim_threshold - 1e-9:
                sp_a = str(prof_a["species"] or "")
                sp_b = str(prof_b["species"] or "")
                cross_species = clean_entity == "host" and bool(sp_a and sp_b and sp_a != sp_b)
                shared_sorted = sorted(shared_pos, key=_natural_sort_key)
                if clean_entity == "phage":
                    hint = "谱型高度一致，可能共享尾丝/结合受体"
                elif cross_species:
                    hint = "跨种敏感谱一致，提示保守共同受体"
                else:
                    hint = "敏感谱高度一致，可能共享表面受体"

                rbp_key = (
                    (prof_a["id"], prof_b["id"])
                    if prof_a["id"] <= prof_b["id"]
                    else (prof_b["id"], prof_a["id"])
                )
                rbp_meta = rbp_cache_map.get(rbp_key) if clean_entity == "phage" else None
                pairs_out.append(
                    {
                        "entity_a_id": prof_a["id"],
                        "entity_a_name": prof_a["name"],
                        "entity_a_species": sp_a,
                        "entity_b_id": prof_b["id"],
                        "entity_b_name": prof_b["name"],
                        "entity_b_species": sp_b,
                        "similarity_pct": round(similarity * 100.0, 1),
                        "jaccard_pct": round(jaccard * 100.0, 1),
                        "cosine_pct": round(cosine * 100.0, 1),
                        "shared_positives": len(shared_pos),
                        "only_a_positives": len(pos_a - pos_b),
                        "only_b_positives": len(pos_b - pos_a),
                        "shared_tested": len(shared_tested),
                        "shared_targets_preview": shared_sorted[:MAX_SHARED_TARGETS_PREVIEW],
                        "cross_species": cross_species,
                        "hint": hint,
                        "rbp_homology_pct": rbp_meta["rbp_homology_pct"] if rbp_meta else None,
                        "rbp_c_term_matched": rbp_meta["rbp_c_term_matched"] if rbp_meta else None,
                        "rbp_n_term_only": rbp_meta["rbp_n_term_only"] if rbp_meta else None,
                    }
                )

    pairs_out.sort(
        key=lambda item: (
            -float(item["similarity_pct"]),
            -int(item["shared_positives"]),
            _natural_sort_key(item["entity_a_name"]),
            _natural_sort_key(item["entity_b_name"]),
        )
    )

    # 基于 UPGMA 树高切分相似组，避免链式假簇
    id_to_idx = {prof["id"]: idx for idx, prof in enumerate(evaluated)}
    upgma_res = upgma_cluster_from_distance(dist_matrix, [prof["id"] for prof in evaluated])
    max_height = 0.5 * (1.0 - sim_threshold)
    raw_clusters = _extract_upgma_clusters(upgma_res["tree_dict"], max_height)

    clusters_out: List[Dict[str, Any]] = []
    for member_ids in raw_clusters:
        idxs = [id_to_idx[mid] for mid in member_ids if mid in id_to_idx]
        if len(idxs) < 2:
            continue
        sims: List[float] = []
        jacs: List[float] = []
        coss: List[float] = []
        for pos_x in range(len(idxs)):
            for pos_y in range(pos_x + 1, len(idxs)):
                a, b = (idxs[pos_x], idxs[pos_y]) if idxs[pos_x] < idxs[pos_y] else (idxs[pos_y], idxs[pos_x])
                s_val, j_val, c_val = pair_metrics.get((a, b), (0.0, 0.0, 0.0))
                sims.append(s_val)
                jacs.append(j_val)
                coss.append(c_val)
        avg_sim = sum(sims) / len(sims) if sims else 0.0
        if avg_sim < sim_threshold - 1e-6:
            continue

        # 组内 >= 80% 成员共同阳性的核心靶标
        target_hits: Dict[str, int] = {}
        for idx in idxs:
            for target in evaluated[idx]["positives"]:
                target_hits[target] = target_hits.get(target, 0) + 1
        min_member_hits = max(2, math.ceil(len(idxs) * 0.8))
        core_targets = sorted(
            [t for t, cnt in target_hits.items() if cnt >= min_member_hits],
            key=_natural_sort_key,
        )
        if not core_targets:
            core_targets = sorted(
                [t for t, cnt in target_hits.items() if cnt >= 2],
                key=lambda t: (-target_hits[t], _natural_sort_key(t)),
            )[:MAX_SHARED_TARGETS_PREVIEW]

        members = [
            {
                "id": evaluated[idx]["id"],
                "name": evaluated[idx]["name"],
                "species": evaluated[idx]["species"],
                "positive_count": len(evaluated[idx]["positives"]),
            }
            for idx in sorted(idxs, key=lambda k: _natural_sort_key(evaluated[k]["name"]))
        ]
        distinct_species = {m["species"] for m in members if m["species"]}
        cross_species = clean_entity == "host" and len(distinct_species) >= 2
        if clean_entity == "phage":
            hint = "谱型相近，可能共享尾丝/结合受体"
        elif cross_species:
            hint = "跨种敏感谱相近，提示保守表面受体"
        else:
            hint = "敏感谱相近，可能共享表面受体"

        clusters_out.append(
            {
                "cluster_id": "",
                "member_count": len(members),
                "members": members,
                "avg_similarity_pct": round(avg_sim * 100.0, 1),
                "avg_jaccard_pct": round((sum(jacs) / len(jacs)) * 100.0, 1) if jacs else 0.0,
                "avg_cosine_pct": round((sum(coss) / len(coss)) * 100.0, 1) if coss else 0.0,
                "core_shared_targets": core_targets[:MAX_SHARED_TARGETS_PREVIEW],
                "core_shared_count": len(core_targets),
                "cross_species": cross_species,
                "hint": hint,
            }
        )

    clusters_out.sort(
        key=lambda item: (
            -int(item["member_count"]),
            -float(item["avg_similarity_pct"]),
            _natural_sort_key(item["members"][0]["name"]),
        )
    )
    for idx, cluster in enumerate(clusters_out, start=1):
        cluster["cluster_id"] = f"{clean_entity}_cluster_{idx}"

    base_payload["clusters"] = clusters_out
    base_payload["total_pairs"] = len(pairs_out)
    base_payload["pairs"] = pairs_out[:MAX_RETURNED_PAIRS]
    return base_payload
