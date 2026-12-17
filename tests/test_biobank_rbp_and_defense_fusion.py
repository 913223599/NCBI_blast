# -*- coding: utf-8 -*-
"""
菌毒种库配型谱第 2 期 TDD 测试：
- 宿主防御系统 vs 噬菌体抗防御系统对抗评分与边界约束
- 双源 RBP 尾丝蛋白提取与 SQLite 增量缓存
- 嵌合尾丝蛋白 C 端受体域加权同源比对与离线降级
- 多证据融合预测、零点板新测序噬菌体宿主谱预测、相似谱双验证与 REST 路由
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

# 构造逼真蛋白序列片段（用于 C 端受体域 vs 仅 N 端保守区分测试）
_N_TERM_CONSERVED = (
    "MKTLLVAGLAASAAFAVDGTRVTYQPLNGQVWVSKTGNVLYVDRNGQPLTVSGTADGKLV"
    "VTGNSQTVTYTANGVPTVSGTDGKLTVSGNGQTVTYTANGVPTVSGTDGKLTVSGNGQTV"
    "TYTANGVPTV"
)  # 130 aa 保守 N 端锚定域
_C_TERM_GROUP_A = (
    "WQFHKMPCRDNVYIELSTAGHWQFHKMPCRDNVYIELSTAGHWQFHKMPCRDNVYIELST"
    "AGHMCKPRWQFHDNVYIELSTAGHMCKPRWQFHDNVYIELSTAGHMCKPRWQFHDNVYIE"
    "LSTAGHMCKPRWQFHDNVYIELSTAGHMCKPRWQFHDNVYIELSTAGHMC"
)  # 170 aa 受体域 A
_C_TERM_GROUP_A_NEAR = _C_TERM_GROUP_A[:155] + "V" * 15  # ~91% 相似于 A
_C_TERM_GROUP_B = (
    "PPYYQQNNKKDDFFCCIIVVRRPPYYQQNNKKDDFFCCIIVVRRPPYYQQNNKKDDFFCC"
    "IIVVRRQQNNPPYYDDFFKKCCVVRRIIQQNNPPYYDDFFKKCCVVRRIIQQNNPPYYDD"
    "FFKKCCVVRRIIQQNNPPYYDDFFKKCCVVRRIIQQNNPPYYDDFFKKCC"
)  # 170 aa 完全不同的受体域 B


def _init_phase2_workspace(tmp_path: Path):
    """构建带注释/结构产物、防御/抗防御命中与配型矩阵的完整离线测试沙箱。"""
    from src.backend.services.biobank.genomic_bridge import BiobankGenomicBridge
    from src.backend.services.biobank.matching_store import MatchingStore

    strain_db = tmp_path / "strain.db"
    seq_db = tmp_path / "sequences.db"
    anno_db = tmp_path / "annotation.db"
    ps_db = tmp_path / "phage_structure.db"
    pd_db = tmp_path / "phage_discovery.db"
    res_dir = tmp_path / "results"
    res_dir.mkdir(parents=True, exist_ok=True)

    store = MatchingStore(db_path=strain_db)

    with closing(sqlite3.connect(strain_db)) as conn:
        records = [
            ("p1", "HJPV0001", "HJPV0001", "弧菌噬菌体", "Phage"),
            ("p2", "HJPV0002", "HJPV0002", "弧菌噬菌体", "Phage"),
            ("p3", "HJPV0003", "HJPV0003", "弧菌噬菌体", "Phage"),
            ("p_new_seq", "HJPV0090", "HJPV0090", "弧菌噬菌体", "Phage"),
            ("h_anchor1", "HJBV0001", "HJBV0001", "溶藻弧菌", "Bacteria"),
            ("h_anchor2", "HJBV0002", "HJBV0002", "溶藻弧菌", "Bacteria"),
            ("h_anchor3", "HJBV0003", "HJBV0003", "溶藻弧菌", "Bacteria"),
            ("h_def_heavy", "HJBV0010", "HJBV0010", "溶藻弧菌", "Bacteria"),
            ("h_def_crispr", "HJBV0011", "HJBV0011", "溶藻弧菌", "Bacteria"),
        ]
        for sid, name, code, sp, stype in records:
            conn.execute(
                """
                INSERT INTO records (id, name, sample_code, species, strain, sample_type, metadata, added_at)
                VALUES (?, ?, ?, ?, ?, ?, '{}', '2026-12-17T00:00:00')
                """,
                (sid, name, code, sp, code, stype),
            )
        conn.commit()

    def _write_anno_bundle(
        task_id: str,
        faa_entries: list[tuple[str, str, str]],
        tsv_rows: list[tuple[str, str, str]],
    ) -> dict[str, str]:
        tdir = res_dir / task_id
        tdir.mkdir(parents=True, exist_ok=True)
        faa_p = tdir / "ANNO.faa"
        tsv_p = tdir / "ANNO.tsv"
        faa_p.write_text(
            "".join(f">{cid} {desc}\n{seq}\n" for cid, desc, seq in faa_entries),
            encoding="utf-8",
        )
        tsv_lines = ["locus_tag\tcontig\ttype\tstart\tend\tstrand\tlen_bp\tlen_aa\tmw\tphrog\tproduct\tcategory"]
        for cid, product, cat in tsv_rows:
            tsv_lines.append(f"{cid}\tc1\tCDS\t1\t900\t+\t900\t300\t33.0\t\t{product}\t{cat}")
        tsv_p.write_text("\n".join(tsv_lines) + "\n", encoding="utf-8")
        return {"faa": str(faa_p), "tsv": str(tsv_p)}

    # 创建 6 个注释任务：p1/p2/p3/p_new_seq + 独立未建档任务 ANNO_STANDALONE + 两株宿主 h_def_heavy / h_def_crispr
    f_p1 = _write_anno_bundle(
        "ANNO_P1",
        [
            ("P1_CDS_01", "major capsid protein", "M" + "A" * 200),
            ("P1_CDS_02", "tail fiber protein", _N_TERM_CONSERVED + _C_TERM_GROUP_A),
        ],
        [("P1_CDS_01", "major capsid protein", "Head"), ("P1_CDS_02", "tail fiber protein", "Tail")],
    )
    f_p2 = _write_anno_bundle(
        "ANNO_P2",
        [
            ("P2_CDS_01", "receptor binding tail spike protein", _N_TERM_CONSERVED + _C_TERM_GROUP_A_NEAR),
        ],
        [("P2_CDS_01", "receptor binding tail spike protein", "Tail")],
    )
    f_p3 = _write_anno_bundle(
        "ANNO_P3",
        [
            ("P3_CDS_01", "tail fiber protein", _N_TERM_CONSERVED + _C_TERM_GROUP_B),
        ],
        [("P3_CDS_01", "tail fiber protein", "Tail")],
    )
    f_pnew = _write_anno_bundle(
        "ANNO_PNEW",
        [
            ("PN_CDS_01", "long tail fiber protein", _N_TERM_CONSERVED + _C_TERM_GROUP_A_NEAR),
        ],
        [("PN_CDS_01", "long tail fiber protein", "Tail")],
    )
    f_standalone = _write_anno_bundle(
        "ANNO_STANDALONE",
        [
            ("ST_CDS_01", "tail spike depolymerase", _N_TERM_CONSERVED + _C_TERM_GROUP_A),
        ],
        [("ST_CDS_01", "tail spike depolymerase", "Tail")],
    )
    f_h10 = _write_anno_bundle("ANNO_H10", [("H10_CDS_01", "hypothetical protein", "M" + "L" * 120)], [])
    f_h11 = _write_anno_bundle("ANNO_H11", [("H11_CDS_01", "hypothetical protein", "M" + "L" * 120)], [])

    # 为 p1 构造 structure_report.json（验证结构分析优先提取 RBP）
    ps_dir = res_dir / "PSTRUCT_P1"
    ps_dir.mkdir(parents=True, exist_ok=True)
    ps_report = ps_dir / "structure_report.json"
    ps_report.write_text(
        json.dumps(
            {
                "task_id": "PSTRUCT_P1",
                "task_name": "HJPV0001_Structure",
                "contigs": [
                    {
                        "contig_id": "c1",
                        "structural_proteins": [
                            {
                                "locus_tag": "P1_CDS_01",
                                "product": "major capsid protein",
                                "structural_role": "MCP",
                                "length_aa": 201,
                                "ptf_is_tail": False,
                                "ptf_tail_prob": 0.05,
                            },
                            {
                                "locus_tag": "P1_CDS_02",
                                "product": "tail fiber protein",
                                "structural_role": "TAIL_FIBER_RBP",
                                "length_aa": 300,
                                "ptf_is_tail": True,
                                "ptf_tail_prob": 0.98,
                            },
                        ],
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    with closing(sqlite3.connect(anno_db)) as conn:
        conn.execute(
            """
            CREATE TABLE annotation_tasks (
                task_id TEXT PRIMARY KEY,
                task_name TEXT,
                sample_type TEXT,
                status TEXT,
                updated_at TEXT,
                summary_json TEXT,
                files_json TEXT,
                safety_audit_json TEXT,
                checkv_json TEXT
            )
            """
        )
        anno_rows = [
            (
                "ANNO_P1",
                "HJPV0001_Anno",
                "PHAGE",
                "completed",
                "2026-12-17T01:00:00",
                {"lifestyle": "Lytic"},
                f_p1,
                {
                    "defense_scan_status": "completed",
                    "anti_crispr_genes": [{"cds_id": "P1_ACR1", "target_id": "AcrIIA4", "identity": 95.0, "source": "AcrDB"}],
                    "anti_defense_systems": [{"cds_id": "P1_AD1", "hmm_name": "AcrIIA4", "library": "dbapis", "bitscore": 120.0}],
                    "host_defense_hits": [],
                    "lifestyle_assessment": {"lifestyle": "Lytic"},
                },
            ),
            (
                "ANNO_P2",
                "HJPV0002_Anno",
                "PHAGE",
                "completed",
                "2026-12-17T01:00:00",
                {"lifestyle": "Lytic"},
                f_p2,
                {
                    "defense_scan_status": "completed",
                    "anti_crispr_genes": [],
                    "anti_defense_systems": [{"cds_id": "P2_AD1", "hmm_name": "AcrIIA2", "library": "dbapis", "bitscore": 110.0}],
                    "host_defense_hits": [],
                    "lifestyle_assessment": {"lifestyle": "Lytic"},
                },
            ),
            (
                "ANNO_P3",
                "HJPV0003_Anno",
                "PHAGE",
                "completed",
                "2026-12-17T01:00:00",
                {"lifestyle": "Temperate"},
                f_p3,
                {
                    "defense_scan_status": "completed",
                    "anti_crispr_genes": [],
                    "anti_defense_systems": [],
                    "host_defense_hits": [],
                    "lifestyle_assessment": {"lifestyle": "Temperate"},
                },
            ),
            (
                "ANNO_PNEW",
                "HJPV0090_Anno",
                "PHAGE",
                "completed",
                "2026-12-17T01:00:00",
                {"lifestyle": "Lytic"},
                f_pnew,
                {
                    "defense_scan_status": "completed",
                    "anti_crispr_genes": [],
                    "anti_defense_systems": [{"cds_id": "PN_AD1", "hmm_name": "AcrIIA4", "library": "dbapis", "bitscore": 130.0}],
                    "host_defense_hits": [],
                    "lifestyle_assessment": {"lifestyle": "Lytic"},
                },
            ),
            (
                "ANNO_STANDALONE",
                "WildPhage_X9_Anno",
                "PHAGE",
                "completed",
                "2026-12-17T01:00:00",
                {"lifestyle": "Lytic"},
                f_standalone,
                {
                    "defense_scan_status": "completed",
                    "anti_crispr_genes": [],
                    "anti_defense_systems": [{"cds_id": "ST_AD1", "hmm_name": "Ocr_T7", "library": "dbapis", "bitscore": 99.0}],
                    "host_defense_hits": [],
                    "lifestyle_assessment": {"lifestyle": "Lytic"},
                },
            ),
            (
                "ANNO_H10",
                "HJBV0010_Anno",
                "BACTERIA",
                "completed",
                "2026-12-17T01:00:00",
                {},
                f_h10,
                {
                    "defense_scan_status": "completed",
                    "anti_defense_systems": [],
                    "host_defense_hits": [
                        {"cds_id": "H10_1", "hmm_name": "RM_Type_I_HsdR", "library": "defense_finder", "bitscore": 200.0},
                        {"cds_id": "H10_2", "hmm_name": "CBASS_TypeII_cyclase", "library": "defense_finder", "bitscore": 180.0},
                        {"cds_id": "H10_3", "hmm_name": "Gabija_GajA", "library": "defense_finder", "bitscore": 160.0},
                    ],
                },
            ),
            (
                "ANNO_H11",
                "HJBV0011_Anno",
                "BACTERIA",
                "completed",
                "2026-12-17T01:00:00",
                {},
                f_h11,
                {
                    "defense_scan_status": "completed",
                    "anti_defense_systems": [],
                    "host_defense_hits": [
                        {"cds_id": "H11_1", "hmm_name": "Cas9_Type_IIA", "library": "defense_finder", "bitscore": 220.0},
                    ],
                },
            ),
        ]
        for tid, tname, stype, status, upd, sj, fj, saj in anno_rows:
            conn.execute(
                """
                INSERT INTO annotation_tasks
                    (task_id, task_name, sample_type, status, updated_at, summary_json, files_json, safety_audit_json, checkv_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, '{}')
                """,
                (tid, tname, stype, status, upd, json.dumps(sj), json.dumps(fj), json.dumps(saj)),
            )
        conn.commit()

    with closing(sqlite3.connect(ps_db)) as conn:
        conn.execute(
            """
            CREATE TABLE phage_structure_tasks (
                task_id TEXT PRIMARY KEY,
                task_name TEXT,
                status TEXT,
                updated_at TEXT,
                summary_json TEXT,
                files_json TEXT,
                result_path TEXT
            )
            """
        )
        conn.execute(
            """
            INSERT INTO phage_structure_tasks VALUES (
                'PSTRUCT_P1', 'HJPV0001_Structure', 'completed', '2026-12-17T01:00:00',
                '{"primary_morphotype": "Siphoviridae-like"}', ?, ?
            )
            """,
            (json.dumps({"json": str(ps_report)}), str(ps_report)),
        )
        conn.commit()

    # 写入配型数据：
    # p1 测过全部 5 株宿主（对 h_anchor1..3 及 h_def_heavy, h_def_crispr 均强阳 4 分）
    # p2 仅测过 3 株骨干宿主 h_anchor1..3（均 4 分，未测 h_def_heavy 与 h_def_crispr）
    # p3 测过 h_anchor1..3（仅对 h_anchor3 强阳，与 p1/p2 不同）
    # p_new_seq 零配型记录！
    assays = []

    def _add(pid: str, pname: str, pairs: list[tuple[str, str, int]]):
        for hid, hname, sc in pairs:
            assays.append(
                {
                    "phage_sample_id": pid,
                    "phage_name": pname,
                    "host_strain_id": hid,
                    "host_name": hname,
                    "host_species": "溶藻弧菌",
                    "lysis_score": sc,
                }
            )

    _add(
        "p1",
        "HJPV0001",
        [
            ("h_anchor1", "HJBV0001", 4),
            ("h_anchor2", "HJBV0002", 4),
            ("h_anchor3", "HJBV0003", 0),
            ("h_def_heavy", "HJBV0010", 4),
            ("h_def_crispr", "HJBV0011", 4),
        ],
    )
    _add(
        "p2",
        "HJPV0002",
        [
            ("h_anchor1", "HJBV0001", 4),
            ("h_anchor2", "HJBV0002", 4),
            ("h_anchor3", "HJBV0003", 0),
        ],
    )
    _add(
        "p3",
        "HJPV0003",
        [
            ("h_anchor1", "HJBV0001", 0),
            ("h_anchor2", "HJBV0002", 0),
            ("h_anchor3", "HJBV0003", 4),
            ("h_def_heavy", "HJBV0010", 0),
            ("h_def_crispr", "HJBV0011", 0),
        ],
    )
    store.upsert_assays_batch(assays)

    bridge = BiobankGenomicBridge(
        strain_db_path=strain_db,
        seq_db_path=seq_db,
        annotation_db_path=anno_db,
        phage_discovery_db_path=pd_db,
        phage_structure_db_path=ps_db,
    )
    return store, bridge


def test_defense_compatibility_scoring_and_boundaries() -> None:
    from src.backend.services.biobank.defense_compatibility import evaluate_defense_compatibility

    # 宿主含 CRISPR-Cas + RM + CBASS；噬菌体仅带 AcrIIA4 -> 抵消 CRISPR-Cas，RM 与 CBASS 未抵消
    res_partial = evaluate_defense_compatibility(
        host_defenses=[
            {"hmm_name": "Cas9_Type_IIA"},
            {"hmm_name": "RM_Type_I_HsdR"},
            {"hmm_name": "CBASS_TypeII_cyclase"},
        ],
        phage_anti_defenses=[{"hmm_name": "AcrIIA4"}],
        phage_lifestyle="Lytic",
        host_defense_scanned=True,
    )
    assert "CRISPR-Cas" in res_partial["countered_defenses"]
    assert set(res_partial["uncountered_defenses"]) == {"RM", "CBASS"}
    assert res_partial["net_modifier"] < 0.0
    assert res_partial["net_modifier"] >= -0.28

    # 噬菌体补齐 Ocr + Acb1 -> 3 套防御全部抵消，净回补为正且封顶 <= 0.10
    res_full = evaluate_defense_compatibility(
        host_defenses=[
            {"hmm_name": "Cas9_Type_IIA"},
            {"hmm_name": "RM_Type_I_HsdR"},
            {"hmm_name": "CBASS_TypeII_cyclase"},
        ],
        phage_anti_defenses=[
            {"hmm_name": "AcrIIA4"},
            {"hmm_name": "Ocr_T7"},
            {"hmm_name": "Acb1"},
        ],
        phage_lifestyle="Lytic",
        host_defense_scanned=True,
    )
    assert res_full["uncountered_defenses"] == []
    assert len(res_full["countered_defenses"]) == 3
    assert 0.0 < res_full["net_modifier"] <= 0.10

    # 温和型噬菌体附带温和风险扣减；宿主未扫防御时防御修正为 0
    res_temp = evaluate_defense_compatibility(
        host_defenses=[],
        phage_anti_defenses=[],
        phage_lifestyle="Temperate",
        host_defense_scanned=False,
    )
    assert res_temp["host_defense_scanned"] is False
    assert res_temp["is_temperate"] is True
    assert res_temp["net_modifier"] == pytest.approx(-0.08, abs=1e-4)


def test_extract_rbp_and_defense_features_from_structure_and_annotation(tmp_path: Path) -> None:
    from src.backend.services.biobank.genomic_features import GenomicFeatureService

    _, bridge = _init_phase2_workspace(tmp_path)
    # 手动绑定样本与任务
    assert bridge.bind_manual_link(sample_id="p1", module="annotation", task_id="ANNO_P1")["linked"] is True
    assert bridge.bind_manual_link(sample_id="p1", module="phage_structure", task_id="PSTRUCT_P1")["linked"] is True
    assert bridge.bind_manual_link(sample_id="p2", module="annotation", task_id="ANNO_P2")["linked"] is True
    assert bridge.bind_manual_link(sample_id="h_def_heavy", module="annotation", task_id="ANNO_H10")["linked"] is True

    svc = GenomicFeatureService(bridge=bridge)
    first = svc.sync_all_linked_features()
    assert first["extracted_count"] == 3
    assert first["phages_with_rbp"] == 2
    assert first["hosts_with_defense"] == 1

    f_p1 = svc.get_sample_feature("p1")
    assert f_p1 is not None
    assert len(f_p1["rbp_proteins"]) == 1
    assert f_p1["rbp_proteins"][0]["source"] == "phage_structure"
    assert f_p1["rbp_proteins"][0]["locus_tag"] == "P1_CDS_02"
    assert "CRISPR-Cas" in {ad["target_family"] for ad in f_p1["anti_defense_factors"]}

    f_p2 = svc.get_sample_feature("p2")
    assert f_p2 is not None
    assert len(f_p2["rbp_proteins"]) == 1
    assert f_p2["rbp_proteins"][0]["source"] == "annotation"

    # 再次同步应直接命中增量缓存不重复解析
    second = svc.sync_all_linked_features()
    assert second["reused_cached"] == 3
    assert second["extracted_count"] == 0


def test_rbp_homology_c_term_receptor_weighting_and_offline_fallback(tmp_path: Path) -> None:
    from src.backend.services.biobank.genomic_features import GenomicFeatureService
    from src.backend.services.biobank.rbp_homology import RbpHomologyService

    _, bridge = _init_phase2_workspace(tmp_path)
    for sid, mod, tid in [
        ("p1", "annotation", "ANNO_P1"),
        ("p1", "phage_structure", "PSTRUCT_P1"),
        ("p2", "annotation", "ANNO_P2"),
        ("p3", "annotation", "ANNO_P3"),
    ]:
        bridge.bind_manual_link(sample_id=sid, module=mod, task_id=tid)

    feat_svc = GenomicFeatureService(bridge=bridge)
    feat_svc.sync_all_linked_features()

    rbp_svc = RbpHomologyService(feature_service=feat_svc, prefer_blast=False)
    res = rbp_svc.sync_pairwise_homology()
    assert res["engine"] == "kmer_fallback"
    assert res["computed_pairs"] >= 3

    pair_12 = rbp_svc.get_pair_homology("p1", "p2")
    pair_13 = rbp_svc.get_pair_homology("p1", "p3")
    assert pair_12 is not None and pair_13 is not None
    # p1 与 p2 共享 C 端受体域 -> 高同源且标记 c_term_matched=True
    assert pair_12["rbp_score"] >= 0.80
    assert pair_12["c_term_matched"] is True
    assert pair_12["n_term_only"] is False
    # p1 与 p3 仅前 130aa N 端相同、C 端受体域完全不同 -> 必须显著降权并标为 n_term_only
    assert pair_13["rbp_score"] < pair_12["rbp_score"] - 0.30
    assert pair_13["n_term_only"] is True


def test_gap_prediction_genomic_fusion_and_graceful_fallback(tmp_path: Path) -> None:
    from src.backend.services.biobank.genomic_features import GenomicFeatureService
    from src.backend.services.biobank.infection_predictor import predict_matrix_gap_candidates
    from src.backend.services.biobank.rbp_homology import RbpHomologyService

    store, bridge = _init_phase2_workspace(tmp_path)
    for sid, mod, tid in [
        ("p1", "annotation", "ANNO_P1"),
        ("p1", "phage_structure", "PSTRUCT_P1"),
        ("p2", "annotation", "ANNO_P2"),
        ("h_def_heavy", "annotation", "ANNO_H10"),
        ("h_def_crispr", "annotation", "ANNO_H11"),
    ]:
        bridge.bind_manual_link(sample_id=sid, module=mod, task_id=tid)

    feat_svc = GenomicFeatureService(bridge=bridge)
    feat_svc.sync_all_linked_features()
    RbpHomologyService(feature_service=feat_svc, prefer_blast=False).sync_pairwise_homology()

    # 融合基因组预测：p2 对 h_def_crispr（CRISPR 被 AcrIIA2 抵消）的概率必须显著高于对 h_def_heavy（3 套未抵消防御）
    fused = predict_matrix_gap_candidates(
        store,
        min_similarity=0.70,
        min_support_neighbors=1,
        min_shared_tested=2,
        use_genomic_fusion=True,
    )
    by_pair = {(c["phage_sample_id"], c["host_name"]): c for c in fused["candidates"]}
    c_crispr = by_pair[("p2", "HJBV0011")]
    c_heavy = by_pair[("p2", "HJBV0010")]
    assert c_crispr["predicted_probability"] > c_heavy["predicted_probability"]
    assert c_crispr["genomic_evidence"]["rbp_similarity_pct"] >= 80.0
    assert "CRISPR-Cas" in c_crispr["genomic_evidence"]["countered_defenses"]
    assert len(c_heavy["genomic_evidence"]["uncountered_defenses"]) == 3

    # 关闭融合后退化为纯表型：两宿主表型条件对称，概率一致
    pheno_only = predict_matrix_gap_candidates(
        store,
        min_similarity=0.70,
        min_support_neighbors=1,
        min_shared_tested=2,
        use_genomic_fusion=False,
    )
    po_pair = {(c["phage_sample_id"], c["host_name"]): c for c in pheno_only["candidates"]}
    assert po_pair[("p2", "HJBV0011")]["predicted_probability"] == po_pair[("p2", "HJBV0010")]["predicted_probability"]


def test_predict_host_range_for_unassayed_genomic_phage_and_standalone_task(tmp_path: Path) -> None:
    from src.backend.services.biobank.genomic_features import GenomicFeatureService
    from src.backend.services.biobank.infection_predictor import predict_host_range_for_genomic_phage
    from src.backend.services.biobank.rbp_homology import RbpHomologyService

    store, bridge = _init_phase2_workspace(tmp_path)
    for sid, mod, tid in [
        ("p1", "annotation", "ANNO_P1"),
        ("p1", "phage_structure", "PSTRUCT_P1"),
        ("p3", "annotation", "ANNO_P3"),
        ("p_new_seq", "annotation", "ANNO_PNEW"),
        ("h_def_heavy", "annotation", "ANNO_H10"),
        ("h_def_crispr", "annotation", "ANNO_H11"),
    ]:
        bridge.bind_manual_link(sample_id=sid, module=mod, task_id=tid)

    feat_svc = GenomicFeatureService(bridge=bridge)
    feat_svc.sync_all_linked_features()
    RbpHomologyService(feature_service=feat_svc, prefer_blast=False).sync_pairwise_homology()

    # 1. 按未点板库内样本 p_new_seq 预测
    pred_sample = predict_host_range_for_genomic_phage(
        store,
        bridge=bridge,
        phage_sample_id="p_new_seq",
        min_rbp_similarity=0.65,
        prefer_blast=False,
    )
    assert pred_sample["rbp_count"] == 1
    assert len(pred_sample["matched_reference_phages"]) >= 1
    assert pred_sample["matched_reference_phages"][0]["phage_sample_id"] == "p1"
    hosts_by_name = {h["host_name"]: h for h in pred_sample["predicted_hosts"]}
    assert "HJBV0001" in hosts_by_name
    assert "HJBV0011" in hosts_by_name
    # p_new_seq 携带 AcrIIA4 抵消 HJBV0011 的 CRISPR-Cas，排名应高于含 3 套未抵消防御的 HJBV0010
    assert hosts_by_name["HJBV0011"]["predicted_probability"] > hosts_by_name["HJBV0010"]["predicted_probability"]

    # 2. 按尚未入库建档的独立注释任务 ANNO_STANDALONE 直接预测（其带 Ocr 可抵消 HJBV0010 的 RM）
    pred_task = predict_host_range_for_genomic_phage(
        store,
        bridge=bridge,
        task_id="ANNO_STANDALONE",
        task_module="annotation",
        min_rbp_similarity=0.65,
        prefer_blast=False,
    )
    assert pred_task["query_name"] == "WildPhage_X9_Anno"
    assert len(pred_task["predicted_hosts"]) >= 2
    h10 = next(h for h in pred_task["predicted_hosts"] if h["host_name"] == "HJBV0010")
    assert "RM" in h10["genomic_evidence"]["countered_defenses"]


def test_phase2_genomic_routes_and_similarity_rbp_enrichment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.backend.routes import biobank_matching as route_mod

    store, bridge = _init_phase2_workspace(tmp_path)
    monkeypatch.setattr(route_mod, "get_matching_store", lambda: store)
    monkeypatch.setattr(route_mod, "get_genomic_bridge", lambda: bridge)

    app = FastAPI()
    app.include_router(route_mod.router)
    client = TestClient(app)

    # 1. 手动绑定样本与任务
    for sid, mod, tid in [
        ("p1", "annotation", "ANNO_P1"),
        ("p2", "annotation", "ANNO_P2"),
        ("h_def_crispr", "annotation", "ANNO_H11"),
    ]:
        r_bind = client.post(
            "/api/biobank/matching/bridge-links/manual",
            json={"sample_id": sid, "module": mod, "task_id": tid},
        )
        assert r_bind.status_code == 200
        assert r_bind.json()["linked"] is True

    # 2. 同步提取 RBP 与防御特征及同源缓存
    r_sync = client.post("/api/biobank/matching/genomic-features/sync", json={"prefer_blast": False})
    assert r_sync.status_code == 200
    sync_body = r_sync.json()
    assert sync_body["phages_with_rbp"] >= 2
    assert sync_body["hosts_with_defense"] >= 1
    assert sync_body["homology_pairs_cached"] >= 1

    # 3. 查询就绪状态（含可手动绑定的已完成任务清单）
    r_stat = client.get("/api/biobank/matching/genomic-features/status")
    assert r_stat.status_code == 200
    stat_body = r_stat.json()
    assert stat_body["phages_with_rbp"] >= 2
    assert len(stat_body["available_tasks"]) >= 5

    # 4. 表型相似度应顺带附带 RBP 尾丝同源双验证
    r_sim = client.get("/api/biobank/matching/similarity", params={"entity_type": "phage", "min_similarity": 0.80})
    assert r_sim.status_code == 200
    pairs = r_sim.json()["pairs"]
    p12 = next(p for p in pairs if {p["entity_a_id"], p["entity_b_id"]} == {"p1", "p2"})
    assert p12["rbp_homology_pct"] is not None
    assert p12["rbp_homology_pct"] >= 80.0

    # 5. 新测序独立注释任务直接预测宿主谱
    r_new = client.post(
        "/api/biobank/matching/predict-new-phage",
        json={"task_id": "ANNO_STANDALONE", "task_module": "annotation", "prefer_blast": False},
    )
    assert r_new.status_code == 200
    assert len(r_new.json()["predicted_hosts"]) >= 2
