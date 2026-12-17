# -*- coding: utf-8 -*-
"""
反向筛选代表组合与分型盘设计引擎 (`sentinel_panel_designer`):
- 模式 A：基于实测配型矩阵的双向代表盘挑选（挑选少量宿主菌筛分噬菌体 / 挑噬菌体分型宿主）
  * 跨批次稀疏交叠感知（Anchor Coverage Penalty），确保新老批次连通不断层
  * 三角色协同：广谱捕捞诱饵 + NA 感知条件信息增益指纹探针 + 抗染菌同簇冗余平替
  * 在线留一法盲测回测（LOO Accuracy / Precision / Recall & 规模曲线）与难治盲区单独揭示
- 模式 B：面向未配型新菌群的冷启动多维表型代表选盘（结合物种、选择性菌落形态、商品制剂、生态来源与已知扩增宿主）
"""
from __future__ import annotations

import json
import logging
import math
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from .matching_analytics import (
    AssayStoreProtocol,
    _aggregate_cell_metrics,
    _is_cell_positive,
    _natural_sort_key,
    _resolve_phage_labels,
    filter_assays_by_host_species,
    resolve_pair_consensus,
)
from .matching_similarity import compute_phenotype_similarity

logger = logging.getLogger(__name__)

ALLOWED_DESIGN_MODES: Tuple[str, ...] = ("hybrid", "coverage_bait", "discriminating_typing")
ALLOWED_TARGET_ROLES: Tuple[str, ...] = ("phage", "host")
_SEQ_TRUTHY = frozenset({"是", "yes", "true", "1", "y", "已测序"})


def _is_truthy_sequenced(meta: Mapping[str, Any], has_db_seq: bool = False) -> bool:
    if has_db_seq:
        return True
    raw = str(meta.get("isSequenced") or "").strip().lower()
    return raw in _SEQ_TRUTHY


def _safe_meta(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not raw or not isinstance(raw, str):
        return {}
    try:
        loaded = json.loads(raw)
        return loaded if isinstance(loaded, dict) else {}
    except Exception:
        return {}


def _effective_level(score: Optional[float], eop: Optional[float], min_score: int, min_eop: float, is_pos: bool) -> float:
    if not is_pos:
        return 0.0
    if score is not None and score > 0.0:
        return float(score)
    if eop is not None and eop >= min_eop:
        return max(float(min_score), min(5.0, math.log10(max(1e-6, float(eop))) + 6.0))
    return float(max(1, min_score))


def _load_records_meta_map(db_path: Path) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    """从 records 表读取菌株与噬菌体台账元数据（含按 code 索引）。"""
    by_id: Dict[str, Dict[str, Any]] = {}
    by_code: Dict[str, Dict[str, Any]] = {}
    if not db_path.is_file():
        return by_id, by_code
    try:
        with closing(sqlite3.connect(db_path)) as conn:
            conn.row_factory = sqlite3.Row
            has_sal = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sample_analysis_links'"
            ).fetchone()
            linked_ids: Set[str] = set()
            if has_sal:
                for row in conn.execute("SELECT DISTINCT sample_id FROM sample_analysis_links"):
                    linked_ids.add(str(row[0]))

            rows = conn.execute(
                """
                SELECT id, name, sample_code, species, strain, sample_type, sequence_type,
                       source, host, country, sequence, metadata
                FROM records
                """
            ).fetchall()
            for r in rows:
                sid = str(r["id"])
                meta = _safe_meta(r["metadata"])
                has_seq = bool((r["sequence"] or "").strip()) or (sid in linked_ids)
                entry = {
                    "id": sid,
                    "name": str(r["name"] or sid),
                    "sample_code": str(r["sample_code"] or r["name"] or sid),
                    "species": str(r["species"] or "").strip(),
                    "strain": str(r["strain"] or "").strip(),
                    "sample_type": str(r["sample_type"] or "").strip(),
                    "source": str(r["source"] or "").strip(),
                    "host": str(r["host"] or "").strip(),
                    "country": str(r["country"] or "").strip(),
                    "metadata": meta,
                    "is_sequenced": _is_truthy_sequenced(meta, has_seq),
                }
                by_id[sid] = entry
                for k in (entry["sample_code"], entry["name"], entry["strain"]):
                    if k:
                        by_code[k.upper()] = entry
    except Exception as exc:
        logger.warning("读取台账元数据失败: %s", exc)
    return by_id, by_code


def _build_bipartite_context(
    assays: Sequence[Mapping[str, Any]],
    store: AssayStoreProtocol,
    *,
    target_role: str,
    min_lysis_score: int,
    min_eop: float,
    records_by_id: Mapping[str, Mapping[str, Any]],
    records_by_code: Mapping[str, Mapping[str, Any]],
) -> Dict[str, Any]:
    """整理被筛选方(targets)与探针方(probes)双向实测得分矩阵、阳性集合及稳定性指标。"""
    _, pid_to_label = _resolve_phage_labels(assays, store)
    buckets: Dict[Tuple[str, str], List[Mapping[str, Any]]] = {}
    host_meta: Dict[str, Dict[str, str]] = {}

    for a in assays:
        pid = str(a["phage_sample_id"])
        h_name = str(a["host_name"]).strip()
        if not h_name:
            continue
        buckets.setdefault((pid, h_name), []).append(a)
        h_sid = str(a.get("host_strain_id") or "").strip()
        h_sp = str(a.get("host_species") or "").strip()
        if h_name not in host_meta or (h_sid and host_meta[h_name]["id"].startswith("ext:")):
            rec = records_by_id.get(h_sid) or records_by_code.get(h_name.upper()) or {}
            host_meta[h_name] = {
                "id": h_sid or str(rec.get("id") or f"ext:{h_name}"),
                "name": h_name,
                "species": h_sp or str(rec.get("species") or ""),
            }

    targets: Dict[str, Dict[str, Any]] = {}
    probes: Dict[str, Dict[str, Any]] = {}
    scores: Dict[Tuple[str, str], float] = {}  # (target_id, probe_id) -> 0..5

    for (pid, h_name), cell_assays in buckets.items():
        consensus = resolve_pair_consensus(cell_assays)["latest_batch_rows"]
        mean_sc, mean_eop = _aggregate_cell_metrics(consensus)
        is_pos = _is_cell_positive(consensus, min_lysis_score=min_lysis_score, min_eop=min_eop)
        lvl = _effective_level(mean_sc, mean_eop, min_lysis_score, min_eop, is_pos)

        p_rec = records_by_id.get(pid) or records_by_code.get(pid_to_label[pid].upper()) or {}
        h_info = host_meta[h_name]
        h_rec = records_by_id.get(h_info["id"]) or records_by_code.get(h_name.upper()) or {}

        if target_role == "phage":
            tid, tname, tsp, tseq = pid, pid_to_label[pid], "", bool(p_rec.get("is_sequenced"))
            prid, prname, prsp, prseq = h_info["id"], h_name, h_info["species"], bool(h_rec.get("is_sequenced"))
        else:
            tid, tname, tsp, tseq = h_info["id"], h_name, h_info["species"], bool(h_rec.get("is_sequenced"))
            prid, prname, prsp, prseq = pid, pid_to_label[pid], "", bool(p_rec.get("is_sequenced"))

        t_entry = targets.setdefault(
            tid,
            {
                "id": tid,
                "name": tname,
                "species": tsp,
                "is_sequenced": tseq,
                "tested": set(),
                "positives": set(),
                "strong_positives": set(),
            },
        )
        pr_entry = probes.setdefault(
            prid,
            {
                "id": prid,
                "name": prname,
                "species": prsp,
                "is_sequenced": prseq,
                "tested": set(),
                "positives": set(),
                "strong_positives": set(),
                "ambiguous_cnt": 0,
            },
        )

        scores[(tid, prid)] = lvl
        t_entry["tested"].add(prid)
        pr_entry["tested"].add(tid)
        if is_pos:
            t_entry["positives"].add(prid)
            pr_entry["positives"].add(tid)
            if lvl >= max(3.0, float(min_lysis_score)):
                t_entry["strong_positives"].add(prid)
                pr_entry["strong_positives"].add(tid)
            elif lvl < 2.0:
                pr_entry["ambiguous_cnt"] += 1

    return {
        "targets": targets,
        "probes": probes,
        "scores": scores,
        "strong_cutoff": max(3.0, float(min_lysis_score)),
    }


def _assign_target_clusters(
    store: AssayStoreProtocol,
    targets: Mapping[str, Dict[str, Any]],
    *,
    target_role: str,
    panel_id: Optional[str],
    host_species: Optional[str],
    min_lysis_score: int,
    min_eop: float,
    min_similarity: float,
    min_shared_positives: int,
) -> Tuple[Dict[str, str], List[Dict[str, Any]]]:
    """将活跃靶标映射到表型功能簇（未入簇的活跃单株单独成簇，零阳性株留待盲区清单）。"""
    sim_res = compute_phenotype_similarity(
        store,
        entity_type=target_role,
        panel_id=panel_id,
        host_species=host_species,
        min_lysis_score=min_lysis_score,
        min_eop=min_eop,
        min_similarity=min_similarity,
        min_shared_positives=min_shared_positives,
    )
    target_to_cluster: Dict[str, str] = {}
    clusters_meta: List[Dict[str, Any]] = []
    for cl in sim_res.get("clusters", []):
        cid = str(cl["cluster_id"])
        member_ids = [str(m["id"]) for m in cl.get("members", []) if str(m["id"]) in targets]
        if not member_ids:
            continue
        for mid in member_ids:
            target_to_cluster[mid] = cid
        clusters_meta.append(
            {
                "cluster_id": cid,
                "label": f"相似簇 #{cid.split('_')[-1]} ({len(member_ids)}株)",
                "member_ids": member_ids,
                "avg_similarity_pct": cl.get("avg_similarity_pct"),
                "hint": cl.get("hint", ""),
            }
        )

    singleton_idx = 1
    for tid in sorted(targets.keys(), key=lambda k: _natural_sort_key(targets[k]["name"])):
        if tid in target_to_cluster or not targets[tid]["positives"]:
            continue
        cid = f"singleton_{singleton_idx}"
        singleton_idx += 1
        target_to_cluster[tid] = cid
        clusters_meta.append(
            {
                "cluster_id": cid,
                "label": targets[tid]["name"],
                "member_ids": [tid],
                "avg_similarity_pct": 100.0,
                "hint": "独立表型谱",
            }
        )
    return target_to_cluster, clusters_meta


def _find_probe_alternatives(
    probe_id: str,
    probe_map: Mapping[str, Dict[str, Any]],
    selected_set: Set[str],
    capturable_ids: Set[str],
    *,
    allowed_ids: Optional[Set[str]] = None,
) -> List[Dict[str, Any]]:
    """查找在可捕获靶标上表现重合度 >= 80% 的同效平替探针（供防染菌替换）。"""
    base = probe_map[probe_id]
    base_pos = base["positives"] & capturable_ids
    if not base_pos:
        return []
    alts: List[Tuple[float, int, str]] = []
    for cand_id, cand in probe_map.items():
        if cand_id == probe_id or cand_id in selected_set:
            continue
        if allowed_ids is not None and cand_id not in allowed_ids:
            continue
        if not (base_pos <= cand["tested"]):
            continue
        shared_test = base["tested"] & cand["tested"] & capturable_ids
        c_pos = cand["positives"] & shared_test
        b_pos = base_pos & shared_test
        union = b_pos | c_pos
        if not union:
            continue
        jacc = len(b_pos & c_pos) / len(union)
        if jacc >= 0.80:
            alts.append((jacc, len(cand["strong_positives"]), cand_id))
    alts.sort(key=lambda item: (-item[0], -item[1], _natural_sort_key(probe_map[item[2]]["name"])))
    return [
        {
            "entity_id": cid,
            "name": probe_map[cid]["name"],
            "species": probe_map[cid]["species"],
            "similarity_pct": round(sim * 100.0, 1),
            "is_sequenced": probe_map[cid]["is_sequenced"],
        }
        for sim, _, cid in alts[:3]
    ]


def _pick_enrichment_baits(
    candidate_ids: Sequence[str],
    probe_map: Mapping[str, Dict[str, Any]],
    capturable_ids: Set[str],
    target_to_cluster: Mapping[str, str],
    prefer_sequenced: bool,
    already_selected: Sequence[str],
    max_baits: int,
) -> List[Tuple[str, str, Dict[str, Any]]]:
    """采用表型簇加权集合覆盖挑选广谱通用富集诱饵探针。"""
    cluster_sizes: Dict[str, int] = {}
    for tid in capturable_ids:
        cid = target_to_cluster.get(tid, tid)
        cluster_sizes[cid] = cluster_sizes.get(cid, 0) + 1

    covered: Set[str] = set()
    for pid in already_selected:
        covered |= (probe_map[pid]["positives"] & capturable_ids)

    picked: List[Tuple[str, str, Dict[str, Any]]] = []
    used: Set[str] = set(already_selected)
    while len(covered) < len(capturable_ids) and len(picked) < max_baits:
        best: Optional[Tuple[float, int, float, str]] = None
        for pid in candidate_ids:
            if pid in used:
                continue
            pr = probe_map[pid]
            gain = (pr["positives"] & capturable_ids) - covered
            if not gain:
                continue
            # 簇反比权重：每覆盖一个稀有小簇与大簇的权重总和趋向公平
            cluster_weight = sum(1.0 / max(1, cluster_sizes.get(target_to_cluster.get(t, t), 1)) for t in gain)
            seq_bonus = 1.15 if (prefer_sequenced and pr["is_sequenced"]) else 1.0
            strong_ratio = len(pr["strong_positives"] & gain) / len(gain)
            score = cluster_weight * seq_bonus * (1.0 + 0.15 * strong_ratio)
            cand = (score, len(gain), len(pr["tested"] & capturable_ids) / max(1, len(capturable_ids)), pid)
            if best is None or (cand[0], cand[1], cand[2]) > (best[0], best[1], best[2]):
                best = cand
        if best is None:
            break
        b_pid = best[3]
        gain = (probe_map[b_pid]["positives"] & capturable_ids) - covered
        covered |= gain
        used.add(b_pid)
        picked.append((b_pid, "enrichment_bait", {"newly_covered_count": len(gain)}))
    return picked


def _split_bucket_by_probe(
    bucket: Sequence[str],
    probe_id: str,
    scores: Mapping[Tuple[str, str], float],
    tested_set: Set[str],
    strong_cutoff: float,
) -> Tuple[List[str], List[str], List[str], int]:
    strong_b: List[str] = []
    weak_b: List[str] = []
    neg_b: List[str] = []
    tested_cnt = 0
    for tid in bucket:
        if tid not in tested_set:
            neg_b.append(tid)
            continue
        tested_cnt += 1
        sc = scores.get((tid, probe_id), 0.0)
        if sc >= strong_cutoff:
            strong_b.append(tid)
        elif sc > 0.0:
            weak_b.append(tid)
        else:
            neg_b.append(tid)
    return strong_b, weak_b, neg_b, tested_cnt


def _probe_separation_score(
    buckets: Sequence[Sequence[str]],
    probe_id: str,
    probe_entry: Mapping[str, Any],
    scores: Mapping[Tuple[str, str], float],
    capturable_total: int,
    strong_cutoff: float,
    prefer_sequenced: bool,
) -> Tuple[float, int]:
    """评估探针的 NA 折扣条件拆分能力（同时考察跨样本对拆分与强弱裂解清晰度）。"""
    tested_set = probe_entry["tested"]
    pair_score = 0.0
    sep_pairs = 0
    for b in buckets:
        if len(b) <= 1:
            continue
        sb, wb, nb, tested_cnt = _split_bucket_by_probe(b, probe_id, scores, tested_set, strong_cutoff)
        if tested_cnt < 2:
            continue
        # 缺测折扣：缺测比例越高信息分折损越大，避免把未测当阴性刷高分
        obs_ratio = tested_cnt / len(b)
        pos_cnt = len(sb) + len(wb)
        neg_cnt = max(0, tested_cnt - pos_cnt)
        # 强阳性与阴性之间的硬分隔给最高分；弱阳性内拆给予温和加权
        hard_pairs = pos_cnt * neg_cnt
        intensity_pairs = len(sb) * len(wb) * 0.35
        sep_pairs += hard_pairs
        pair_score += (hard_pairs + intensity_pairs) * (obs_ratio ** 1.5)

    if pair_score <= 0.0:
        return 0.0, 0
    global_cov = len(tested_set) / max(1, capturable_total)
    clarity = 1.0 - min(0.3, probe_entry["ambiguous_cnt"] / max(1, len(tested_set)))
    seq_mul = 1.15 if (prefer_sequenced and probe_entry["is_sequenced"]) else 1.0
    return pair_score * (0.4 + 0.6 * global_cov) * clarity * seq_mul, sep_pairs


def _apply_probe_partition(
    buckets: Sequence[List[str]],
    probe_id: str,
    scores: Mapping[Tuple[str, str], float],
    tested_set: Set[str],
    strong_cutoff: float,
) -> List[List[str]]:
    next_buckets: List[List[str]] = []
    for b in buckets:
        sb, wb, nb, _ = _split_bucket_by_probe(b, probe_id, scores, tested_set, strong_cutoff)
        pos_all = sb + wb
        if pos_all and nb:
            # 先按阳性与阴性主切，内部强弱若都>=2进一步切分
            if len(sb) >= 1 and len(wb) >= 1:
                next_buckets.extend([sb, wb, nb])
            else:
                next_buckets.extend([pos_all, nb])
        else:
            next_buckets.append(list(b))
    return next_buckets


def _pick_discriminating_probes(
    candidate_ids: Sequence[str],
    probe_map: Mapping[str, Dict[str, Any]],
    scores: Mapping[Tuple[str, str], float],
    capturable_ids: Set[str],
    strong_cutoff: float,
    prefer_sequenced: bool,
    initial_selected: Sequence[str],
    limit: int,
) -> List[Tuple[str, str, Dict[str, Any]]]:
    """贪心最大区分度算法挑选代表性指纹鉴别探针。"""
    buckets: List[List[str]] = [sorted(capturable_ids)]
    for pid in initial_selected:
        buckets = _apply_probe_partition(buckets, pid, scores, probe_map[pid]["tested"], strong_cutoff)

    picked: List[Tuple[str, str, Dict[str, Any]]] = []
    used = set(initial_selected)
    while len(picked) < limit:
        best: Optional[Tuple[float, int, str]] = None
        for pid in candidate_ids:
            if pid in used:
                continue
            sc, sep_pairs = _probe_separation_score(
                buckets,
                pid,
                probe_map[pid],
                scores,
                len(capturable_ids),
                strong_cutoff,
                prefer_sequenced,
            )
            if sc <= 0.0:
                continue
            if best is None or (sc, sep_pairs) > (best[0], best[1]):
                best = (sc, sep_pairs, pid)
        if best is None:
            break
        b_pid = best[2]
        buckets = _apply_probe_partition(buckets, b_pid, scores, probe_map[b_pid]["tested"], strong_cutoff)
        used.add(b_pid)
        picked.append(
            (
                b_pid,
                "diagnostic_indicator",
                {"separated_pairs": best[1], "bucket_count_after": len(buckets)},
            )
        )
    return picked


def _pick_orthogonal_confirmers(
    candidate_ids: Sequence[str],
    probe_map: Mapping[str, Dict[str, Any]],
    capturable_ids: Set[str],
    prefer_sequenced: bool,
    already_selected: Sequence[str],
    limit: int,
) -> List[Tuple[str, str, Dict[str, Any]]]:
    """为尚未拥有特异性阳性验证探针的靶标补充正交确认探针（避免单靠某株阴性反推）。"""
    if limit <= 0 or not capturable_ids:
        return []

    total = len(capturable_ids)
    # 广敏诱饵（覆盖 >=85% 靶标）不视为簇特异性验证，计算已被特异性探针正向覆盖的靶标
    confirmed: Set[str] = set()
    for pid in already_selected:
        cov = probe_map[pid]["positives"] & capturable_ids
        if len(cov) < total * 0.85:
            confirmed |= cov

    unconfirmed = capturable_ids - confirmed
    picked: List[Tuple[str, str, Dict[str, Any]]] = []
    used = set(already_selected)
    while unconfirmed and len(picked) < limit:
        best: Optional[Tuple[float, int, str]] = None
        for pid in candidate_ids:
            if pid in used:
                continue
            cov = probe_map[pid]["positives"] & capturable_ids
            gain_unconfirmed = cov & unconfirmed
            if not gain_unconfirmed:
                continue
            # 鼓励特异覆盖未确认靶标（避免再挑泛敏感广谱株），重叠度越低越好
            overlap = len(cov & confirmed)
            specificity = len(gain_unconfirmed) / max(1, len(cov))
            seq_mul = 1.1 if (prefer_sequenced and probe_map[pid]["is_sequenced"]) else 1.0
            sc = (len(gain_unconfirmed) * (0.5 + specificity) - 0.15 * overlap) * seq_mul
            cand = (sc, len(gain_unconfirmed), pid)
            if best is None or (cand[0], cand[1]) > (best[0], best[1]):
                best = cand
        if best is None:
            break
        b_pid = best[2]
        gain = (probe_map[b_pid]["positives"] & capturable_ids) & unconfirmed
        confirmed |= gain
        unconfirmed -= gain
        used.add(b_pid)
        picked.append((b_pid, "orthogonal_confirmation", {"confirmed_targets_count": len(gain)}))
    return picked


def _evaluate_loo_panel(
    probe_ids: Sequence[str],
    capturable_ids: Sequence[str],
    all_target_ids: Sequence[str],
    all_probe_ids: Sequence[str],
    target_map: Mapping[str, Dict[str, Any]],
    scores: Mapping[Tuple[str, str], float],
) -> Dict[str, Any]:
    """仅用挑选出的 probe_ids 实测向量执行 Leave-One-Out 留一法盲测其余全部未测位点。"""
    if not probe_ids or len(capturable_ids) < 2:
        return {"evaluated_targets": 0, "evaluated_cells": 0, "accuracy_pct": 0.0, "precision_pct": 0.0, "recall_pct": 0.0, "f1_pct": 0.0}

    sel_set = set(probe_ids)
    rem_probes = [pid for pid in all_probe_ids if pid not in sel_set]
    if not rem_probes:
        return {"evaluated_targets": len(capturable_ids), "evaluated_cells": 0, "accuracy_pct": 100.0, "precision_pct": 100.0, "recall_pct": 100.0, "f1_pct": 100.0}

    tp = fp = fn = tn = 0
    eval_targets = 0
    for tid in capturable_ids:
        t_tested = target_map[tid]["tested"]
        if len(t_tested & sel_set) == 0:
            continue
        eval_targets += 1
        sims: List[Tuple[float, int, str]] = []
        for tr_id in capturable_ids:
            if tr_id == tid:
                continue
            shared_p = sel_set & t_tested & target_map[tr_id]["tested"]
            if not shared_p:
                continue
            agree = sum(
                1
                for p in shared_p
                if (scores.get((tid, p), 0.0) > 0.0) == (scores.get((tr_id, p), 0.0) > 0.0)
            )
            pos_shared = sum(
                1
                for p in shared_p
                if scores.get((tid, p), 0.0) > 0.0 and scores.get((tr_id, p), 0.0) > 0.0
            )
            sims.append((agree / len(shared_p), pos_shared, tr_id))
        if not sims:
            continue
        sims.sort(key=lambda x: (-x[0], -x[1], _natural_sort_key(x[2])))
        top_neighbors = [tr_id for sim, _, tr_id in sims[:3] if sim >= 0.70] or [sims[0][2]]

        for pid in rem_probes:
            if pid not in t_tested:
                continue
            actual = scores.get((tid, pid), 0.0) > 0.0
            votes = [1 if scores.get((nb, pid), 0.0) > 0.0 else 0 for nb in top_neighbors if pid in target_map[nb]["tested"]]
            if not votes:
                continue
            pred = (sum(votes) / len(votes)) >= 0.5
            if pred and actual:
                tp += 1
            elif pred and not actual:
                fp += 1
            elif not pred and actual:
                fn += 1
            else:
                tn += 1

    total = tp + fp + fn + tn
    acc = (tp + tn) / total if total else 0.0
    prec = tp / (tp + fp) if (tp + fp) else 0.0
    rec = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) else 0.0
    return {
        "evaluated_targets": eval_targets,
        "evaluated_cells": total,
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "accuracy_pct": round(acc * 100.0, 1),
        "precision_pct": round(prec * 100.0, 1),
        "recall_pct": round(rec * 100.0, 1),
        "f1_pct": round(f1 * 100.0, 1),
    }


def _select_probe_sequence(
    clean_mode: str,
    candidate_probes: Sequence[str],
    probe_map: Mapping[str, Dict[str, Any]],
    scores: Mapping[Tuple[str, str], float],
    capturable_set: Set[str],
    target_to_cluster: Mapping[str, str],
    strong_cutoff: float,
    prefer_sequenced: bool,
    locked_clean: Sequence[str],
    target_size: int,
    *,
    redundancy: int,
    allowed_alt_set: Optional[Set[str]],
) -> List[Tuple[str, str, Dict[str, Any]]]:
    """按所选策略依次编排代表株序列，并按需附加防染菌同簇平替备份。"""
    ordered_picks: List[Tuple[str, str, Dict[str, Any]]] = [(pid, "locked_seed", {"locked": True}) for pid in locked_clean]
    selected_ids = [pid for pid, _, _ in ordered_picks]

    if clean_mode == "coverage_bait":
        rem = max(0, target_size - len(ordered_picks))
        ordered_picks.extend(
            _pick_enrichment_baits(
                candidate_probes, probe_map, capturable_set, target_to_cluster, prefer_sequenced, selected_ids, rem
            )
        )
    elif clean_mode == "discriminating_typing":
        rem = max(0, target_size - len(ordered_picks))
        ordered_picks.extend(
            _pick_discriminating_probes(
                candidate_probes, probe_map, scores, capturable_set, strong_cutoff, prefer_sequenced, selected_ids, rem
            )
        )
        if len(ordered_picks) < target_size:
            selected_ids = [pid for pid, _, _ in ordered_picks]
            ordered_picks.extend(
                _pick_orthogonal_confirmers(
                    candidate_probes, probe_map, capturable_set, prefer_sequenced, selected_ids, target_size - len(ordered_picks)
                )
            )
    else:
        bait_quota = min(2 if target_size >= 4 else 1, max(0, target_size - len(ordered_picks)))
        ordered_picks.extend(
            _pick_enrichment_baits(
                candidate_probes, probe_map, capturable_set, target_to_cluster, prefer_sequenced, selected_ids, bait_quota
            )
        )
        selected_ids = [pid for pid, _, _ in ordered_picks]
        disc_quota = max(0, target_size - len(ordered_picks))
        ordered_picks.extend(
            _pick_discriminating_probes(
                candidate_probes, probe_map, scores, capturable_set, strong_cutoff, prefer_sequenced, selected_ids, disc_quota
            )
        )
        if len(ordered_picks) < target_size:
            selected_ids = [pid for pid, _, _ in ordered_picks]
            ordered_picks.extend(
                _pick_orthogonal_confirmers(
                    candidate_probes, probe_map, capturable_set, prefer_sequenced, selected_ids, target_size - len(ordered_picks)
                )
            )
        if len(ordered_picks) < target_size:
            selected_ids = [pid for pid, _, _ in ordered_picks]
            ordered_picks.extend(
                _pick_enrichment_baits(
                    candidate_probes, probe_map, capturable_set, target_to_cluster, prefer_sequenced, selected_ids, target_size - len(ordered_picks)
                )
            )

    final_ids = [pid for pid, _, _ in ordered_picks[:target_size]]
    used_set = set(final_ids)
    if redundancy >= 2 and len(final_ids) < target_size:
        for base_pid in list(final_ids):
            if len(ordered_picks) >= target_size:
                break
            alts = _find_probe_alternatives(base_pid, probe_map, used_set, capturable_set, allowed_ids=allowed_alt_set)
            if alts:
                alt_id = alts[0]["entity_id"]
                used_set.add(alt_id)
                ordered_picks.append((alt_id, "backup_redundancy", {"backup_for": probe_map[base_pid]["name"]}))

    return ordered_picks[:target_size]


def _compute_size_curve(
    probe_ids: Sequence[str],
    probe_map: Mapping[str, Dict[str, Any]],
    capturable_ids: Sequence[str],
    capturable_set: Set[str],
    target_map: Mapping[str, Dict[str, Any]],
    scores: Mapping[Tuple[str, str], float],
) -> List[Dict[str, Any]]:
    """计算关键代表株规模下的覆盖率与留一盲测指标拐点曲线。"""
    n = len(probe_ids)
    if n < 2:
        return []
    checkpoints = sorted({k for k in (2, 3, 4, 5, 6, 8, 10, 12, 15, n) if 1 <= k <= n})
    curve: List[Dict[str, Any]] = []
    all_tids = list(target_map.keys())
    all_pids = list(probe_map.keys())
    for k in checkpoints:
        sub_ids = list(probe_ids[:k])
        sub_cov: Set[str] = set()
        for spid in sub_ids:
            sub_cov |= probe_map[spid]["positives"] & capturable_set
        sub_loo = _evaluate_loo_panel(sub_ids, capturable_ids, all_tids, all_pids, target_map, scores)
        curve.append(
            {
                "panel_size": k,
                "capture_pct": round((len(sub_cov) / len(capturable_set)) * 100.0, 1) if capturable_set else 0.0,
                "accuracy_pct": sub_loo["accuracy_pct"],
                "precision_pct": sub_loo["precision_pct"],
                "recall_pct": sub_loo["recall_pct"],
            }
        )
    return curve


def _pick_recommended_panel_size(
    size_curve: Sequence[Mapping[str, Any]],
    min_required: int,
    fallback_size: int,
) -> Tuple[int, str]:
    """根据覆盖率、留一反推 F1 与点板边际成本自动挑选最优代表株数量。"""
    eligible = [pt for pt in size_curve if int(pt["panel_size"]) >= max(1, min_required)]
    if not eligible:
        sz = max(1, min_required, fallback_size)
        return sz, f"按当前可用样本自动选取 {sz} 株"

    def _f1(pt: Mapping[str, Any]) -> float:
        pr = float(pt.get("precision_pct", 0.0))
        rc = float(pt.get("recall_pct", 0.0))
        return (2.0 * pr * rc / (pr + rc)) if (pr + rc) > 0.0 else 0.0

    def _utility(pt: Mapping[str, Any]) -> Tuple[float, int]:
        score = 0.55 * float(pt.get("capture_pct", 0.0)) + 0.45 * _f1(pt) - 0.9 * int(pt["panel_size"])
        return score, -int(pt["panel_size"])

    best = max(eligible, key=_utility)
    rec_size = int(best["panel_size"])
    reason = f"自动推荐 {rec_size} 株（检出 {best['capture_pct']}%，反推准 {best['accuracy_pct']}%，再增加收益趋平）"
    return rec_size, reason


def design_sentinel_panel(
    store: AssayStoreProtocol,
    *,
    target_role: str = "phage",
    mode: str = "hybrid",
    panel_id: Optional[str] = None,
    host_species: Optional[str] = None,
    max_panel_size: Optional[int] = None,
    min_lysis_score: int = 2,
    min_eop: float = 0.01,
    min_similarity: float = 0.90,
    min_shared_positives: int = 2,
    anchor_only: bool = True,
    redundancy: int = 1,
    prefer_sequenced: bool = False,
    locked_probe_ids: Optional[Sequence[str]] = None,
    compute_loo: bool = True,
) -> Dict[str, Any]:
    """根据配型矩阵设计反向筛选组合（支持自动计算最合适株数或按指定上限挑选）。"""
    clean_role = (target_role or "phage").strip().lower()
    if clean_role not in ALLOWED_TARGET_ROLES:
        raise ValueError(f"不支持的目标视角: {target_role}，仅支持 phage / host")
    clean_mode = (mode or "hybrid").strip().lower()
    if clean_mode not in ALLOWED_DESIGN_MODES:
        raise ValueError(f"不支持的组盘策略: {mode}")

    auto_sized = max_panel_size is None or int(max_panel_size) <= 0
    explicit_size = (
        max(1, min(30, int(max_panel_size)))
        if (max_panel_size is not None and int(max_panel_size) > 0)
        else 15
    )
    all_assays = store.list_assays(panel_id=panel_id, limit=50000)
    cleaned_species, assays = filter_assays_by_host_species(all_assays, host_species)
    db_path = Path(getattr(store, "db_path", "")) if getattr(store, "db_path", None) else Path("")
    records_by_id, records_by_code = _load_records_meta_map(db_path)

    empty_resp: Dict[str, Any] = {
        "panel_id": panel_id,
        "target_role": clean_role,
        "mode": clean_mode,
        "host_species": cleaned_species,
        "anchor_only_applied": False,
        "warnings": [],
        "summary": {
            "selected_count": 0,
            "recommended_panel_size": 0,
            "auto_sized": auto_sized,
            "auto_size_reason": "",
            "capturable_targets_total": 0,
            "covered_targets_count": 0,
            "capture_rate_pct": 0.0,
            "distinct_fingerprint_groups": 0,
            "blind_spot_count": 0,
            "unresponsive_probes_count": 0,
            "anchor_probes_available": 0,
        },
        "panel_probes": [],
        "cluster_barcodes": [],
        "blind_spot_targets": [],
        "unresponsive_probes": [],
        "loo_validation": {"evaluated_targets": 0, "evaluated_cells": 0, "accuracy_pct": 0.0, "precision_pct": 0.0, "recall_pct": 0.0, "f1_pct": 0.0},
        "size_curve": [],
    }
    if not assays:
        return empty_resp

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
    strong_cutoff: float = ctx["strong_cutoff"]

    capturable_ids = sorted(
        [tid for tid, t in target_map.items() if t["positives"]],
        key=lambda tid: _natural_sort_key(target_map[tid]["name"]),
    )
    capturable_set = set(capturable_ids)
    target_to_cluster, clusters_meta = _assign_target_clusters(
        store,
        target_map,
        target_role=clean_role,
        panel_id=panel_id,
        host_species=cleaned_species,
        min_lysis_score=min_lysis_score,
        min_eop=min_eop,
        min_similarity=min_similarity,
        min_shared_positives=min_shared_positives,
    )

    blind_spot_targets = [
        {
            "entity_id": tid,
            "name": target_map[tid]["name"],
            "species": target_map[tid]["species"],
            "tested_count": len(target_map[tid]["tested"]),
        }
        for tid in sorted(target_map.keys(), key=lambda k: _natural_sort_key(target_map[k]["name"]))
        if tid not in capturable_set
    ]

    unresponsive_probes = [
        {
            "entity_id": pid,
            "name": probe_map[pid]["name"],
            "species": probe_map[pid]["species"],
            "tested_count": len(probe_map[pid]["tested"]),
        }
        for pid in sorted(probe_map.keys(), key=lambda k: _natural_sort_key(probe_map[k]["name"]))
        if not (probe_map[pid]["positives"] & capturable_set)
    ]

    active_probes = sorted(
        [pid for pid, pr in probe_map.items() if pr["positives"] & capturable_set],
        key=lambda pid: _natural_sort_key(probe_map[pid]["name"]),
    )
    anchor_probes = [
        pid for pid in active_probes if len(probe_map[pid]["tested"] & capturable_set) >= max(1, int(math.floor(len(capturable_set) * 0.90)))
    ]

    warnings: List[str] = []
    anchor_applied = bool(anchor_only and anchor_probes)
    if anchor_only and not anchor_probes and active_probes:
        warnings.append("当前筛选范围内没有被 >=90% 靶标都测过的共用株，已自动扩大到全量实测株挑选。")
    candidate_probes = anchor_probes if anchor_applied else active_probes

    locked_clean = [pid for pid in (locked_probe_ids or []) if pid in probe_map]
    allowed_alt_set = set(candidate_probes) if anchor_applied else None
    search_limit = min(15, max(len(locked_clean), len(candidate_probes))) if auto_sized else explicit_size
    search_limit = max(1, search_limit)

    ordered_picks = _select_probe_sequence(
        clean_mode,
        candidate_probes,
        probe_map,
        scores,
        capturable_set,
        target_to_cluster,
        strong_cutoff,
        prefer_sequenced,
        locked_clean,
        search_limit,
        redundancy=redundancy,
        allowed_alt_set=allowed_alt_set,
    )

    candidate_ids = [pid for pid, _, _ in ordered_picks]
    full_curve = (
        _compute_size_curve(candidate_ids, probe_map, capturable_ids, capturable_set, target_map, scores)
        if (compute_loo or auto_sized) and len(candidate_ids) >= 2
        else []
    )
    recommended_size, auto_reason = _pick_recommended_panel_size(
        full_curve,
        min_required=max(1, len(locked_clean)),
        fallback_size=len(ordered_picks),
    )

    effective_size = recommended_size if auto_sized else min(explicit_size, len(ordered_picks))
    final_picks = ordered_picks[:effective_size]
    final_probe_ids = [pid for pid, _, _ in final_picks]
    final_probe_set = set(final_probe_ids)

    cum_covered: Set[str] = set()
    cum_buckets: List[List[str]] = [list(capturable_ids)]
    panel_probes_out: List[Dict[str, Any]] = []
    for step_idx, (pid, role_tag, extra_meta) in enumerate(final_picks, start=1):
        pr = probe_map[pid]
        cov_here = pr["positives"] & capturable_set
        new_cov = sorted(cov_here - cum_covered, key=lambda t: _natural_sort_key(target_map[t]["name"]))
        cum_covered |= cov_here
        cum_buckets = _apply_probe_partition(cum_buckets, pid, scores, pr["tested"], strong_cutoff)
        anchor_ratio = round((len(pr["tested"] & capturable_set) / len(capturable_set)) * 100.0, 1) if capturable_set else 0.0
        panel_probes_out.append(
            {
                "step": step_idx,
                "entity_id": pid,
                "name": pr["name"],
                "species": pr["species"],
                "role": role_tag,
                "is_locked": role_tag == "locked_seed",
                "is_sequenced": pr["is_sequenced"],
                "anchor_coverage_pct": anchor_ratio,
                "total_captured_count": len(cov_here),
                "newly_captured_count": len(new_cov),
                "newly_captured_names": [target_map[t]["name"] for t in new_cov[:10]],
                "cumulative_covered_count": len(cum_covered),
                "cumulative_capture_pct": round((len(cum_covered) / len(capturable_set)) * 100.0, 1) if capturable_set else 0.0,
                "cumulative_group_count": len(cum_buckets),
                "backup_alternatives": _find_probe_alternatives(
                    pid, probe_map, final_probe_set, capturable_set, allowed_ids=allowed_alt_set
                ),
                "meta": extra_meta,
            }
        )

    cluster_barcodes: List[Dict[str, Any]] = []
    for cl in clusters_meta:
        m_ids = [tid for tid in cl["member_ids"] if tid in capturable_set]
        if not m_ids:
            continue
        code_cells: List[str] = []
        for pid in final_probe_ids:
            tested_m = [tid for tid in m_ids if pid in target_map[tid]["tested"]]
            if not tested_m:
                code_cells.append("?")
                continue
            pos_ratio = sum(1 for tid in tested_m if scores.get((tid, pid), 0.0) > 0.0) / len(tested_m)
            if pos_ratio >= 0.75:
                mean_sc = sum(scores.get((tid, pid), 0.0) for tid in tested_m) / len(tested_m)
                code_cells.append("++" if mean_sc >= strong_cutoff else "+")
            elif pos_ratio <= 0.25:
                code_cells.append("-")
            else:
                code_cells.append("±")
        cluster_barcodes.append(
            {
                "cluster_id": cl["cluster_id"],
                "label": cl["label"],
                "member_count": len(m_ids),
                "member_names_preview": [target_map[tid]["name"] for tid in m_ids[:5]],
                "barcode": " ".join(code_cells),
                "cells": code_cells,
                "hint": cl["hint"],
            }
        )

    loo_res = (
        _evaluate_loo_panel(final_probe_ids, capturable_ids, list(target_map.keys()), list(probe_map.keys()), target_map, scores)
        if compute_loo
        else {"evaluated_targets": 0, "evaluated_cells": 0, "accuracy_pct": 0.0, "precision_pct": 0.0, "recall_pct": 0.0, "f1_pct": 0.0}
    )

    return {
        "panel_id": panel_id,
        "target_role": clean_role,
        "mode": clean_mode,
        "host_species": cleaned_species,
        "anchor_only_applied": anchor_applied,
        "warnings": warnings,
        "summary": {
            "selected_count": len(panel_probes_out),
            "recommended_panel_size": recommended_size,
            "auto_sized": auto_sized,
            "auto_size_reason": auto_reason,
            "capturable_targets_total": len(capturable_set),
            "covered_targets_count": len(cum_covered),
            "capture_rate_pct": round((len(cum_covered) / len(capturable_set)) * 100.0, 1) if capturable_set else 0.0,
            "distinct_fingerprint_groups": len(cum_buckets),
            "blind_spot_count": len(blind_spot_targets),
            "unresponsive_probes_count": len(unresponsive_probes),
            "anchor_probes_available": len(anchor_probes),
        },
        "panel_probes": panel_probes_out,
        "cluster_barcodes": cluster_barcodes,
        "blind_spot_targets": blind_spot_targets,
        "unresponsive_probes": unresponsive_probes,
        "loo_validation": loo_res,
        "size_curve": full_curve if compute_loo else [],
    }


def _extract_cold_start_features(rec: Mapping[str, Any]) -> Dict[str, Any]:
    meta = rec.get("metadata") or {}
    plate = str(meta.get("selectivePlate1") or "").strip()
    plate_tokens = {tok.strip() for tok in plate.replace("，", "-").replace(",", "-").split("-") if tok.strip()}
    origin = str(meta.get("rawOrigin") or rec.get("source") or "").strip()
    country = str(rec.get("country") or "").strip()
    species = str(rec.get("species") or "").strip() or "未标注"
    return {
        "species": species,
        "plate_raw": plate,
        "plate_tokens": plate_tokens,
        "origin": origin,
        "country": country,
    }


def _gower_distance(feat_a: Mapping[str, Any], feat_b: Mapping[str, Any]) -> float:
    """混合生态/菌落表型 Gower 综合差异度 (0=完全一致, 1=最大差异)。"""
    dists: List[float] = [0.0 if feat_a["species"] == feat_b["species"] else 1.0]

    def _jaccard_dist(sa: Set[str], sb: Set[str]) -> Optional[float]:
        if not sa and not sb:
            return None
        union = sa | sb
        return 1.0 - (len(sa & sb) / len(union)) if union else 0.0

    p_d = _jaccard_dist(feat_a["plate_tokens"], feat_b["plate_tokens"])
    if p_d is not None:
        dists.append(p_d)
    if feat_a["origin"] or feat_b["origin"]:
        dists.append(0.0 if feat_a["origin"] == feat_b["origin"] else 1.0)
    if feat_a["country"] or feat_b["country"]:
        dists.append(0.0 if feat_a["country"] == feat_b["country"] else 0.8)

    return sum(dists) / len(dists) if dists else 0.0


def _matched_phages_for_bacteria(
    item: Mapping[str, Any],
    known_phage_hosts: Mapping[str, Set[str]],
) -> Set[str]:
    meta = item.get("metadata") or {}
    lookup_codes = {
        str(item["sample_code"]).upper(),
        str(item.get("strain") or "").strip().upper(),
        str(meta.get("originalCode") or "").strip().upper(),
    } - {""}
    matched: Set[str] = set()
    for lc in lookup_codes:
        matched |= known_phage_hosts.get(lc, set())
    return matched


def _collect_cold_start_pool(
    records_by_id: Mapping[str, Dict[str, Any]],
    clean_genus: str,
    clean_species: Set[str],
) -> Tuple[List[Dict[str, Any]], Dict[str, Set[str]]]:
    bacteria_pool: List[Dict[str, Any]] = []
    known_phage_hosts: Dict[str, Set[str]] = {}
    genus_tokens = tuple(tok.strip() for tok in clean_genus.split(",") if tok.strip())
    for rec in records_by_id.values():
        if rec["sample_type"] == "Phage":
            meta = rec.get("metadata") or {}
            for key in ("optimalHostCode", "initialHostCode", "hostStrain"):
                code = str(meta.get(key) or "").strip().upper()
                if code:
                    known_phage_hosts.setdefault(code, set()).add(rec["sample_code"])
            if rec.get("host"):
                known_phage_hosts.setdefault(rec["host"].strip().upper(), set()).add(rec["sample_code"])
            continue

        if rec["sample_type"] != "Bacteria":
            continue
        code = rec["sample_code"].upper()
        if genus_tokens and not any(code.startswith(gt) for gt in genus_tokens):
            continue
        if clean_species and rec["species"] not in clean_species:
            continue
        bacteria_pool.append({**rec, "features": _extract_cold_start_features(rec)})

    bacteria_pool.sort(key=lambda r: _natural_sort_key(r["sample_code"]))
    return bacteria_pool, known_phage_hosts


def _cold_start_candidate_score(
    item: Mapping[str, Any],
    selected: Sequence[Tuple[Dict[str, Any], str]],
    covered_species: Set[str],
    covered_sp_plates: Set[Tuple[str, str]],
    covered_sp_origins: Set[Tuple[str, str]],
    covered_countries: Set[str],
    matched_phages: Set[str],
    prefer_sequenced: bool,
) -> Tuple[float, float, bool]:
    feat = item["features"]
    sp = feat["species"]
    min_dist = min((_gower_distance(feat, sel[0]["features"]) for sel in selected), default=1.0)
    bonus = 0.0
    has_new_dim = False
    if sp not in covered_species:
        bonus += 0.60
        has_new_dim = True
    if feat["plate_raw"] and (sp, feat["plate_raw"]) not in covered_sp_plates:
        bonus += 0.35
        has_new_dim = True
    if feat["origin"] and (sp, feat["origin"]) not in covered_sp_origins:
        bonus += 0.30
        has_new_dim = True
    if feat["country"] and feat["country"] not in covered_countries:
        bonus += 0.25
        has_new_dim = True
    if matched_phages:
        bonus += 0.15
    if prefer_sequenced and item["is_sequenced"]:
        bonus += 0.20
    return min_dist + bonus, min_dist, has_new_dim


def _describe_cold_start_pick(
    feat: Mapping[str, Any],
    covered_species: Set[str],
    covered_sp_plates: Set[Tuple[str, str]],
    covered_sp_origins: Set[Tuple[str, str]],
    covered_countries: Set[str],
    matched_phages: Set[str],
) -> str:
    sp = feat["species"]
    parts: List[str] = []
    if sp not in covered_species:
        parts.append(f"物种代表:{sp}")
    if matched_phages:
        parts.append(f"已知扩增宿主({', '.join(sorted(matched_phages)[:3])})")
    if feat["plate_raw"] and (sp, feat["plate_raw"]) not in covered_sp_plates:
        parts.append("新菌落形态")
    if feat["origin"] and (sp, feat["origin"]) not in covered_sp_origins:
        parts.append(f"新来源:{feat['origin']}")
    elif feat["country"] and feat["country"] not in covered_countries:
        parts.append(f"新地区:{feat['country']}")
    return " · ".join(parts) if parts else "表型差异补充代表"


def _select_cold_start_samples(
    bacteria_pool: Sequence[Dict[str, Any]],
    known_phage_hosts: Mapping[str, Set[str]],
    *,
    auto_sized: bool,
    target_limit: int,
    prefer_sequenced: bool,
) -> List[Tuple[Dict[str, Any], str]]:
    """物种优先选种（每物种先选 1 株代表，防同种重复扩增宿主挤占名额）+ Gower 多样性补齐至上限或饱和。"""
    phages_by_id = {item["id"]: _matched_phages_for_bacteria(item, known_phage_hosts) for item in bacteria_pool}
    by_species: Dict[str, List[Dict[str, Any]]] = {}
    for item in bacteria_pool:
        by_species.setdefault(item["features"]["species"], []).append(item)

    selected: List[Tuple[Dict[str, Any], str]] = []
    selected_ids: Set[str] = set()
    covered_species: Set[str] = set()
    covered_sp_plates: Set[Tuple[str, str]] = set()
    covered_sp_origins: Set[Tuple[str, str]] = set()
    covered_countries: Set[str] = set()

    # 第一轮：按候选规模降序为每个物种优先选出 1 株代表（优先关联噬菌体多、已测序、信息完整者）
    species_order = sorted(by_species.keys(), key=lambda sp: (-len(by_species[sp]), sp))
    for sp in species_order:
        if len(selected) >= target_limit:
            break
        best_seed = max(
            by_species[sp],
            key=lambda it: (
                1 if phages_by_id[it["id"]] else 0,
                len(phages_by_id[it["id"]]),
                1 if (prefer_sequenced and it["is_sequenced"]) else 0,
                1 if it["features"]["plate_raw"] else 0,
                1 if it["features"]["country"] else 0,
                1 if it["features"]["origin"] else 0,
            ),
        )
        f_seed = best_seed["features"]
        reason = _describe_cold_start_pick(
            f_seed, covered_species, covered_sp_plates, covered_sp_origins, covered_countries, phages_by_id[best_seed["id"]]
        )
        selected.append((best_seed, reason))
        selected_ids.add(best_seed["id"])
        covered_species.add(sp)
        if f_seed["plate_raw"]:
            covered_sp_plates.add((sp, f_seed["plate_raw"]))
        if f_seed["origin"]:
            covered_sp_origins.add((sp, f_seed["origin"]))
        if f_seed["country"]:
            covered_countries.add(f_seed["country"])

    # 第二轮：按多维 Gower 差异度补充新菌落形态、新生态来源、新地区或更多代表株
    while len(selected) < target_limit and len(selected) < len(bacteria_pool):
        cands = [item for item in bacteria_pool if item["id"] not in selected_ids]
        if not cands:
            break
        scored = [
            (
                _cold_start_candidate_score(
                    item,
                    selected,
                    covered_species,
                    covered_sp_plates,
                    covered_sp_origins,
                    covered_countries,
                    phages_by_id[item["id"]],
                    prefer_sequenced,
                ),
                item,
            )
            for item in cands
        ]
        (best_total, best_dist, has_new_dim), best_item = max(scored, key=lambda pair: pair[0][0])
        _ = best_total
        if auto_sized and not has_new_dim and best_dist < 0.35:
            break
        f_best = best_item["features"]
        sp = f_best["species"]
        reason = _describe_cold_start_pick(
            f_best, covered_species, covered_sp_plates, covered_sp_origins, covered_countries, phages_by_id[best_item["id"]]
        )
        selected.append((best_item, reason))
        selected_ids.add(best_item["id"])
        covered_species.add(sp)
        if f_best["plate_raw"]:
            covered_sp_plates.add((sp, f_best["plate_raw"]))
        if f_best["origin"]:
            covered_sp_origins.add((sp, f_best["origin"]))
        if f_best["country"]:
            covered_countries.add(f_best["country"])

    return selected


def design_cold_start_panel(
    store: AssayStoreProtocol,
    *,
    genus_filter: Optional[str] = None,
    species_filter: Optional[Sequence[str]] = None,
    max_panel_size: Optional[int] = None,
    prefer_sequenced: bool = False,
) -> Dict[str, Any]:
    """面向尚无配型测定或新增菌群的初筛代表盘（物种优先去重 + 多维差异自动推荐最合适株数）。"""
    db_path = Path(getattr(store, "db_path", "")) if getattr(store, "db_path", None) else Path("")
    records_by_id, _ = _load_records_meta_map(db_path)

    clean_genus = (genus_filter or "").strip().upper()
    clean_species = {s.strip() for s in (species_filter or []) if s and s.strip()}
    auto_sized = max_panel_size is None or int(max_panel_size) <= 0
    bacteria_pool, known_phage_hosts = _collect_cold_start_pool(records_by_id, clean_genus, clean_species)

    if not bacteria_pool:
        return {
            "genus_filter": clean_genus or None,
            "total_candidates": 0,
            "recommended_panel_size": 0,
            "auto_sized": auto_sized,
            "auto_size_reason": "",
            "selected_samples": [],
            "coverage_summary": {"species_covered": 0, "total_species": 0, "plate_morphs_covered": 0, "regions_covered": 0, "known_host_anchors_used": 0},
        }

    all_species = {b["features"]["species"] for b in bacteria_pool}
    auto_cap = min(20, max(len(all_species), min(len(bacteria_pool), max(6, len(all_species) + 4))))
    target_limit = (
        max(1, min(40, int(max_panel_size)))
        if (max_panel_size is not None and int(max_panel_size) > 0)
        else auto_cap
    )

    selected = _select_cold_start_samples(
        bacteria_pool,
        known_phage_hosts,
        auto_sized=auto_sized,
        target_limit=target_limit,
        prefer_sequenced=prefer_sequenced,
    )
    auto_selected = (
        selected
        if auto_sized
        else _select_cold_start_samples(
            bacteria_pool,
            known_phage_hosts,
            auto_sized=True,
            target_limit=auto_cap,
            prefer_sequenced=prefer_sequenced,
        )
    )
    recommended_size = len(auto_selected)

    out_samples = [
        {
            "entity_id": item["id"],
            "sample_code": item["sample_code"],
            "name": item["name"],
            "species": item["species"],
            "source": item["features"]["origin"],
            "country": item["country"],
            "selective_plate": item["features"]["plate_raw"],
            "commercial_lysis": "",
            "is_sequenced": item["is_sequenced"],
            "selection_reason": reason,
        }
        for item, reason in selected
    ]

    covered_species = {s["species"] or "未标注" for s in out_samples}
    covered_plates = {s["selective_plate"] for s in out_samples if s["selective_plate"]}
    all_regions = {s["country"] for s in out_samples if s["country"]}
    reason_text = f"自动推荐 {recommended_size} 株（已覆盖 {len(covered_species)}/{len(all_species)} 个物种、{len(all_regions)} 个地区与主要表型差异）"

    return {
        "genus_filter": clean_genus or None,
        "total_candidates": len(bacteria_pool),
        "recommended_panel_size": recommended_size,
        "auto_sized": auto_sized,
        "auto_size_reason": reason_text,
        "selected_samples": out_samples,
        "coverage_summary": {
            "species_covered": len(covered_species),
            "total_species": len(all_species),
            "plate_morphs_covered": len(covered_plates),
            "regions_covered": len(all_regions),
            "known_host_anchors_used": sum(1 for _, r in selected if "已知扩增宿主" in r),
        },
    }


def infer_target_from_panel_readings(store: AssayStoreProtocol, **kwargs: Any) -> Dict[str, Any]:
    """透传调用 infection_predictor.infer_target_from_panel_readings，保持统一服务入口。"""
    from .infection_predictor import infer_target_from_panel_readings as _impl

    return _impl(store, **kwargs)


def predict_matrix_gap_candidates(store: AssayStoreProtocol, **kwargs: Any) -> Dict[str, Any]:
    """透传调用 infection_predictor.predict_matrix_gap_candidates，保持统一服务入口。"""
    from .infection_predictor import predict_matrix_gap_candidates as _impl

    return _impl(store, **kwargs)

