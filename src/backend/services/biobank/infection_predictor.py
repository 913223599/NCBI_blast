# -*- coding: utf-8 -*-
"""
表型协同、少孔指纹推断与多证据侵染能力预测引擎 (`infection_predictor`):
- `infer_target_from_panel_readings`: 基于少量代表探针实测结果实时匹配最邻近表型簇与预测未测靶标命中概率；
- `predict_matrix_gap_candidates`: 基于跨批次共测骨干桥梁，对配型矩阵未测定空白格预测高潜阳性候补（可导出补测清单）；
- 预留可选基因组（RBP/尾丝同源、生活史与防御/抗防卫）证据融合修正。
"""
from __future__ import annotations

import logging
import math
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from .defense_compatibility import evaluate_defense_compatibility
from .genomic_bridge import BiobankGenomicBridge
from .genomic_features import GenomicFeatureService
from .matching_analytics import (
    AssayStoreProtocol,
    _aggregate_cell_metrics,
    _natural_sort_key,
    filter_assays_by_host_species,
    normalize_spot_grade_and_score,
    resolve_pair_consensus,
)
from .rbp_homology import RbpHomologyService
from .sentinel_panel_designer import (
    _assign_target_clusters,
    _build_bipartite_context,
    _load_records_meta_map,
)

logger = logging.getLogger(__name__)


def _parse_reading_score(raw: Any) -> Optional[float]:
    if raw is None or raw == "":
        return None
    if isinstance(raw, bool):
        return 4.0 if raw else 0.0
    if isinstance(raw, (int, float)):
        val = float(raw)
        return max(0.0, min(5.0, val)) if math.isfinite(val) else None
    text = str(raw).strip()
    if not text:
        return None
    _, sc = normalize_spot_grade_and_score(text, None)
    return float(sc)


def _match_probe_id(
    key: str,
    probe_map: Mapping[str, Mapping[str, Any]],
    probe_name_to_id: Mapping[str, str],
) -> Optional[str]:
    clean = str(key or "").strip()
    if not clean:
        return None
    if clean in probe_map:
        return clean
    return probe_name_to_id.get(clean.upper())


def infer_target_from_panel_readings(
    store: AssayStoreProtocol,
    *,
    probe_readings: Mapping[str, Any],
    target_role: str = "phage",
    panel_id: Optional[str] = None,
    host_species: Optional[str] = None,
    min_lysis_score: int = 2,
    min_eop: float = 0.01,
    min_similarity: float = 0.85,
    top_neighbors_k: int = 5,
) -> Dict[str, Any]:
    """根据少数探针上的点滴读数实时匹配相似库存靶标，并推断未测靶标上的预期裂解能力。"""
    clean_role = (target_role or "phage").strip().lower()
    if clean_role not in ("phage", "host"):
        raise ValueError(f"不支持的目标视角: {target_role}")

    all_assays = store.list_assays(panel_id=panel_id, limit=50000)
    cleaned_species, assays = filter_assays_by_host_species(all_assays, host_species)
    db_path = Path(getattr(store, "db_path", "")) if getattr(store, "db_path", None) else Path("")
    records_by_id, records_by_code = _load_records_meta_map(db_path)

    empty_res: Dict[str, Any] = {
        "target_role": clean_role,
        "host_species": cleaned_species,
        "valid_probes_count": 0,
        "matched_neighbors": [],
        "matched_clusters": [],
        "predicted_targets": [],
    }
    if not assays:
        return empty_res

    ctx = _build_bipartite_context(
        assays,
        store,
        target_role=clean_role,
        min_lysis_score=min_lysis_score,
        min_eop=min_eop,
        records_by_id=records_by_id,
        records_by_code=records_by_code,
    )
    target_map: Dict[str, Dict[str, Any]] = ctx["targets"]
    probe_map: Dict[str, Dict[str, Any]] = ctx["probes"]
    scores: Dict[Tuple[str, str], float] = ctx["scores"]

    probe_name_to_id = {pr["name"].upper(): pid for pid, pr in probe_map.items()}
    parsed_readings: Dict[str, float] = {}
    for raw_k, raw_v in probe_readings.items():
        pid = _match_probe_id(raw_k, probe_map, probe_name_to_id)
        sc = _parse_reading_score(raw_v)
        if pid and sc is not None:
            parsed_readings[pid] = sc

    if not parsed_readings:
        return empty_res

    target_to_cluster, clusters_meta = _assign_target_clusters(
        store,
        target_map,
        target_role=clean_role,
        panel_id=panel_id,
        host_species=cleaned_species,
        min_lysis_score=min_lysis_score,
        min_eop=min_eop,
        min_similarity=min_similarity,
        min_shared_positives=1,
    )
    cluster_info_by_id = {c["cluster_id"]: c for c in clusters_meta}

    # 计算样本向量与库存每个靶标在已提交探针上的综合匹配度（阴阳一致率 0.65 + 强弱余弦/差值相似 0.35）
    input_pos = {pid for pid, sc in parsed_readings.items() if sc >= float(min_lysis_score)}
    neighbor_rows: List[Dict[str, Any]] = []
    for tid, t_entry in target_map.items():
        if not t_entry["positives"]:
            continue
        shared = set(parsed_readings.keys()) & t_entry["tested"]
        if not shared:
            continue
        agree = 0
        sq_diff = 0.0
        for pid in shared:
            in_sc = parsed_readings[pid]
            tr_sc = scores.get((tid, pid), 0.0)
            in_p = in_sc >= float(min_lysis_score)
            tr_p = tr_sc > 0.0
            if in_p == tr_p:
                agree += 1
            sq_diff += ((in_sc - tr_sc) / 5.0) ** 2
        agree_rate = agree / len(shared)
        intensity_sim = max(0.0, 1.0 - math.sqrt(sq_diff / len(shared)))
        # Jaccard 阳性重合辅助打破全阴高一致的平局
        tr_pos = t_entry["positives"] & shared
        jacc_bonus = (len(input_pos & tr_pos) / len(input_pos | tr_pos)) if (input_pos | tr_pos) else 0.0
        sim_score = 0.55 * agree_rate + 0.30 * intensity_sim + 0.15 * jacc_bonus
        cid = target_to_cluster.get(tid, "")
        neighbor_rows.append(
            {
                "target_id": tid,
                "target_name": t_entry["name"],
                "cluster_id": cid,
                "cluster_label": cluster_info_by_id.get(cid, {}).get("label", ""),
                "similarity_pct": round(sim_score * 100.0, 1),
                "agree_count": agree,
                "shared_tested_count": len(shared),
                "known_positive_count": len(t_entry["positives"]),
                "_sim_raw": sim_score,
            }
        )

    neighbor_rows.sort(
        key=lambda item: (-item["_sim_raw"], -item["shared_tested_count"], _natural_sort_key(item["target_name"]))
    )
    top_neighbors = neighbor_rows[: max(1, int(top_neighbors_k))]
    confident_neighbors = [nb for nb in top_neighbors if nb["_sim_raw"] >= 0.65] or top_neighbors[:2]

    # 按表型簇汇总归属概率
    cluster_votes: Dict[str, List[float]] = {}
    for nb in neighbor_rows[:10]:
        if nb["cluster_id"] and nb["_sim_raw"] >= 0.60:
            cluster_votes.setdefault(nb["cluster_id"], []).append(nb["_sim_raw"])
    matched_clusters = [
        {
            "cluster_id": cid,
            "label": cluster_info_by_id.get(cid, {}).get("label", cid),
            "match_score_pct": round((sum(vals) / len(vals)) * 100.0, 1),
            "supporting_members": len(vals),
            "hint": cluster_info_by_id.get(cid, {}).get("hint", ""),
        }
        for cid, vals in cluster_votes.items()
    ]
    matched_clusters.sort(key=lambda c: (-c["match_score_pct"], -c["supporting_members"]))

    # 对所有非输入探针推算预期裂解概率及参考得分
    in_probe_set = set(parsed_readings.keys())
    predicted_targets: List[Dict[str, Any]] = []
    for pid in sorted(probe_map.keys(), key=lambda k: _natural_sort_key(probe_map[k]["name"])):
        if pid in in_probe_set:
            continue
        weighted_pos = 0.0
        weighted_score = 0.0
        weight_sum = 0.0
        support_pos = 0
        support_total = 0
        for nb in confident_neighbors:
            tid = nb["target_id"]
            if pid not in target_map[tid]["tested"]:
                continue
            w = max(0.05, nb["_sim_raw"])
            sc = scores.get((tid, pid), 0.0)
            is_p = sc > 0.0
            support_total += 1
            if is_p:
                support_pos += 1
            weighted_pos += w * (1.0 if is_p else 0.0)
            weighted_score += w * sc
            weight_sum += w

        if support_total == 0 or weight_sum <= 0.0:
            continue
        prob = weighted_pos / weight_sum
        est_sc = weighted_score / weight_sum
        conf = "high" if (support_total >= 2 and abs(prob - 0.5) >= 0.30) else ("medium" if support_total >= 1 else "low")
        predicted_targets.append(
            {
                "target_id": pid,
                "target_name": probe_map[pid]["name"],
                "species": probe_map[pid]["species"],
                "predicted_positive": prob >= 0.50,
                "predicted_probability": round(prob, 3),
                "estimated_lysis_score": round(est_sc, 2),
                "supporting_positive_neighbors": support_pos,
                "supporting_tested_neighbors": support_total,
                "confidence": conf,
            }
        )

    predicted_targets.sort(
        key=lambda item: (-item["predicted_probability"], -item["estimated_lysis_score"], _natural_sort_key(item["target_name"]))
    )

    for row in top_neighbors:
        row.pop("_sim_raw", None)

    return {
        "target_role": clean_role,
        "host_species": cleaned_species,
        "valid_probes_count": len(parsed_readings),
        "matched_neighbors": top_neighbors,
        "matched_clusters": matched_clusters[:5],
        "predicted_targets": predicted_targets,
    }


def _build_continuous_raw_scores(
    assays: Sequence[Mapping[str, Any]],
    records_by_id: Mapping[str, Mapping[str, Any]],
    records_by_code: Mapping[str, Mapping[str, Any]],
) -> Dict[Tuple[str, str], float]:
    """按最新批次共识提取每对 (phage_id, host_id) 的连续原始裂解强度（0..5，不被阈值清零）。"""
    buckets: Dict[Tuple[str, str], List[Mapping[str, Any]]] = {}
    host_id_by_name: Dict[str, str] = {}
    for a in assays:
        pid = str(a["phage_sample_id"])
        h_name = str(a["host_name"]).strip()
        if not h_name:
            continue
        h_sid = str(a.get("host_strain_id") or "").strip()
        if h_name not in host_id_by_name or (h_sid and host_id_by_name[h_name].startswith("ext:")):
            rec = records_by_id.get(h_sid) or records_by_code.get(h_name.upper()) or {}
            host_id_by_name[h_name] = h_sid or str(rec.get("id") or f"ext:{h_name}")
        buckets.setdefault((pid, h_name), []).append(a)

    raw_scores: Dict[Tuple[str, str], float] = {}
    for (pid, h_name), cell_assays in buckets.items():
        cons = resolve_pair_consensus(cell_assays)["latest_batch_rows"]
        ms, me = _aggregate_cell_metrics(cons)
        if ms is not None and ms > 0.0:
            val = float(ms)
        elif me is not None and me > 0.0:
            val = max(0.2, min(5.0, math.log10(max(1e-6, float(me))) + 6.0))
        else:
            val = 0.0
        raw_scores[(pid, host_id_by_name[h_name])] = val
    return raw_scores


def _compute_phage_pairwise_sims(
    phage_ids: Sequence[str],
    phage_map: Mapping[str, Dict[str, Any]],
    raw_scores: Mapping[Tuple[str, str], float],
    *,
    min_shared_tested: int,
    min_similarity: float,
    min_shared_positives: int = 2,
) -> Dict[str, List[Tuple[str, float]]]:
    """在共测宿主骨干上基于连续裂解谱 Dice-Cosine 计算相似邻居（抗批间弱斑波动且强制共阳数 >= 2）。"""
    neighbors: Dict[str, List[Tuple[str, float]]] = {}
    n = len(phage_ids)
    req_shared_pos = max(1, int(min_shared_positives))
    for i in range(n):
        pa = phage_ids[i]
        ta = phage_map[pa]["tested"]
        if not ta:
            continue
        for j in range(i + 1, n):
            pb = phage_ids[j]
            tb = phage_map[pb]["tested"]
            shared = ta & tb
            if len(shared) < min_shared_tested:
                continue
            dot = 0.0
            na2 = 0.0
            nb2 = 0.0
            shared_sig = 0
            for h in shared:
                va = raw_scores.get((pa, h), 0.0)
                vb = raw_scores.get((pb, h), 0.0)
                dot += va * vb
                na2 += va * va
                nb2 += vb * vb
                if va >= 2.0 and vb >= 2.0:
                    shared_sig += 1
            denom = na2 + nb2
            if shared_sig < req_shared_pos or na2 <= 1e-12 or nb2 <= 1e-12 or denom <= 1e-12:
                continue
            sim = max(0.0, min(1.0, (2.0 * dot) / denom))
            if sim >= min_similarity - 1e-9:
                neighbors.setdefault(pa, []).append((pb, sim))
                neighbors.setdefault(pb, []).append((pa, sim))
    for pid in neighbors:
        neighbors[pid].sort(key=lambda pair: (-pair[1], _natural_sort_key(phage_map[pair[0]]["name"])))
    return neighbors


def _host_genus_prefix(host_name: str, host_species: str) -> str:
    upper = host_name.strip().upper()
    for pref in ("HJBV", "SMBS", "QDBA", "FLCA"):
        if upper.startswith(pref):
            return pref
    if "弧菌" in host_species:
        return "HJBV"
    if "沙门" in host_species:
        return "SMBS"
    if "气单胞" in host_species:
        return "QDBA"
    return upper[:4]


def _phage_genus_compatible(phage_name: str, host_genus: str, phage_tested_hosts: Set[str], host_map: Mapping[str, Dict[str, Any]]) -> bool:
    """只在同一菌群子域或该噬菌体已有该属实测覆盖时才执行空白格协同推断，防止跨属盲目预测。"""
    p_upper = phage_name.strip().upper()
    if p_upper.startswith("HJPV") and host_genus == "SMBS":
        return False
    if p_upper.startswith("SMPS") and host_genus == "HJBV":
        return False
    for hid in phage_tested_hosts:
        h_info = host_map.get(hid, {})
        if _host_genus_prefix(str(h_info.get("name", "")), str(h_info.get("species", ""))) == host_genus:
            return True
    return False


def _load_genomic_fusion_context(
    db_path: Path,
    min_rbp_similarity: float,
) -> Dict[str, Any]:
    """从 strain.db 读取已缓存的基因组特征与 RBP 同源邻居图（无缓存时零开销返回空态）。"""
    empty: Dict[str, Any] = {
        "features": {},
        "rbp_neighbors": {},
        "phages_with_rbp": 0,
        "hosts_with_defense": 0,
    }
    if not db_path.is_file():
        return empty

    bridge = BiobankGenomicBridge(strain_db_path=db_path)
    feat_svc = GenomicFeatureService(bridge=bridge)
    feats = feat_svc.get_all_cached_features()
    if not feats:
        return empty

    rbp_svc = RbpHomologyService(feature_service=feat_svc, prefer_blast=False)
    cached_pairs = rbp_svc.get_all_cached_pairs()
    rbp_neighbors: Dict[str, List[Tuple[str, Dict[str, Any]]]] = {}
    cutoff = max(0.30, min(1.0, float(min_rbp_similarity)))
    for (pa, pb), info in cached_pairs.items():
        if float(info.get("rbp_score") or 0.0) >= cutoff - 1e-9:
            rbp_neighbors.setdefault(pa, []).append((pb, info))
            rbp_neighbors.setdefault(pb, []).append((pa, info))
    for pid in rbp_neighbors:
        rbp_neighbors[pid].sort(key=lambda item: -float(item[1].get("rbp_score") or 0.0))

    phages_with_rbp = sum(1 for f in feats.values() if f.get("rbp_proteins"))
    hosts_with_defense = sum(
        1
        for f in feats.values()
        if f.get("defense_systems") or (f.get("defense_scan_status") == "completed" and f.get("sample_type", "").lower() != "phage")
    )
    return {
        "features": feats,
        "rbp_neighbors": rbp_neighbors,
        "phages_with_rbp": phages_with_rbp,
        "hosts_with_defense": hosts_with_defense,
    }


def _evaluate_rbp_neighbor_signal(
    pid: str,
    hid: str,
    rbp_neighbors: Mapping[str, Sequence[Tuple[str, Dict[str, Any]]]],
    phage_map: Mapping[str, Dict[str, Any]],
    scores: Mapping[Tuple[str, str], float],
    raw_scores: Mapping[Tuple[str, str], float],
) -> Optional[Dict[str, Any]]:
    """计算单个未测空位 (pid, hid) 来自 RBP 尾丝同源参考噬菌体的贝叶斯支持信号。"""
    nbs = rbp_neighbors.get(pid)
    if not nbs:
        return None
    pos_w = 0.0
    tot_w = 0.0
    raw_w = 0.0
    pos_refs: List[Tuple[str, float, float, bool, bool]] = []
    tested_cnt = 0
    for nb_pid, rbp_info in nbs:
        if nb_pid not in phage_map or hid not in phage_map[nb_pid]["tested"]:
            continue
        tested_cnt += 1
        r_score = float(rbp_info.get("rbp_score") or 0.0)
        tot_w += r_score
        nb_pos_sc = scores.get((nb_pid, hid), 0.0)
        nb_raw_sc = raw_scores.get((nb_pid, hid), nb_pos_sc)
        raw_w += r_score * nb_raw_sc
        if nb_pos_sc > 0.0:
            pos_w += r_score
            pos_refs.append(
                (
                    phage_map[nb_pid]["name"],
                    r_score,
                    nb_raw_sc,
                    bool(rbp_info.get("c_term_matched")),
                    bool(rbp_info.get("n_term_only")),
                )
            )
    if not pos_refs or tot_w <= 0.0:
        return None
    avg_rbp = tot_w / tested_cnt
    bayes = (pos_w + 1.0 * 0.20) / (tot_w + 1.0)
    prob_rbp = bayes * (0.25 + 0.75 * avg_rbp)
    pos_refs.sort(key=lambda x: -x[1])
    top = pos_refs[0]
    return {
        "prob_rbp": prob_rbp,
        "est_score": raw_w / tot_w,
        "supporting_positives": len(pos_refs),
        "supporting_tested": tested_cnt,
        "best_rbp_pct": round(top[1] * 100.0, 1),
        "c_term_matched": any(item[3] for item in pos_refs),
        "n_term_only": all(item[4] for item in pos_refs) and not any(item[3] for item in pos_refs),
        "ref_phages": [item[0] for item in pos_refs[:3]],
    }


def _fuse_genomic_signals_for_pair(
    pid: str,
    hid: str,
    *,
    prob_pheno: Optional[float],
    rbp_sig: Optional[Dict[str, Any]],
    features_map: Mapping[str, Mapping[str, Any]],
    use_genomic_fusion: bool,
) -> Tuple[float, Dict[str, Any], List[str]]:
    """融合表型概率、RBP 尾丝同源概率与宿主防御/噬菌体抗防御对抗修正。"""
    if not use_genomic_fusion:
        return (
            float(prob_pheno or 0.0),
            {
                "evidence_mode": "phenotype_only",
                "rbp_similarity_pct": None,
                "rbp_c_term_matched": None,
                "rbp_n_term_only": False,
                "rbp_reference_phages": [],
                "host_defense_scanned": False,
                "countered_defenses": [],
                "uncountered_defenses": [],
                "is_temperate": False,
                "defense_modifier": 0.0,
            },
            [],
        )

    if prob_pheno is not None and rbp_sig is not None:
        base_prob = 0.65 * prob_pheno + 0.35 * float(rbp_sig["prob_rbp"])
        ev_mode = "phenotype_and_rbp"
    elif prob_pheno is not None:
        base_prob = prob_pheno
        ev_mode = "phenotype_with_defense"
    elif rbp_sig is not None:
        base_prob = float(rbp_sig["prob_rbp"])
        ev_mode = "rbp_only"
    else:
        base_prob = 0.0
        ev_mode = "none"

    p_feat = features_map.get(pid) or {}
    h_feat = features_map.get(hid) or {}
    def_eval = evaluate_defense_compatibility(
        host_defenses=h_feat.get("defense_systems") or [],
        phage_anti_defenses=p_feat.get("anti_defense_factors") or [],
        phage_lifestyle=str(p_feat.get("lifestyle") or ""),
        host_defense_scanned=str(h_feat.get("defense_scan_status") or "") == "completed",
    )

    if ev_mode == "phenotype_with_defense" and not def_eval["host_defense_scanned"] and not def_eval["is_temperate"]:
        ev_mode = "phenotype_only"

    extra_ev: List[str] = []
    if rbp_sig is not None:
        tag = "C端受体域保守" if rbp_sig["c_term_matched"] else ("仅N端保守" if rbp_sig["n_term_only"] else "序列同源")
        extra_ev.append(
            f"尾丝 RBP 最高 {rbp_sig['best_rbp_pct']:.0f}% 同源（{tag}，参考 {'、'.join(rbp_sig['ref_phages'])}）"
        )
    extra_ev.extend(def_eval["evidence_tags"])

    adjusted = max(0.05, min(0.98, base_prob + float(def_eval["net_modifier"])))
    bundle = {
        "evidence_mode": ev_mode,
        "base_probability": round(base_prob, 3),
        "rbp_similarity_pct": rbp_sig["best_rbp_pct"] if rbp_sig else None,
        "rbp_c_term_matched": rbp_sig["c_term_matched"] if rbp_sig else None,
        "rbp_n_term_only": bool(rbp_sig["n_term_only"]) if rbp_sig else False,
        "rbp_reference_phages": rbp_sig["ref_phages"] if rbp_sig else [],
        "host_defense_scanned": def_eval["host_defense_scanned"],
        "countered_defenses": def_eval["countered_defenses"],
        "uncountered_defenses": def_eval["uncountered_defenses"],
        "is_temperate": def_eval["is_temperate"],
        "defense_modifier": def_eval["net_modifier"],
    }
    return adjusted, bundle, extra_ev


def predict_matrix_gap_candidates(
    store: AssayStoreProtocol,
    *,
    panel_id: Optional[str] = None,
    host_species: Optional[str] = None,
    min_lysis_score: int = 2,
    min_eop: float = 0.01,
    min_similarity: float = 0.50,
    min_support_neighbors: int = 1,
    min_shared_tested: int = 3,
    limit: int = 200,
    include_genomic_prior: bool = True,
    use_genomic_fusion: bool = True,
    min_rbp_similarity: float = 0.45,
) -> Dict[str, Any]:
    """扫描配型矩阵未测定空白格，融合表型相似邻居、RBP 尾丝蛋白同源与宿主防御对抗推断高潜阳性配对。"""
    all_assays = store.list_assays(panel_id=panel_id, limit=50000)
    cleaned_species, assays = filter_assays_by_host_species(all_assays, host_species)
    db_path = Path(getattr(store, "db_path", "")) if getattr(store, "db_path", None) else Path("")
    records_by_id, records_by_code = _load_records_meta_map(db_path)

    if not assays:
        return {
            "panel_id": panel_id,
            "host_species": cleaned_species,
            "total_untested_pairs": 0,
            "eligible_compatible_gaps": 0,
            "predicted_positive_count": 0,
            "genomic_fusion_active": False,
            "phages_with_rbp": 0,
            "hosts_with_defense": 0,
            "candidates": [],
        }

    ctx = _build_bipartite_context(
        assays,
        store,
        target_role="phage",
        min_lysis_score=min_lysis_score,
        min_eop=min_eop,
        records_by_id=records_by_id,
        records_by_code=records_by_code,
    )
    phage_map: Dict[str, Dict[str, Any]] = ctx["targets"]
    host_map: Dict[str, Dict[str, Any]] = ctx["probes"]
    scores: Dict[Tuple[str, str], float] = ctx["scores"]
    raw_scores = _build_continuous_raw_scores(assays, records_by_id, records_by_code)

    phage_ids = sorted(phage_map.keys(), key=lambda k: _natural_sort_key(phage_map[k]["name"]))
    host_ids = sorted(host_map.keys(), key=lambda k: _natural_sort_key(host_map[k]["name"]))
    sim_neighbors = _compute_phage_pairwise_sims(
        phage_ids,
        phage_map,
        raw_scores,
        min_shared_tested=max(1, int(min_shared_tested)),
        min_similarity=max(0.50, min(1.0, float(min_similarity))),
        min_shared_positives=2,
    )

    genomic_ctx = (
        _load_genomic_fusion_context(db_path, min_rbp_similarity)
        if use_genomic_fusion
        else {"features": {}, "rbp_neighbors": {}, "phages_with_rbp": 0, "hosts_with_defense": 0}
    )
    genomic_active = bool(use_genomic_fusion and (genomic_ctx["phages_with_rbp"] > 0 or genomic_ctx["hosts_with_defense"] > 0))
    req_support = max(1, int(min_support_neighbors))

    untested_total = 0
    compatible_gaps = 0
    candidates: List[Dict[str, Any]] = []

    for pid in phage_ids:
        p_info = phage_map[pid]
        p_neighbors = sim_neighbors.get(pid, [])
        p_rec = records_by_id.get(pid) or records_by_code.get(p_info["name"].upper()) or {}
        p_meta = p_rec.get("metadata") or {}
        opt_host = str(p_meta.get("optimalHostCode") or p_meta.get("initialHostCode") or "").strip().upper()

        for hid in host_ids:
            if hid in p_info["tested"]:
                continue
            untested_total += 1
            h_info = host_map[hid]
            h_genus = _host_genus_prefix(h_info["name"], h_info["species"])
            if not _phage_genus_compatible(p_info["name"], h_genus, p_info["tested"], host_map):
                continue
            compatible_gaps += 1

            pos_weights = 0.0
            total_weights = 0.0
            weighted_raw_score = 0.0
            pos_neighbors: List[Tuple[str, float, float]] = []
            tested_neighbors_cnt = 0

            for nb_pid, sim_val in p_neighbors:
                if hid not in phage_map[nb_pid]["tested"]:
                    continue
                tested_neighbors_cnt += 1
                nb_pos_sc = scores.get((nb_pid, hid), 0.0)
                nb_raw_sc = raw_scores.get((nb_pid, hid), nb_pos_sc)
                total_weights += sim_val
                weighted_raw_score += sim_val * nb_raw_sc
                if nb_pos_sc > 0.0:
                    pos_weights += sim_val
                    pos_neighbors.append((phage_map[nb_pid]["name"], sim_val, nb_raw_sc))

            prob_pheno: Optional[float] = None
            avg_neighbor_sim = 0.0
            if len(pos_neighbors) >= req_support and total_weights > 0.0:
                avg_neighbor_sim = total_weights / tested_neighbors_cnt
                bayesian_pos = (pos_weights + 1.0 * 0.20) / (total_weights + 1.0)
                prob_pheno = bayesian_pos * (0.25 + 0.75 * avg_neighbor_sim)

            rbp_sig = (
                _evaluate_rbp_neighbor_signal(pid, hid, genomic_ctx["rbp_neighbors"], phage_map, scores, raw_scores)
                if genomic_active
                else None
            )
            if rbp_sig is not None and rbp_sig["supporting_positives"] < req_support and prob_pheno is None:
                rbp_sig = None

            if prob_pheno is None and rbp_sig is None:
                continue

            fused_prob, genomic_bundle, genomic_ev = _fuse_genomic_signals_for_pair(
                pid,
                hid,
                prob_pheno=prob_pheno,
                rbp_sig=rbp_sig,
                features_map=genomic_ctx["features"],
                use_genomic_fusion=genomic_active,
            )
            base_prob_check = float(genomic_bundle.get("base_probability") or (prob_pheno or 0.0))
            if base_prob_check < 0.25:
                continue

            prior_boost = 0.0
            evidence: List[str] = []
            if prob_pheno is not None:
                est_score = weighted_raw_score / total_weights
                evidence.append(
                    f"{len(pos_neighbors)}/{tested_neighbors_cnt} 株相似噬菌体可裂解（平均相似 {avg_neighbor_sim * 100:.0f}%，预估 {est_score:.1f} 分）"
                )
            else:
                assert rbp_sig is not None
                est_score = float(rbp_sig["est_score"])
            evidence.extend(genomic_ev)

            if opt_host and opt_host == h_info["name"].upper():
                prior_boost += 0.10
                evidence.append("登记为原分离/扩增宿主")
            if h_info["positives"]:
                evidence.append(f"已有 {len(h_info['positives'])} 株噬菌体可裂解")
            else:
                evidence.append("难治菌潜在突破")

            if include_genomic_prior and not genomic_active and p_info["is_sequenced"] and h_info["is_sequenced"]:
                prior_boost += 0.03
                evidence.append("双边已测序")

            final_prob = max(0.05, min(0.98, fused_prob + prior_boost))
            if final_prob < 0.22:
                continue

            sup_pos = len(pos_neighbors) if prob_pheno is not None else int(rbp_sig["supporting_positives"] if rbp_sig else 0)
            sup_tested = tested_neighbors_cnt if prob_pheno is not None else int(rbp_sig["supporting_tested"] if rbp_sig else 0)
            top_refs = [name for name, _, _ in pos_neighbors[:3]] if pos_neighbors else (rbp_sig["ref_phages"] if rbp_sig else [])

            candidates.append(
                {
                    "phage_sample_id": pid,
                    "phage_name": p_info["name"],
                    "host_strain_id": None if hid.startswith("ext:") else hid,
                    "host_name": h_info["name"],
                    "host_species": h_info["species"],
                    "host_is_refractory": len(h_info["positives"]) == 0,
                    "predicted_positive": final_prob >= 0.50,
                    "predicted_probability": round(final_prob, 3),
                    "estimated_lysis_score": round(est_score, 2),
                    "supporting_positives": sup_pos,
                    "supporting_tested": sup_tested,
                    "top_supporting_phages": top_refs,
                    "evidence": evidence,
                    "genomic_evidence": genomic_bundle,
                }
            )

    candidates.sort(
        key=lambda item: (
            -item["predicted_probability"],
            -item["supporting_positives"],
            -item["estimated_lysis_score"],
            _natural_sort_key(item["phage_name"]),
            _natural_sort_key(item["host_name"]),
        )
    )

    cap = max(1, min(300, int(limit)))
    return {
        "panel_id": panel_id,
        "host_species": cleaned_species,
        "total_untested_pairs": untested_total,
        "eligible_compatible_gaps": compatible_gaps,
        "predicted_positive_count": len(candidates),
        "genomic_fusion_active": genomic_active,
        "phages_with_rbp": genomic_ctx["phages_with_rbp"],
        "hosts_with_defense": genomic_ctx["hosts_with_defense"],
        "candidates": candidates[:cap],
    }


def predict_host_range_for_genomic_phage(
    store: AssayStoreProtocol,
    *,
    bridge: Optional[BiobankGenomicBridge] = None,
    phage_sample_id: Optional[str] = None,
    task_id: Optional[str] = None,
    task_module: str = "annotation",
    panel_id: Optional[str] = None,
    host_species: Optional[str] = None,
    min_lysis_score: int = 2,
    min_eop: float = 0.01,
    min_rbp_similarity: float = 0.40,
    limit: int = 80,
    prefer_blast: bool = True,
) -> Dict[str, Any]:
    """针对零湿实验的新测序噬菌体（库内样本或任意已完成注释/结构任务），基于 RBP 尾丝同源与宿主防御预测可裂解宿主谱。"""
    db_path = Path(getattr(store, "db_path", "")) if getattr(store, "db_path", None) else Path("")
    eff_bridge = bridge or BiobankGenomicBridge(strain_db_path=db_path)
    feat_svc = GenomicFeatureService(bridge=eff_bridge)
    records_by_id, records_by_code = _load_records_meta_map(db_path)

    query_feat: Optional[Dict[str, Any]] = None
    query_name = ""
    exclude_sid: Optional[str] = None

    if phage_sample_id:
        exclude_sid = str(phage_sample_id).strip()
        query_feat = feat_svc.get_sample_feature(exclude_sid)
        if query_feat is None:
            feat_svc.sync_all_linked_features()
            query_feat = feat_svc.get_sample_feature(exclude_sid)
        rec = records_by_id.get(exclude_sid) or {}
        query_name = str(rec.get("sample_code") or rec.get("name") or exclude_sid)
    elif task_id:
        query_feat = feat_svc.extract_standalone_task_feature(task_id=str(task_id).strip(), task_module=task_module)
        query_name = str(query_feat.get("task_name") or task_id)
    else:
        raise ValueError("必须指定 phage_sample_id 或 task_id 之一")

    if not query_feat:
        raise LookupError(f"目标样本尚未关联注释或结构分析任务: {phage_sample_id or task_id}")

    query_rbps = query_feat.get("rbp_proteins") or []
    all_assays = store.list_assays(panel_id=panel_id, limit=50000)
    cleaned_species, assays = filter_assays_by_host_species(all_assays, host_species)
    all_cached_feats = feat_svc.get_all_cached_features()
    rbp_svc = RbpHomologyService(feature_service=feat_svc, prefer_blast=prefer_blast)

    base_resp: Dict[str, Any] = {
        "query_name": query_name,
        "phage_sample_id": exclude_sid,
        "task_id": task_id,
        "task_module": task_module if task_id else None,
        "host_species": cleaned_species,
        "engine": rbp_svc.detect_engine()[0],
        "rbp_count": len(query_rbps),
        "rbp_proteins": [
            {
                "locus_tag": r["locus_tag"],
                "product": r["product"],
                "role": r["role"],
                "length_aa": r["length_aa"],
                "source": r["source"],
            }
            for r in query_rbps
        ],
        "phage_lifestyle": query_feat.get("lifestyle") or "",
        "phage_anti_defenses": [
            f"{a.get('raw_name') or a.get('label')} ({a.get('target_family')})"
            for a in (query_feat.get("anti_defense_factors") or [])
        ],
        "matched_reference_phages": [],
        "predicted_hosts": [],
        "warnings": [],
    }
    if not query_rbps:
        base_resp["warnings"].append("未在该任务/样本产物中识别到 >=60aa 的尾丝/受体结合蛋白(RBP)，请先运行噬菌体结构分析或检查注释产物。")
        return base_resp
    if not assays:
        base_resp["warnings"].append("当前范围内暂无库存配型参考数据，无法外推宿主谱。")
        return base_resp

    ctx = _build_bipartite_context(
        assays,
        store,
        target_role="phage",
        min_lysis_score=min_lysis_score,
        min_eop=min_eop,
        records_by_id=records_by_id,
        records_by_code=records_by_code,
    )
    phage_map: Dict[str, Dict[str, Any]] = ctx["targets"]
    host_map: Dict[str, Dict[str, Any]] = ctx["probes"]
    scores: Dict[Tuple[str, str], float] = ctx["scores"]
    raw_scores = _build_continuous_raw_scores(assays, records_by_id, records_by_code)

    ref_phage_feats = {pid: f for pid, f in all_cached_feats.items() if pid in phage_map and f.get("rbp_proteins")}
    if not ref_phage_feats:
        base_resp["warnings"].append("配型库内尚无已关联基因组并提取尾丝蛋白的参考噬菌体，请先在底部关联至少 1 株已有配型谱的噬菌体并同步特征。")
        return base_resp

    engine, rbp_hits = rbp_svc.compare_query_against_library(
        query_rbps,
        ref_phage_feats,
        exclude_sample_id=exclude_sid,
    )
    base_resp["engine"] = engine

    sim_cutoff = max(0.30, min(1.0, float(min_rbp_similarity)))
    matched_refs: List[Tuple[str, Dict[str, Any]]] = [
        (rid, info) for rid, info in rbp_hits.items() if float(info["rbp_score"]) >= sim_cutoff - 1e-9
    ]
    matched_refs.sort(key=lambda item: (-float(item[1]["rbp_score"]), _natural_sort_key(phage_map[item[0]]["name"])))

    base_resp["matched_reference_phages"] = [
        {
            "phage_sample_id": rid,
            "phage_name": phage_map[rid]["name"],
            "rbp_similarity_pct": round(float(info["rbp_score"]) * 100.0, 1),
            "best_pident": info["best_pident"],
            "c_term_matched": info["c_term_matched"],
            "n_term_only": info["n_term_only"],
            "known_positive_hosts": len(phage_map[rid]["positives"]),
        }
        for rid, info in matched_refs[:12]
    ]
    if not matched_refs:
        base_resp["warnings"].append(f"未在库内参考噬菌体中找到 RBP 相似度 >= {int(sim_cutoff * 100)}% 的同源尾丝，可适当调低 RBP 相似度阈值。")
        return base_resp

    predicted_hosts: List[Dict[str, Any]] = []
    for hid, h_info in host_map.items():
        pos_w = 0.0
        tot_w = 0.0
        raw_w = 0.0
        pos_refs: List[Tuple[str, float, float, bool, bool]] = []
        tested_cnt = 0
        for rid, info in matched_refs:
            if hid not in phage_map[rid]["tested"]:
                continue
            tested_cnt += 1
            rs = float(info["rbp_score"])
            tot_w += rs
            nb_pos = scores.get((rid, hid), 0.0)
            nb_raw = raw_scores.get((rid, hid), nb_pos)
            raw_w += rs * nb_raw
            if nb_pos > 0.0:
                pos_w += rs
                pos_refs.append((phage_map[rid]["name"], rs, nb_raw, bool(info["c_term_matched"]), bool(info["n_term_only"])))
        if not pos_refs or tot_w <= 0.0:
            continue

        avg_rbp = tot_w / tested_cnt
        bayes = (pos_w + 1.0 * 0.15) / (tot_w + 1.0)
        base_prob = bayes * (0.25 + 0.75 * avg_rbp)

        h_feat = all_cached_feats.get(hid) or {}
        def_eval = evaluate_defense_compatibility(
            host_defenses=h_feat.get("defense_systems") or [],
            phage_anti_defenses=query_feat.get("anti_defense_factors") or [],
            phage_lifestyle=str(query_feat.get("lifestyle") or ""),
            host_defense_scanned=str(h_feat.get("defense_scan_status") or "") == "completed",
        )
        final_prob = max(0.05, min(0.98, base_prob + float(def_eval["net_modifier"])))
        est_score = raw_w / tot_w

        pos_refs.sort(key=lambda x: -x[1])
        top = pos_refs[0]
        c_matched = any(x[3] for x in pos_refs)
        n_only = all(x[4] for x in pos_refs) and not c_matched
        rbp_tag = "C端受体域保守" if c_matched else ("仅N端保守" if n_only else "序列同源")
        ev = [
            f"{len(pos_refs)}/{tested_cnt} 株尾丝同源参考株可裂解（最高 RBP {top[1] * 100:.0f}% · {rbp_tag}）",
            *def_eval["evidence_tags"],
        ]

        predicted_hosts.append(
            {
                "host_strain_id": None if hid.startswith("ext:") else hid,
                "host_name": h_info["name"],
                "host_species": h_info["species"],
                "host_is_refractory": len(h_info["positives"]) == 0,
                "predicted_positive": final_prob >= 0.50,
                "predicted_probability": round(final_prob, 3),
                "estimated_lysis_score": round(est_score, 2),
                "supporting_positives": len(pos_refs),
                "supporting_tested": tested_cnt,
                "top_supporting_phages": [x[0] for x in pos_refs[:3]],
                "evidence": ev,
                "genomic_evidence": {
                    "evidence_mode": "rbp_only",
                    "rbp_similarity_pct": round(top[1] * 100.0, 1),
                    "rbp_c_term_matched": c_matched,
                    "rbp_n_term_only": n_only,
                    "rbp_reference_phages": [x[0] for x in pos_refs[:3]],
                    "host_defense_scanned": def_eval["host_defense_scanned"],
                    "countered_defenses": def_eval["countered_defenses"],
                    "uncountered_defenses": def_eval["uncountered_defenses"],
                    "is_temperate": def_eval["is_temperate"],
                    "defense_modifier": def_eval["net_modifier"],
                },
            }
        )

    predicted_hosts.sort(
        key=lambda item: (
            -item["predicted_probability"],
            -item["supporting_positives"],
            -item["estimated_lysis_score"],
            _natural_sort_key(item["host_name"]),
        )
    )
    cap = max(1, min(300, int(limit)))
    base_resp["predicted_hosts"] = predicted_hosts[:cap]
    return base_resp
