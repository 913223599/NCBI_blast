# -*- coding: utf-8 -*-
"""
反向筛选代表组合（矩阵双模/冷启动）、少孔指纹实时推断、跨批空白格预测与任务关联嗅探 TDD 测试。
"""
from __future__ import annotations

import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

project_root = Path(__file__).resolve().parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

pytestmark = pytest.mark.offline


def _seed_sparse_two_batch_matrix(db_path: Path):
    """构造贴近真实实验的两批交叠配型库：
    - 6 个噬菌体（P1~P3 老批、P4~P6 新批），属两个截然不同的尾丝功能簇（ClusterA: P1,P2,P4; ClusterB: P3,P5,P6）
    - 4 株共享骨干宿主（H_A1, H_A2 区分/覆盖两簇；H_ANCHOR_ALL 全阳诱饵；H_WEAK 弱阳噪声）
    - 2 株仅老批测过宿主（H_OLD_ONLY_A 只对 ClusterA 强阳；H_OLD_REFRAC 老难治全阴）
    - 1 株仅新批测过宿主（H_NEW_ONLY_B 只对 ClusterB 强阳）
    - 1 株始终全阴性难治宿主（H_REFRACTORY）
    """
    from src.backend.services.biobank.matching_store import MatchingStore

    store = MatchingStore(db_path=db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        for sid, scode, sp, stype, meta in [
            ("h_anchor_all", "HJBV0001", "溶藻弧菌", "Bacteria", {"isSequenced": "是"}),
            ("h_a1", "HJBV0002", "溶藻弧菌", "Bacteria", {"isSequenced": "是"}),
            ("h_a2", "HJBV0003", "溶藻弧菌", "Bacteria", {"isSequenced": "否"}),
            ("h_b1_alt", "HJBV0004", "溶藻弧菌", "Bacteria", {}),
            ("h_old_only_a", "HJBV0010", "溶藻弧菌", "Bacteria", {}),
            ("h_new_only_b", "HJBV0020", "副溶血弧菌", "Bacteria", {}),
            ("h_refrac", "HJBV0099", "欧文斯弧菌", "Bacteria", {}),
            ("p1", "HJPV0001", "弧菌噬菌体", "Phage", {}),
            ("p2", "HJPV0002", "弧菌噬菌体", "Phage", {}),
            ("p3", "HJPV0003", "弧菌噬菌体", "Phage", {}),
            ("p4", "HJPV0004", "弧菌噬菌体", "Phage", {"isSequenced": "否"}),
            ("p5", "HJPV0005", "弧菌噬菌体", "Phage", {}),
            ("p6", "HJPV0006", "弧菌噬菌体", "Phage", {}),
        ]:
            conn.execute(
                """
                INSERT INTO records (id, name, sample_code, species, strain, sample_type, metadata, added_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, '2026-12-17T00:00:00')
                """,
                (sid, scode, scode, sp, scode, stype, json.dumps(meta, ensure_ascii=False)),
            )
        conn.commit()

    assays = []

    def add_row(pid: str, pname: str, host_scores: dict[str, tuple[str, str, int]]) -> None:
        for hid, (hname, sp, sc) in host_scores.items():
            assays.append(
                {
                    "phage_sample_id": pid,
                    "phage_name": pname,
                    "host_strain_id": hid,
                    "host_name": hname,
                    "host_species": sp,
                    "lysis_score": sc,
                }
            )

    # Cluster A: P1, P2(老), P4(新) -> 强阳在 H_ANCHOR_ALL, H_A1; 阴性在 H_A2, H_B1_ALT; 老株也在 H_OLD_ONLY_A 强阳
    # Cluster B: P3(老), P5(新), P6(新) -> 强阳在 H_ANCHOR_ALL, H_A2, H_B1_ALT; 阴性在 H_A1
    for pid, pname in [("p1", "HJPV0001"), ("p2", "HJPV0002")]:
        add_row(
            pid,
            pname,
            {
                "h_anchor_all": ("HJBV0001", "溶藻弧菌", 4),
                "h_a1": ("HJBV0002", "溶藻弧菌", 4),
                "h_a2": ("HJBV0003", "溶藻弧菌", 0),
                "h_b1_alt": ("HJBV0004", "溶藻弧菌", 0),
                "h_old_only_a": ("HJBV0010", "溶藻弧菌", 4),
                "h_refrac": ("HJBV0099", "欧文斯弧菌", 0),
            },
        )

    add_row(
        "p3",
        "HJPV0003",
        {
            "h_anchor_all": ("HJBV0001", "溶藻弧菌", 4),
            "h_a1": ("HJBV0002", "溶藻弧菌", 0),
            "h_a2": ("HJBV0003", "溶藻弧菌", 4),
            "h_b1_alt": ("HJBV0004", "溶藻弧菌", 4),
            "h_old_only_a": ("HJBV0010", "溶藻弧菌", 0),
            "h_refrac": ("HJBV0099", "欧文斯弧菌", 0),
        },
    )

    add_row(
        "p4",
        "HJPV0004",
        {
            "h_anchor_all": ("HJBV0001", "溶藻弧菌", 4),
            "h_a1": ("HJBV0002", "溶藻弧菌", 4),
            "h_a2": ("HJBV0003", "溶藻弧菌", 0),
            "h_b1_alt": ("HJBV0004", "溶藻弧菌", 0),
            "h_new_only_b": ("HJBV0020", "副溶血弧菌", 0),
            "h_refrac": ("HJBV0099", "欧文斯弧菌", 0),
        },
    )

    for pid, pname in [("p5", "HJPV0005"), ("p6", "HJPV0006")]:
        add_row(
            pid,
            pname,
            {
                "h_anchor_all": ("HJBV0001", "溶藻弧菌", 4),
                "h_a1": ("HJBV0002", "溶藻弧菌", 0),
                "h_a2": ("HJBV0003", "溶藻弧菌", 4),
                "h_b1_alt": ("HJBV0004", "溶藻弧菌", 4),
                "h_new_only_b": ("HJBV0020", "副溶血弧菌", 4),
                "h_refrac": ("HJBV0099", "欧文斯弧菌", 0),
            },
        )

    store.upsert_assays_batch(assays)
    return store


def test_sentinel_panel_anchor_awareness_loo_and_blind_spots(tmp_path: Path) -> None:
    from src.backend.services.biobank.sentinel_panel_designer import design_sentinel_panel

    store = _seed_sparse_two_batch_matrix(tmp_path / "strain.db")
    res = design_sentinel_panel(
        store,
        target_role="phage",
        mode="hybrid",
        max_panel_size=4,
        anchor_only=True,
        redundancy=2,
        compute_loo=True,
    )

    probe_ids = [p["entity_id"] for p in res["panel_probes"]]
    # 必须避开只在局部批次测过的 h_old_only_a / h_new_only_b 和全阴难治 h_refrac
    assert "h_old_only_a" not in probe_ids
    assert "h_new_only_b" not in probe_ids
    assert "h_refrac" not in probe_ids

    # 必须纳入能区分 ClusterA 与 ClusterB 的跨批骨干探针（如 h_a1, h_a2/h_b1_alt 或 h_anchor_all）
    assert "h_a1" in probe_ids
    assert "h_a2" in probe_ids or "h_b1_alt" in probe_ids

    # 全阴难治菌株须在盲区/无响应宿主清单中显式揭示
    unresp_ids = [b["entity_id"] for b in res["unresponsive_probes"]]
    assert "h_refrac" in unresp_ids

    # 在线 LOO 验证必须输出有效区间数字且准确度极高
    loo = res["loo_validation"]
    assert loo["evaluated_targets"] >= 4
    assert loo["accuracy_pct"] >= 85.0
    assert len(res["size_curve"]) >= 1
    assert len(res["cluster_barcodes"]) >= 2

    # 反向视角（挑代表噬菌体 -> 筛分宿主）
    host_res = design_sentinel_panel(
        store,
        target_role="host",
        mode="hybrid",
        max_panel_size=3,
        anchor_only=False,
        compute_loo=True,
    )
    assert len(host_res["panel_probes"]) >= 2
    assert host_res["summary"]["capturable_targets_total"] >= 4
    assert "h_refrac" in [b["entity_id"] for b in host_res["blind_spot_targets"]]


def test_sentinel_locked_probes_and_infer_from_readings(tmp_path: Path) -> None:
    from src.backend.services.biobank.sentinel_panel_designer import (
        design_sentinel_panel,
        infer_target_from_panel_readings,
    )

    store = _seed_sparse_two_batch_matrix(tmp_path / "strain.db")
    res = design_sentinel_panel(
        store,
        target_role="phage",
        mode="discriminating_typing",
        max_panel_size=3,
        locked_probe_ids=["h_anchor_all"],
        compute_loo=False,
    )
    assert res["panel_probes"][0]["entity_id"] == "h_anchor_all"
    assert res["panel_probes"][0]["is_locked"] is True

    # 模拟一株全新未知噬菌体仅测了骨干探针：h_anchor_all(4), h_a1(4), h_a2(0) -> 应归入 ClusterA 并预测对 h_old_only_a 阳性
    inferred = infer_target_from_panel_readings(
        store,
        target_role="phage",
        probe_readings={"h_anchor_all": 4, "h_a1": 4, "h_a2": 0},
    )
    assert len(inferred["matched_neighbors"]) >= 1
    top_names = [m["target_name"] for m in inferred["matched_neighbors"][:3]]
    assert any(name in top_names for name in ("HJPV0001", "HJPV0002", "HJPV0004"))

    pred_by_host = {p["target_name"]: p for p in inferred["predicted_targets"]}
    assert pred_by_host["HJBV0010"]["predicted_positive"] is True
    assert pred_by_host["HJBV0010"]["predicted_probability"] >= 0.70
    assert pred_by_host["HJBV0004"]["predicted_positive"] is False


def test_predict_matrix_gap_candidates_cross_batch(tmp_path: Path) -> None:
    from src.backend.services.biobank.sentinel_panel_designer import predict_matrix_gap_candidates

    store = _seed_sparse_two_batch_matrix(tmp_path / "strain.db")
    gaps = predict_matrix_gap_candidates(store, min_similarity=0.75, min_support_neighbors=2)
    items = gaps["candidates"]
    # 新噬菌体 p4 属于 ClusterA，应精准预测其对未测过的老宿主 HJBV0010 (h_old_only_a) 高潜阳性！
    hit = next((it for it in items if it["phage_sample_id"] == "p4" and it["host_name"] == "HJBV0010"), None)
    assert hit is not None
    assert hit["predicted_positive"] is True
    assert hit["supporting_positives"] >= 2
    assert len(hit["evidence"]) >= 1
    # 贝叶斯平滑后仅 2 株邻居支持不应虚高卡死在 0.99，且证据中不得含商业制剂噪音
    assert hit["predicted_probability"] < 0.95
    assert all("商业制剂" not in ev for ev in hit["evidence"])

    # min_similarity=1.0 应允许合法传入，且 min_lysis_score 提高时候选数保持单调不增
    gaps_100 = predict_matrix_gap_candidates(store, min_similarity=1.0, min_support_neighbors=2)
    assert gaps_100["predicted_positive_count"] <= gaps["predicted_positive_count"]
    gaps_m3 = predict_matrix_gap_candidates(store, min_lysis_score=3, min_similarity=0.75, min_support_neighbors=2)
    gaps_m4 = predict_matrix_gap_candidates(store, min_lysis_score=4, min_similarity=0.75, min_support_neighbors=2)
    gaps_m5 = predict_matrix_gap_candidates(store, min_lysis_score=5, min_similarity=0.75, min_support_neighbors=2)
    assert gaps_m5["predicted_positive_count"] <= gaps_m4["predicted_positive_count"] <= gaps_m3["predicted_positive_count"] <= gaps["predicted_positive_count"]


def test_cold_start_panel_selection_on_unassayed_genus(tmp_path: Path) -> None:
    from src.backend.services.biobank.matching_store import MatchingStore
    from src.backend.services.biobank.sentinel_panel_designer import design_cold_start_panel

    db_path = tmp_path / "strain.db"
    MatchingStore(db_path=db_path)

    with closing(sqlite3.connect(db_path)) as conn:
        bacteria = [
            ("b1", "QDBA0001", "维氏气单胞菌", "水样", "江苏", {"selectivePlate1": "LB-白-光滑", "commercialProductLysisTest": "渔宝有效", "rawOrigin": "甲鱼"}),
            ("b2", "QDBA0002", "维氏气单胞菌", "水样", "江苏", {"selectivePlate1": "LB-白-光滑", "commercialProductLysisTest": "渔宝有效", "rawOrigin": "甲鱼"}),
            ("b3", "QDBA0003", "嗜水气单胞菌", "肝脏", "湖北", {"selectivePlate1": "RS-黄-粘液", "commercialProductLysisTest": "无斑", "rawOrigin": "鲫鱼"}),
            ("b4", "QDBA0004", "维氏气单胞菌", "肠道", "山东", {"selectivePlate1": "TCBS-绿-粗糙", "commercialProductLysisTest": "弧菌产品有效", "rawOrigin": "对虾"}),
            ("b5", "QDBA0005", "温和气单胞菌", "水样", "广东", {"selectivePlate1": "SS-透明-光滑", "rawOrigin": "罗非鱼"}),
        ]
        for sid, scode, sp, src, country, meta in bacteria:
            conn.execute(
                """
                INSERT INTO records (id, name, sample_code, species, strain, sample_type, source, country, metadata, added_at)
                VALUES (?, ?, ?, ?, ?, 'Bacteria', ?, ?, ?, '2026-12-17T00:00:00')
                """,
                (sid, scode, scode, sp, scode, src, country, json.dumps(meta, ensure_ascii=False)),
            )
        # 有一株未配型气单胞菌噬菌体，声明最佳扩增宿主为 QDBA0002
        conn.execute(
            """
            INSERT INTO records (id, name, sample_code, species, strain, sample_type, host, metadata, added_at)
            VALUES ('qp1', 'QDPA0001', 'QDPA0001', '气单胞菌噬菌体', 'QP04', 'Phage', 'QDBA0002', ?, '2026-12-17T00:00:00')
            """,
            (json.dumps({"initialHostCode": "QDBA0002", "optimalHostCode": "QDBA0002"}, ensure_ascii=False),),
        )
        conn.commit()

    store = MatchingStore(db_path=db_path)
    cold = design_cold_start_panel(store, genus_filter="QDBA", max_panel_size=3)
    picked_codes = [p["sample_code"] for p in cold["selected_samples"]]
    # b2 (QDBA0002) 被噬菌体 QDPA0001 标记为已知扩增/分离宿主，应优先锁定入选
    assert "QDBA0002" in picked_codes
    # b3 (嗜水气单胞菌) 与 b5 (温和气单胞菌) 等覆盖全部 3 个物种，且不依赖商业制剂字段
    assert len(picked_codes) == 3
    assert cold["coverage_summary"]["species_covered"] == 3

    # 自动计算最合适默认数量（不传 max_panel_size）应返回 auto_sized=True 且覆盖全部物种
    auto_cold = design_cold_start_panel(store, genus_filter="QDBA", max_panel_size=None)
    assert auto_cold["auto_sized"] is True
    assert auto_cold["recommended_panel_size"] == len(auto_cold["selected_samples"])
    assert auto_cold["coverage_summary"]["species_covered"] == 3


def test_sentinel_auto_size_and_gap_monotonicity_under_batch_shift(tmp_path: Path) -> None:
    """验证矩阵自动推荐最佳株数，以及跨批存在边缘弱斑 (+=2) 时提高裂解门槛不会反常暴增预测数。"""
    from src.backend.services.biobank.infection_predictor import predict_matrix_gap_candidates
    from src.backend.services.biobank.matching_store import MatchingStore
    from src.backend.services.biobank.sentinel_panel_designer import design_sentinel_panel

    db_path = tmp_path / "shift.db"
    store = _seed_sparse_two_batch_matrix(db_path)

    # 矩阵自动株数模式
    auto_panel = design_sentinel_panel(store, target_role="phage", max_panel_size=None, compute_loo=True)
    assert auto_panel["summary"]["auto_sized"] is True
    assert auto_panel["summary"]["recommended_panel_size"] == len(auto_panel["panel_probes"])
    assert auto_panel["summary"]["recommended_panel_size"] >= 2

    # 构造新批多出边缘弱斑 (score=2) 且核心强斑低 1 档 (score=3 vs 4) 的场景
    shift_store = MatchingStore(db_path=tmp_path / "batch_shift.db")
    rows = []
    # 老批 P1/P2 测了 H1..H8 + H_TARGET（强裂解 H1..H4=4, H_TARGET=4，其余 0）
    for pid in ("p1", "p2"):
        for h_idx in range(1, 9):
            rows.append({"phage_sample_id": pid, "phage_name": pid.upper(), "host_name": f"HJBV000{h_idx}", "host_species": "溶藻弧菌", "lysis_score": 4 if h_idx <= 4 else 0})
        rows.append({"phage_sample_id": pid, "phage_name": pid.upper(), "host_name": "HJBV0090", "host_species": "溶藻弧菌", "lysis_score": 4})
    # 新批 P_NEW 仅测 H1..H8（核心 H1..H4 打 3 分，边缘 H5..H7 多了弱斑 2 分，未测 HJBV0090）
    for h_idx in range(1, 9):
        sc = 3 if h_idx <= 4 else (2 if h_idx <= 7 else 0)
        rows.append({"phage_sample_id": "p_new", "phage_name": "P_NEW", "host_name": f"HJBV000{h_idx}", "host_species": "溶藻弧菌", "lysis_score": sc})
    # 额外加一株仅共阳 1 株的噪声噬菌体 P_NOISE（只裂解 H1=4 和 H_TARGET=4），不应被判为高相似邻居
    for h_idx in range(1, 9):
        rows.append({"phage_sample_id": "p_noise", "phage_name": "P_NOISE", "host_name": f"HJBV000{h_idx}", "host_species": "溶藻弧菌", "lysis_score": 4 if h_idx == 1 else 0})
    rows.append({"phage_sample_id": "p_noise", "phage_name": "P_NOISE", "host_name": "HJBV0090", "host_species": "溶藻弧菌", "lysis_score": 4})
    shift_store.upsert_assays_batch(rows)

    g2 = predict_matrix_gap_candidates(shift_store, min_lysis_score=2, min_similarity=0.75, min_support_neighbors=2)
    g3 = predict_matrix_gap_candidates(shift_store, min_lysis_score=3, min_similarity=0.75, min_support_neighbors=2)
    g4 = predict_matrix_gap_candidates(shift_store, min_lysis_score=4, min_similarity=0.75, min_support_neighbors=2)
    # 门槛越严，候选数应保持单调不增，且 mls=2 就应识别出 P_NEW -> HJBV0090（不被 3 个弱斑打断）
    assert any(c["phage_sample_id"] == "p_new" and c["host_name"] == "HJBV0090" for c in g2["candidates"])
    assert g4["predicted_positive_count"] <= g3["predicted_positive_count"] <= g2["predicted_positive_count"]


def test_genomic_bridge_link_scanner_and_api_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.backend.routes import biobank_matching as route_mod
    from src.backend.services.biobank.genomic_bridge import BiobankGenomicBridge

    db_path = tmp_path / "strain.db"
    ann_db = tmp_path / "annotation.db"
    seq_db = tmp_path / "sequences.db"
    ps_db = tmp_path / "phage_structure.db"
    pd_db = tmp_path / "phage_discovery.db"

    _seed_sparse_two_batch_matrix(db_path)

    # 给 annotation.db 放入一个名称匹配 HJPV0004 的已完成任务，测试嗅探与挂载
    with closing(sqlite3.connect(ann_db)) as conn:
        conn.execute(
            """
            CREATE TABLE annotation_tasks (
                task_id TEXT PRIMARY KEY,
                task_name TEXT,
                sample_type TEXT,
                status TEXT,
                summary_json TEXT,
                safety_audit_json TEXT,
                checkv_json TEXT
            )
            """
        )
        conn.execute(
            """
            INSERT INTO annotation_tasks VALUES (
                'ANNO_HJ4', 'HJPV0004_asm_Anno', 'PHAGE', 'completed',
                '{"lifestyle": "Lytic", "cds_count": 68}',
                '{"anti_defense_systems": [{"name": "AcrIIA"}]}',
                '{"primary": {"checkv_quality": "Complete", "completeness": 100.0}}'
            )
            """
        )
        conn.commit()

    bridge = BiobankGenomicBridge(
        strain_db_path=db_path,
        seq_db_path=seq_db,
        annotation_db_path=ann_db,
        phage_discovery_db_path=pd_db,
        phage_structure_db_path=ps_db,
    )
    scan = bridge.scan_link_candidates()
    assert any(c["sample_id"] == "p4" and c["task_id"] == "ANNO_HJ4" for c in scan["candidates"])

    applied = bridge.apply_link_candidates([c for c in scan["candidates"] if c["sample_id"] == "p4"])
    assert applied["linked_count"] == 1

    # 检查 isSequenced="否" 的记录不得伪装为已测序，只有真关联后才就绪
    readiness = bridge.get_genomic_readiness(["p4", "h_a2"])
    assert readiness["p4"]["analysis_links"]["annotation"]["task_id"] == "ANNO_HJ4"
    assert readiness["h_a2"]["readiness_level"] == "unsequenced"

    # 验证新增 REST 路由端到端响应
    from src.backend.services.biobank.matching_store import MatchingStore

    monkeypatch.setattr(route_mod, "get_matching_store", lambda: MatchingStore(db_path=db_path))
    monkeypatch.setattr(route_mod, "get_genomic_bridge", lambda: bridge)
    app = FastAPI()
    app.include_router(route_mod.router)
    client = TestClient(app)

    r_panel = client.post(
        "/api/biobank/matching/sentinel-panel",
        json={"target_role": "phage", "mode": "hybrid", "max_panel_size": 3, "compute_loo": True},
    )
    assert r_panel.status_code == 200
    assert len(r_panel.json()["panel_probes"]) >= 2

    r_infer = client.post(
        "/api/biobank/matching/sentinel-infer",
        json={"target_role": "phage", "probe_readings": {"h_anchor_all": 4, "h_a1": 4, "h_a2": 0}},
    )
    assert r_infer.status_code == 200
    assert len(r_infer.json()["predicted_targets"]) >= 4

    r_gaps = client.post("/api/biobank/matching/predict-gaps", json={"min_similarity": 0.75})
    assert r_gaps.status_code == 200
    assert len(r_gaps.json()["candidates"]) >= 1

    r_scan = client.get("/api/biobank/matching/bridge-candidates")
    assert r_scan.status_code == 200
    assert "candidates" in r_scan.json()
