# -*- coding: utf-8 -*-
"""
菌毒种库配型谱湿实验表型相似度与受体一致性推测单元测试。
"""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient


def _seed_similarity_store(db_path: Path):
    from src.backend.services.biobank.matching_store import MatchingStore

    store = MatchingStore(db_path=db_path)
    # 噬菌体 P1/P2/P3 裂解几乎完全一致（H1..H4 全强裂解，H5..H6 阴性 -> 相似度 100%）
    # 噬菌体 P4 裂解 H1..H3（与 P1..P3 谱重合 3/4 = 0.75，综合 ~0.85 -> 90% 阈值下独立，75% 下归组）
    # 噬菌体 P_ZERO 全阴，P_ONE 仅裂解 H1（共阳 < 2），均不应入组
    patterns = {
        "p1": [4, 4, 3, 4, 0, 0],
        "p2": [4, 4, 3, 4, 0, 0],
        "p3": [4, 3, 3, 4, 0, 0],
        "p4": [4, 4, 3, 0, 0, 0],
        "p_zero": [0, 0, 0, 0, 0, 0],
        "p_one": [4, 0, 0, 0, 0, 0],
    }
    host_species = [
        "溶藻弧菌",
        "溶藻弧菌",
        "溶藻弧菌",
        "副溶血弧菌",  # H4 为跨物种宿主，与 H1..H3 共享 P1..P3 敏感谱
        "溶藻弧菌",
        "溶藻弧菌",
    ]
    rows = []
    for pid, vals in patterns.items():
        for idx, score in enumerate(vals):
            rows.append(
                {
                    "phage_sample_id": pid,
                    "phage_name": pid.upper(),
                    "host_strain_id": f"h_{idx + 1}",
                    "host_name": f"HJBV000{idx + 1}",
                    "host_species": host_species[idx],
                    "lysis_score": score,
                }
            )
    store.upsert_assays_batch(rows)
    return store


def test_phage_phenotype_similarity_default_90_and_adjustable_threshold(tmp_path: Path) -> None:
    from src.backend.services.biobank.matching_similarity import compute_phenotype_similarity

    store = _seed_similarity_store(tmp_path / "strain.db")

    # 默认阈值 0.90：P1/P2/P3 聚成 1 组，P4 不在组内，P_ZERO/P_ONE 被过滤
    res_90 = compute_phenotype_similarity(store, entity_type="phage")
    assert res_90["min_similarity"] == 0.9
    assert res_90["excluded_low_positive_count"] == 2
    assert len(res_90["clusters"]) == 1
    cluster_members = {m["id"] for m in res_90["clusters"][0]["members"]}
    assert cluster_members == {"p1", "p2", "p3"}
    assert set(res_90["clusters"][0]["core_shared_targets"]) == {
        "HJBV0001",
        "HJBV0002",
        "HJBV0003",
        "HJBV0004",
    }
    assert "尾丝" in res_90["clusters"][0]["hint"]

    # 调低阈值至 0.75：P4（与 P1..P3 综合相似 ~78.9%）并入同组
    res_75 = compute_phenotype_similarity(store, entity_type="phage", min_similarity=0.75)
    assert len(res_75["clusters"]) == 1
    assert {m["id"] for m in res_75["clusters"][0]["members"]} == {"p1", "p2", "p3", "p4"}


def test_host_phenotype_similarity_detects_shared_and_cross_species_receptors(tmp_path: Path) -> None:
    from src.backend.services.biobank.matching_similarity import compute_phenotype_similarity

    store = _seed_similarity_store(tmp_path / "strain.db")
    res = compute_phenotype_similarity(store, entity_type="host", min_similarity=0.90)

    # H2/H3（溶藻弧菌）均只被 P1..P4 一致裂解，90% 阈值下精准成组；H5/H6 全阴被排除
    assert res["excluded_low_positive_count"] == 2
    assert len(res["clusters"]) >= 1
    first_cluster = res["clusters"][0]
    member_names = {m["name"] for m in first_cluster["members"]}
    assert {"HJBV0002", "HJBV0003"}.issubset(member_names)
    assert "受体" in first_cluster["hint"]

    # 放宽至 0.75 时，H1 与跨物种宿主 HJBV0004（副溶血弧菌）均产生相似对并标注跨种
    res_75 = compute_phenotype_similarity(store, entity_type="host", min_similarity=0.75)
    cross_pairs = [p for p in res_75["pairs"] if p["cross_species"]]
    assert len(cross_pairs) >= 1


def test_similarity_upgma_prevents_chaining_false_cluster(tmp_path: Path) -> None:
    """UPGMA 按平均距离切树应防止链式串联把低相似首尾并入同簇。"""
    from src.backend.services.biobank.matching_similarity import compute_phenotype_similarity
    from src.backend.services.biobank.matching_store import MatchingStore

    store = MatchingStore(db_path=tmp_path / "chain.db")
    # 10 株宿主：A 裂解 0..4, B 裂解 1..5, C 裂解 2..6, D 裂解 3..7
    # 相邻 Jaccard=4/6=0.67, 首尾 A 与 D 仅重叠 {3,4} Jaccard=2/8=0.25
    # 在阈值 0.65 下，若用连通分量会把 A,B,C,D 全并成 1 组；UPGMA 切树不应把 A 与 D 并成同组
    rows = []
    for name, start in [("A", 0), ("B", 1), ("C", 2), ("D", 3)]:
        for h in range(10):
            rows.append(
                {
                    "phage_sample_id": f"p_{name}",
                    "phage_name": f"PH_{name}",
                    "host_name": f"H{h:02d}",
                    "host_species": "溶藻弧菌",
                    "lysis_score": 4 if start <= h < start + 5 else 0,
                }
            )
    store.upsert_assays_batch(rows)
    res = compute_phenotype_similarity(store, entity_type="phage", min_similarity=0.65)
    for cluster in res["clusters"]:
        ids = {m["id"] for m in cluster["members"]}
        assert not ({"p_A", "p_D"}.issubset(ids))


def test_similarity_api_route(tmp_path: Path, monkeypatch) -> None:
    from src.backend.routes import biobank_matching

    store = _seed_similarity_store(tmp_path / "api.db")
    monkeypatch.setattr(biobank_matching, "get_matching_store", lambda: store)

    app = FastAPI()
    app.include_router(biobank_matching.router)
    client = TestClient(app)

    resp = client.get("/api/biobank/matching/similarity", params={"entity_type": "phage", "min_similarity": 0.9})
    assert resp.status_code == 200
    body = resp.json()
    assert body["entity_type"] == "phage"
    assert len(body["clusters"]) == 1

    bad = client.get("/api/biobank/matching/similarity", params={"entity_type": "invalid"})
    assert bad.status_code == 400


def test_similarity_uses_latest_batch_consensus_and_penalizes_intensity_scale_gap(tmp_path: Path) -> None:
    """跨批复测须以最新批次共识为准，且弱斑 [2,2,2] 与强斑 [4,4,4] 不得误判为 100% 强度一致。"""
    from src.backend.services.biobank.matching_similarity import compute_phenotype_similarity
    from src.backend.services.biobank.matching_store import MatchingStore

    store = MatchingStore(db_path=tmp_path / "scale.db")
    rows = []
    # P_STRONG 对 H1..H3 全 4 分；P_WEAK 对 H1..H3 全 2 分；
    # P_OLD_OVERRIDE 在旧日期为 0 分，在最新日期复测为 4 分（应按最新批次共识与 P_STRONG 达 100%）
    for idx in range(1, 4):
        h_name = f"HJBV000{idx}"
        rows.extend(
            [
                {"phage_sample_id": "p_strong", "phage_name": "P_STRONG", "host_name": h_name, "host_species": "溶藻弧菌", "lysis_score": 4, "assay_date": "2026-12-10"},
                {"phage_sample_id": "p_weak", "phage_name": "P_WEAK", "host_name": h_name, "host_species": "溶藻弧菌", "lysis_score": 2, "assay_date": "2026-12-10"},
                {"phage_sample_id": "p_retest", "phage_name": "P_RETEST", "host_name": h_name, "host_species": "溶藻弧菌", "lysis_score": 0, "assay_date": "2026-11-01"},
                {"phage_sample_id": "p_retest", "phage_name": "P_RETEST", "host_name": h_name, "host_species": "溶藻弧菌", "lysis_score": 4, "assay_date": "2026-12-15"},
            ]
        )
    store.upsert_assays_batch(rows)

    res = compute_phenotype_similarity(store, entity_type="phage", min_lysis_score=2, min_similarity=0.50)
    pair_by_ids = {
        frozenset((p["entity_a_id"], p["entity_b_id"])): p
        for p in res["pairs"]
    }
    p_strong_retest = pair_by_ids[frozenset(("p_strong", "p_retest"))]
    assert p_strong_retest["similarity_pct"] == 100.0

    p_strong_weak = pair_by_ids[frozenset(("p_strong", "p_weak"))]
    # 谱重合 100%，但裂解等级 2 vs 4 差距显著，强度一致率不得为 100%
    assert p_strong_weak["jaccard_pct"] == 100.0
    assert p_strong_weak["cosine_pct"] < 85.0
    assert p_strong_weak["similarity_pct"] < 95.0
