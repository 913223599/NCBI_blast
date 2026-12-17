# -*- coding: utf-8 -*-
"""自定义噬菌体/宿主组合覆盖率测算与免调参侵染预测单元测试。"""
from __future__ import annotations

from pathlib import Path

import pytest

from src.backend.services.biobank.infection_predictor import predict_matrix_gap_candidates
from src.backend.services.biobank.matching_analytics import evaluate_custom_cocktail_coverage
from src.backend.services.biobank.matching_store import MatchingStore


def _seed_cocktail_store(tmp_path: Path) -> MatchingStore:
    store = MatchingStore(tmp_path / "strain.db")
    # 3 株噬菌体 × 5 株宿主：
    # - H1 (溶藻弧菌): P1(4), P2(3), P3(0) -> 被 P1+P2 双重覆盖
    # - H2 (溶藻弧菌): P1(4), P2(0), P3(0) -> 仅 P1 独家覆盖
    # - H3 (副溶血弧菌): P1(0), P2(3), P3(0) -> 仅 P2 独家覆盖
    # - H4 (副溶血弧菌): P1(0), P2(0), P3(0) -> 实测全阴（漏网难治菌）
    # - H5 (沙门氏菌): P3(4)；对 P1/P2 均未测定 -> 选 P1+P2 测 H1..H5 时属于未测空白
    rows = [
        {"phage_sample_id": "p1", "phage_name": "HJPV0001", "host_name": "HJBV0001", "host_species": "溶藻弧菌", "lysis_score": 4, "spot_grade": "+++"},
        {"phage_sample_id": "p2", "phage_name": "HJPV0002", "host_name": "HJBV0001", "host_species": "溶藻弧菌", "lysis_score": 3, "spot_grade": "++"},
        {"phage_sample_id": "p3", "phage_name": "HJPV0003", "host_name": "HJBV0001", "host_species": "溶藻弧菌", "lysis_score": 0, "spot_grade": "-"},
        {"phage_sample_id": "p1", "phage_name": "HJPV0001", "host_name": "HJBV0002", "host_species": "溶藻弧菌", "lysis_score": 4, "spot_grade": "+++"},
        {"phage_sample_id": "p2", "phage_name": "HJPV0002", "host_name": "HJBV0002", "host_species": "溶藻弧菌", "lysis_score": 0, "spot_grade": "-"},
        {"phage_sample_id": "p3", "phage_name": "HJPV0003", "host_name": "HJBV0002", "host_species": "溶藻弧菌", "lysis_score": 0, "spot_grade": "-"},
        {"phage_sample_id": "p1", "phage_name": "HJPV0001", "host_name": "HJBV0003", "host_species": "副溶血弧菌", "lysis_score": 0, "spot_grade": "-"},
        {"phage_sample_id": "p2", "phage_name": "HJPV0002", "host_name": "HJBV0003", "host_species": "副溶血弧菌", "lysis_score": 3, "spot_grade": "++"},
        {"phage_sample_id": "p3", "phage_name": "HJPV0003", "host_name": "HJBV0003", "host_species": "副溶血弧菌", "lysis_score": 0, "spot_grade": "-"},
        {"phage_sample_id": "p1", "phage_name": "HJPV0001", "host_name": "HJBV0004", "host_species": "副溶血弧菌", "lysis_score": 0, "spot_grade": "-"},
        {"phage_sample_id": "p2", "phage_name": "HJPV0002", "host_name": "HJBV0004", "host_species": "副溶血弧菌", "lysis_score": 0, "spot_grade": "-"},
        {"phage_sample_id": "p3", "phage_name": "HJPV0003", "host_name": "HJBV0004", "host_species": "副溶血弧菌", "lysis_score": 0, "spot_grade": "-"},
        {"phage_sample_id": "p3", "phage_name": "HJPV0003", "host_name": "SMBS0001", "host_species": "沙门氏菌", "lysis_score": 4, "spot_grade": "+++"},
    ]
    store.upsert_assays_batch(rows)
    return store


@pytest.mark.offline
def test_evaluate_custom_cocktail_coverage_counts_overlap_unique_and_untested(tmp_path: Path) -> None:
    store = _seed_cocktail_store(tmp_path)

    # 选 P1 + P2 测算全部 5 株目标宿主
    res = evaluate_custom_cocktail_coverage(
        store,
        phage_ids=["p1", "p2"],
        host_names=None,
        min_lysis_score=2,
        min_eop=0.01,
    )
    summary = res["summary"]
    assert summary["selected_phages_count"] == 2
    assert summary["target_hosts_count"] == 5
    assert summary["tested_hosts_count"] == 4
    assert summary["covered_hosts_count"] == 3
    assert summary["coverage_pct"] == 60.0
    assert summary["tested_coverage_pct"] == 75.0
    assert summary["multi_hit_hosts_count"] == 1
    assert summary["multi_hit_pct"] == 20.0
    assert summary["refractory_hosts_count"] == 1
    assert summary["untested_hosts_count"] == 1

    # 核对每株噬菌体的独家贡献
    by_phage = {p["phage_sample_id"]: p for p in res["phage_contributions"]}
    assert by_phage["p1"]["covered_hosts_count"] == 2
    assert by_phage["p1"]["unique_hosts"] == ["HJBV0002"]
    assert by_phage["p2"]["covered_hosts_count"] == 2
    assert by_phage["p2"]["unique_hosts"] == ["HJBV0003"]

    # 核对宿主逐株分类
    by_host = {h["host_name"]: h for h in res["host_details"]}
    assert by_host["HJBV0001"]["status"] == "covered_multi"
    assert by_host["HJBV0002"]["status"] == "covered_single"
    assert by_host["HJBV0004"]["status"] == "refractory_tested"
    assert by_host["SMBS0001"]["status"] == "untested"

    # 未测配对列表应精准包含 (p1, SMBS0001) 和 (p2, SMBS0001)
    assert len(res["untested_pairs"]) == 2

    # 手动限定仅测算指定的 3 株目标宿主 (H1, H2, H3) -> 应达到 100% 覆盖
    subset = evaluate_custom_cocktail_coverage(
        store,
        phage_ids=["p1", "p2"],
        host_names=["HJBV0001", "HJBV0002", "HJBV0003"],
        min_lysis_score=2,
        min_eop=0.01,
    )
    assert subset["summary"]["target_hosts_count"] == 3
    assert subset["summary"]["covered_hosts_count"] == 3
    assert subset["summary"]["coverage_pct"] == 100.0
    assert subset["summary"]["untested_hosts_count"] == 0


@pytest.mark.offline
def test_auto_gap_prediction_reports_probabilities_without_manual_tuning(tmp_path: Path) -> None:
    store = MatchingStore(tmp_path / "auto_gap.db")
    # 仅 1 株中等相似 (约 65%~75%) 参考噬菌体支持，免调参默认口径应自动算出并标出合理概率（不被 80% / 2株 门槛吞掉）
    rows = []
    # P_REF 与 P_QUERY 在 H1~H6 共同测试：H1/H2/H3 共阳(4)，H4 反向(4 vs 0)，H5/H6 共阴(0)
    for idx, (r_sc, q_sc) in enumerate([(4, 4), (4, 4), (4, 4), (4, 0), (0, 0), (0, 0)], start=1):
        rows.append({"phage_sample_id": "p_ref", "phage_name": "HJPV0010", "host_name": f"HJBV000{idx}", "host_species": "溶藻弧菌", "lysis_score": r_sc})
        rows.append({"phage_sample_id": "p_qry", "phage_name": "HJPV0011", "host_name": f"HJBV000{idx}", "host_species": "溶藻弧菌", "lysis_score": q_sc})
    # 未测位点：P_REF 裂解 H7(4)，P_QUERY 未测 H7
    rows.append({"phage_sample_id": "p_ref", "phage_name": "HJPV0010", "host_name": "HJBV0007", "host_species": "溶藻弧菌", "lysis_score": 4})
    store.upsert_assays_batch(rows)

    # 零传参调用默认自动模式
    res = predict_matrix_gap_candidates(store)
    found = next(
        (c for c in res["candidates"] if c["phage_sample_id"] == "p_qry" and c["host_name"] == "HJBV0007"),
        None,
    )
    assert found is not None
    assert 0.25 <= found["predicted_probability"] <= 0.98
