# -*- coding: utf-8 -*-
"""Wave 1 W1-A 离线单元测试：配型谱引擎、OD曲线/聚类/集合覆盖分析、干湿基因组桥接、本地附件归档与路由。"""
from __future__ import annotations

import ast
import csv
import io
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, Tuple

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

project_root = Path(__file__).resolve().parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

pytestmark = pytest.mark.offline


def _seed_optional_analysis_dbs(tmp_path: Path) -> Dict[str, Path]:
    """构建测试用 annotation / phage_discovery / phage_structure 临时库。"""
    anno_db = tmp_path / "annotation.db"
    with sqlite3.connect(anno_db) as conn:
        conn.execute(
            """
            CREATE TABLE annotation_tasks (
                task_id TEXT PRIMARY KEY,
                task_name TEXT,
                sample_type TEXT,
                engine TEXT,
                status TEXT,
                progress INTEGER,
                current_step TEXT,
                error_msg TEXT,
                created_at TEXT,
                updated_at TEXT,
                summary_json TEXT,
                files_json TEXT,
                safety_audit_json TEXT,
                checkv_json TEXT
            )
            """
        )
        conn.execute(
            """
            INSERT INTO annotation_tasks (
                task_id, task_name, sample_type, engine, status, progress,
                current_step, created_at, updated_at, summary_json, files_json,
                safety_audit_json, checkv_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "anno_p1",
                "Phage P1 Anno",
                "phage",
                "pharokka",
                "completed",
                100,
                "done",
                "2026-01-01T00:00:00",
                "2026-01-01T00:10:00",
                json.dumps({"lifestyle": "Lytic", "checkv_completeness": 98.5, "checkv_quality": "Complete"}),
                "{}",
                json.dumps({"lifestyle_assessment": {"lifestyle": "Lytic"}, "host_defense_hits": []}),
                json.dumps({"primary": {"checkv_quality": "Complete", "completeness": 98.5}}),
            ),
        )
        conn.execute(
            """
            INSERT INTO annotation_tasks (
                task_id, task_name, sample_type, engine, status, progress,
                current_step, created_at, updated_at, summary_json, files_json,
                safety_audit_json, checkv_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "anno_h1",
                "Host H1 Anno",
                "bacteria",
                "bakta",
                "completed",
                100,
                "done",
                "2026-01-01T00:00:00",
                "2026-01-01T00:10:00",
                json.dumps({"defense_count": 3}),
                "{}",
                json.dumps({"host_defense_hits": [{"system": "RM"}, {"system": "CRISPR"}, {"system": "TA"}]}),
                "{}",
            ),
        )
        conn.commit()

    struct_db = tmp_path / "phage_structure.db"
    with sqlite3.connect(struct_db) as conn:
        conn.execute(
            """
            CREATE TABLE phage_structure_tasks (
                task_id TEXT PRIMARY KEY,
                task_name TEXT,
                source_mode TEXT,
                status TEXT,
                progress INTEGER,
                current_step TEXT,
                error_msg TEXT,
                created_at TEXT,
                updated_at TEXT,
                summary_json TEXT,
                files_json TEXT,
                result_path TEXT
            )
            """
        )
        conn.execute(
            """
            INSERT INTO phage_structure_tasks (
                task_id, task_name, source_mode, status, progress,
                current_step, created_at, updated_at, summary_json, files_json, result_path
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "struct_p1",
                "P1 Morphotype",
                "fasta",
                "completed",
                100,
                "done",
                "2026-01-01T00:00:00",
                "2026-01-01T00:15:00",
                json.dumps({"primary_morphotype": "Myoviridae-like", "primary_confidence": 0.92}),
                "{}",
                "",
            ),
        )
        conn.commit()

    disc_db = tmp_path / "phage_discovery.db"
    with sqlite3.connect(disc_db) as conn:
        conn.execute(
            """
            CREATE TABLE phage_scan_tasks (
                task_id TEXT PRIMARY KEY,
                task_name TEXT,
                model_id TEXT,
                model_version TEXT,
                device TEXT,
                apply_protein_gate INTEGER,
                status TEXT,
                progress INTEGER,
                current_step TEXT,
                error_msg TEXT,
                created_at TEXT,
                updated_at TEXT,
                summary_json TEXT,
                files_json TEXT,
                result_path TEXT
            )
            """
        )
        conn.execute(
            """
            INSERT INTO phage_scan_tasks (
                task_id, task_name, model_id, model_version, device,
                apply_protein_gate, status, progress, current_step,
                created_at, updated_at, summary_json, files_json, result_path
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "disc_h1",
                "H1 Prophage Scan",
                "gnn",
                "1.0",
                "cpu",
                1,
                "completed",
                100,
                "done",
                "2026-01-01T00:00:00",
                "2026-01-01T00:20:00",
                json.dumps({"region_count": 2, "raw_region_count": 3}),
                "{}",
                "",
            ),
        )
        conn.commit()

    return {
        "annotation": anno_db,
        "phage_structure": struct_db,
        "phage_discovery": disc_db,
    }


def _create_isolated_biobank_app(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Tuple[TestClient, Any, Any, Path]:
    from src.backend import sequence_db, strain_db
    from src.backend.routes import biobank_matching as biobank_route
    from src.backend.services.biobank.storage_archive import BiobankArchiveService

    strain_mgr = strain_db.StrainDBManager(db_path=str(tmp_path / "strain.db"))
    seq_mgr = sequence_db.SequenceDBManager(db_path=str(tmp_path / "sequences.db"))
    storage_dir = tmp_path / "attachments"

    monkeypatch.setattr(strain_db, "get_strain_db_manager", lambda: strain_mgr)
    monkeypatch.setattr(sequence_db, "get_sequence_db_manager", lambda: seq_mgr)
    monkeypatch.setattr(
        biobank_route,
        "get_archive_service",
        lambda: BiobankArchiveService(db_path=strain_mgr.db_path, storage_dir=storage_dir),
    )

    app = FastAPI()
    app.include_router(biobank_route.router)
    client = TestClient(app)
    return client, strain_mgr, seq_mgr, storage_dir


def test_biobank_matching_route_strictly_forbids_api_server_import() -> None:
    route_path = project_root / "src" / "backend" / "routes" / "biobank_matching.py"
    tree = ast.parse(route_path.read_text(encoding="utf-8"), filename=str(route_path))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            module_name = node.module or ""
            assert "api_server" not in module_name
            for alias in node.names:
                assert alias.name != "api_server"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                assert "api_server" not in alias.name


def test_matching_store_panels_assays_and_od_curve(tmp_path: Path) -> None:
    from src.backend.services.biobank.matching_store import MatchingStore

    store = MatchingStore(db_path=tmp_path / "strain.db")

    panel = store.upsert_panel(
        {
            "name": "Klebsiella Spot Panel 2026",
            "assayMethod": "spot",
            "defaultMetric": "lysis_score",
            "defaultConditions": {"temperature_c": 37, "agar_pct": 0.7},
        }
    )
    assert panel["id"].startswith("panel_")
    assert panel["assay_method"] == "spot"
    assert panel["default_conditions"]["temperature_c"] == 37
    assert len(store.list_panels()) == 1
    assert store.get_panel(panel["id"]) is not None

    batch_res = store.upsert_assays_batch(
        [
            {
                "phageName": "Phi-K1",
                "hostName": "KP-101",
                "hostSpecies": "Klebsiella pneumoniae",
                "spotGrade": "CL",
                "eop": 1.0,
                "condition": {"moi": 0.1},
                "replicateIndex": 1,
                "sourceConnectorId": "conn_1",
                "externalRowKey": "row_1",
            },
            {
                "phage_name": "Phi-K1",
                "host_name": "KP-102",
                "host_species": "Klebsiella pneumoniae",
                "spot_grade": "++",
                "eop": 0.25,
                "replicate_index": 2,
            },
            {
                "phage_name": "Phi-K2",
                "host_name": "KP-101",
                "host_species": "Klebsiella pneumoniae",
                "spot_grade": "±",
                "lysis_score": 3,
            },
        ],
        default_panel_id=panel["id"],
    )
    assert batch_res["inserted_count"] == 3
    assert len(batch_res["items"]) == 3

    # 幂等更新相同 (source_connector_id, external_row_key)
    idem_res = store.upsert_assays_batch(
        [
            {
                "phageName": "Phi-K1",
                "hostName": "KP-101",
                "spotGrade": "++",
                "sourceConnectorId": "conn_1",
                "externalRowKey": "row_1",
            }
        ],
        default_panel_id=panel["id"],
    )
    assert idem_res["updated_count"] == 1
    assert idem_res["items"][0]["id"] == batch_res["items"][0]["id"]
    assert idem_res["items"][0]["lysis_score"] == 3

    assays = store.list_assays(panel_id=panel["id"])
    assert len(assays) == 3
    by_host_102 = store.list_assays(panel_id=panel["id"], host_name="KP-102")
    assert len(by_host_102) == 1
    assert by_host_102[0]["phage_sample_id"] == "ext:Phi-K1"
    assert by_host_102[0]["lysis_score"] == 3

    # 显式传入 lysis_score 优先于 spot_grade 推导
    k2_assays = store.list_assays(phage_sample_id="ext:Phi-K2")
    assert len(k2_assays) == 1
    assert k2_assays[0]["lysis_score"] == 3

    # OD 曲线计算与写回
    updated_assay = store.save_od_curve(
        k2_assays[0]["id"],
        points=[{"t": 0.0, "od": 0.1}, {"t": 2.0, "od": 0.2}, {"t": 4.0, "od": 0.1}],
        control_points=[{"t": 0.0, "od": 0.1}, {"t": 2.0, "od": 0.6}, {"t": 4.0, "od": 0.9}],
    )
    # treated AUC = 0.5*(0.1+0.2)*2 + 0.5*(0.2+0.1)*2 = 0.6
    # control AUC = 0.5*(0.1+0.6)*2 + 0.5*(0.6+0.9)*2 = 2.2
    assert updated_assay["auc_ratio"] == pytest.approx(0.6 / 2.2, rel=1e-4)
    assert updated_assay["growth_inhibition_pct"] == pytest.approx((1.0 - 0.6 / 2.2) * 100.0, rel=1e-3)
    assert updated_assay["od_curve"] is not None

    with pytest.raises(ValueError):
        store.save_od_curve(k2_assays[0]["id"], points=[{"t": 0.0, "od": 0.1}])

    # 删除 panel 且保留测定记录（panel_id 置空）
    assert store.delete_panel(panel["id"], cascade_assays=False) is True
    assert store.get_panel(panel["id"]) is None
    remaining = store.list_assays()
    assert len(remaining) == 3
    assert all(item["panel_id"] is None for item in remaining)

    # 级联删除 panel
    p2 = store.upsert_panel({"name": "Cascade Panel"})
    store.upsert_assays_batch([{"phage_name": "Phi-Z", "host_name": "H-Z", "spot_grade": "+"}], default_panel_id=p2["id"])
    assert store.delete_panel(p2["id"], cascade_assays=True) is True
    assert store.list_assays(panel_id=p2["id"]) == []


def test_matching_store_resolve_and_auto_create_entities(tmp_path: Path) -> None:
    from src.backend.services.biobank.matching_store import MatchingStore
    from src.backend.strain_db import StrainDBManager

    db_file = tmp_path / "strain.db"
    strain_mgr = StrainDBManager(db_path=db_file)
    strain_mgr.save_records_batch(
        [
            {
                "id": "rec_phg_code",
                "name": "Phage Alpha",
                "sampleCode": "PHG-0001",
                "accession": "NC_999001.1",
                "sampleType": "phage",
            },
            {
                "id": "rec_host_acc",
                "name": "KP Reference",
                "sampleCode": "BAC-0002",
                "accession": "CP000123",
                "sampleType": "bacteria",
                "species": "Klebsiella pneumoniae",
            },
            {
                "id": "rec_dup_1",
                "name": "AmbiguousHost",
                "sampleType": "bacteria",
            },
            {
                "id": "rec_dup_2",
                "name": "AmbiguousHost",
                "sampleType": "bacteria",
            },
        ]
    )
    strain_mgr.cleanup()

    store = MatchingStore(db_path=db_file)
    store.upsert_assays_batch(
        [
            # 1) sample_code 大小写不敏感命中 rec_phg_code；accession 命中 rec_host_acc
            {"phage_name": "phg-0001", "host_name": "cp000123", "spot_grade": "+++"},
            # 2) 未建档噬菌体 + 重名歧义宿主
            {"phage_name": "NovelPhage_X", "host_name": "AmbiguousHost", "spot_grade": "++"},
            # 3) 未建档噬菌体 + 未建档宿主
            {"phage_name": "NovelPhage_X", "host_name": "WildHost_9", "host_species": "Escherichia coli", "spot_grade": "+"},
        ]
    )

    resolved = store.resolve_entities()
    assert resolved["auto_linked_count"] == 2
    unresolved_phage_names = {item["phage_name"] for item in resolved["unresolved_phages"]}
    unresolved_host_names = {item["host_name"] for item in resolved["unresolved_hosts"]}
    assert unresolved_phage_names == {"NovelPhage_X"}
    assert unresolved_host_names == {"AmbiguousHost", "WildHost_9"}

    created = store.auto_create_missing_records(
        [
            {"role": "phage", "name": "NovelPhage_X", "species": "Escherichia phage"},
            {"role": "host", "name": "WildHost_9", "species": "Escherichia coli"},
        ]
    )
    assert created["created_count"] == 2
    assert created["updated_assays_count"] >= 3
    for rec in created["records"]:
        assert rec["freezer_id"] is None
        assert rec["box_id"] is None

    assays_x = store.list_assays(host_name="WildHost_9")
    assert len(assays_x) == 1
    assert not assays_x[0]["phage_sample_id"].startswith("ext:")
    assert assays_x[0]["host_strain_id"] is not None


def test_matching_analytics_od_matrix_clustering_and_set_cover(tmp_path: Path) -> None:
    from src.backend.services.biobank.matching_analytics import (
        SPOT_GRADE_TO_SCORE,
        build_matching_matrix,
        compute_coverage_and_set_cover,
        compute_od_curve_metrics,
    )
    from src.backend.services.biobank.matching_store import MatchingStore
    from src.figure_studio.data_bridge import parse_numeric_matrix_csv

    assert SPOT_GRADE_TO_SCORE["CL"] == 5
    assert SPOT_GRADE_TO_SCORE["+++"] == 4
    assert SPOT_GRADE_TO_SCORE["+/-"] == 1
    assert SPOT_GRADE_TO_SCORE["-"] == 0

    # OD 曲线：支持合并格式与乱序时间点，且无对照组时返回 None 绝不编造
    combined_metrics = compute_od_curve_metrics(
        [
            {"time_h": 4.0, "treated_od": 0.2, "control_od": 0.8},
            {"time_h": 0.0, "treated_od": 0.1, "control_od": 0.1},
            {"time_h": 2.0, "treated_od": 0.15, "control_od": 0.45},
        ]
    )
    assert combined_metrics["auc_treated"] == pytest.approx(0.6, rel=1e-5)
    assert combined_metrics["auc_control"] == pytest.approx(1.8, rel=1e-5)
    assert combined_metrics["auc_ratio"] == pytest.approx(1.0 / 3.0, rel=1e-5)
    assert combined_metrics["growth_inhibition_pct"] == pytest.approx(66.6667, rel=1e-3)

    no_ctrl_metrics = compute_od_curve_metrics([{"t": 0.0, "od": 0.2}, {"t": 2.0, "od": 0.4}])
    assert no_ctrl_metrics["auc_treated"] == pytest.approx(0.6, rel=1e-5)
    assert no_ctrl_metrics["auc_control"] is None
    assert no_ctrl_metrics["auc_ratio"] is None
    assert no_ctrl_metrics["growth_inhibition_pct"] is None

    with pytest.raises(ValueError):
        compute_od_curve_metrics([{"t": 0.0, "od": 0.1}])

    store = MatchingStore(db_path=tmp_path / "strain.db")
    # 空库诚实空态
    empty_matrix = build_matching_matrix(store)
    assert empty_matrix["assay_count"] == 0
    assert empty_matrix["row_labels"] == []
    assert empty_matrix["values"] == []
    assert empty_matrix["matrix_csv"] == ""

    empty_cov = compute_coverage_and_set_cover(store)
    assert empty_cov["total_hosts"] == 0
    assert empty_cov["recommended_set"]["steps"] == []

    # 构建可测试复孔聚合 + 聚类 + 贪心集合覆盖的数据集
    # Phage A 覆盖 H1, H2, H3
    # Phage B 覆盖 H1, H4
    # Phage C 覆盖 H2
    # H5 全阴性（难治菌）
    store.upsert_assays_batch(
        [
            {"phage_sample_id": "pA", "phage_name": "Phage_A", "host_name": "H1", "host_species": "K. pneumoniae", "lysis_score": 2, "eop": 0.5, "replicate_index": 1},
            {"phage_sample_id": "pA", "phage_name": "Phage_A", "host_name": "H1", "host_species": "K. pneumoniae", "lysis_score": 4, "eop": 0.9, "replicate_index": 2},
            {"phage_sample_id": "pA", "phage_name": "Phage_A", "host_name": "H2", "host_species": "K. pneumoniae", "lysis_score": 3, "eop": 0.6},
            {"phage_sample_id": "pA", "phage_name": "Phage_A", "host_name": "H3", "host_species": "E. coli", "lysis_score": 4, "eop": 0.8},
            {"phage_sample_id": "pA", "phage_name": "Phage_A", "host_name": "H4", "host_species": "E. coli", "lysis_score": 0, "eop": 0.0},
            {"phage_sample_id": "pA", "phage_name": "Phage_A", "host_name": "H5", "host_species": "K. pneumoniae", "lysis_score": 0, "eop": 0.0},
            {"phage_sample_id": "pB", "phage_name": "Phage_B", "host_name": "H1", "host_species": "K. pneumoniae", "lysis_score": 3, "eop": 0.4},
            {"phage_sample_id": "pB", "phage_name": "Phage_B", "host_name": "H4", "host_species": "E. coli", "lysis_score": 4, "eop": 1.0},
            {"phage_sample_id": "pC", "phage_name": "Phage_C", "host_name": "H2", "host_species": "K. pneumoniae", "lysis_score": 3, "eop": 0.7},
            {"phage_sample_id": "pC", "phage_name": "Phage_C", "host_name": "H5", "host_species": "K. pneumoniae", "lysis_score": 1, "eop": 0.001},
        ]
    )

    m_mean = build_matching_matrix(store, metric="lysis_score", aggregation="mean", cluster_rows=True, cluster_cols=True)
    assert m_mean["assay_count"] == 10
    assert m_mean["row_newick"] is not None and m_mean["row_newick"].endswith(";")
    assert m_mean["col_newick"] is not None and m_mean["col_newick"].endswith(";")
    r_lbls, c_lbls, vals, _, _ = parse_numeric_matrix_csv(m_mean["matrix_csv"])
    assert r_lbls == m_mean["row_labels"]
    assert c_lbls == m_mean["col_labels"]
    assert len(vals) == 3 and len(vals[0]) == 5

    # 验证 max 聚合下 Phage_A 对 H1 为 4，mean 为 3.0
    m_max = build_matching_matrix(store, metric="lysis_score", aggregation="max")
    row_a_idx = m_max["row_ids"].index("pA")
    col_h1_idx = m_max["col_labels"].index("H1")
    assert m_max["values"][row_a_idx][col_h1_idx] == 4

    # 物种过滤
    m_ecoli = build_matching_matrix(store, host_species="E. coli")
    assert set(m_ecoli["col_labels"]) == {"H3", "H4"}

    with pytest.raises(ValueError):
        build_matching_matrix(store, metric="bad_metric")
    with pytest.raises(ValueError):
        build_matching_matrix(store, aggregation="bad_agg")

    # 集合覆盖：Phage_A 覆盖 3 个，第二步 Phage_B 补全 H4 -> 共覆盖 4/5 (80%)，H5 难治
    cov = compute_coverage_and_set_cover(store, min_lysis_score=2, min_eop=0.01)
    assert cov["total_phages"] == 3
    assert cov["total_hosts"] == 5
    assert cov["covered_hosts_count"] == 4
    assert [r["host_name"] for r in cov["refractory_hosts"]] == ["H5"]
    assert cov["recommended_set"]["phage_ids"] == ["pA", "pB"]
    assert cov["recommended_set"]["total_covered"] == 4
    assert cov["recommended_set"]["coverage_pct"] == pytest.approx(80.0, rel=1e-4)


def test_genomic_bridge_readiness_panel_and_wide_export(tmp_path: Path) -> None:
    from src.backend.sequence_db import SequenceDBManager
    from src.backend.services.biobank.genomic_bridge import BiobankGenomicBridge
    from src.backend.services.biobank.matching_store import MatchingStore
    from src.backend.strain_db import StrainDBManager

    strain_db_path = tmp_path / "strain.db"
    seq_db_path = tmp_path / "sequences.db"
    opt_dbs = _seed_optional_analysis_dbs(tmp_path)

    strain_mgr = StrainDBManager(db_path=strain_db_path)
    strain_mgr.save_records_batch(
        [
            {"id": "p1", "name": "Phage_One", "sampleType": "phage", "sequenceType": "WGS"},
            {"id": "p2", "name": "Phage_Two", "sampleType": "phage", "sequenceType": "WGS"},
            {"id": "h1", "name": "Host_One", "sampleType": "bacteria", "species": "K. pneumoniae", "sequenceType": "WGS"},
            {"id": "h2", "name": "Host_Two", "sampleType": "bacteria", "species": "E. coli"},
        ]
    )
    strain_mgr.upsert_analysis_link({"sample_id": "p1", "module": "annotation", "task_id": "anno_p1", "status": "completed"})
    strain_mgr.upsert_analysis_link({"sample_id": "p1", "module": "phage_structure", "task_id": "struct_p1", "status": "completed"})
    strain_mgr.upsert_analysis_link({"sample_id": "h1", "module": "annotation", "task_id": "anno_h1", "status": "completed"})
    strain_mgr.upsert_analysis_link({"sample_id": "h1", "module": "phage_discovery", "task_id": "disc_h1", "status": "completed"})
    strain_mgr.cleanup()

    seq_mgr = SequenceDBManager(db_path=seq_db_path)
    seq_mgr.save_sequence({"id": "s1", "sample_id": "p1", "seq_type": "WGS", "title": "P1", "sequence": "ATGCGC" * 100})
    seq_mgr.save_sequence({"id": "s2", "sample_id": "p2", "seq_type": "WGS", "title": "P2", "sequence": "ATATAT" * 50})
    seq_mgr.save_sequence({"id": "s3", "sample_id": "h1", "seq_type": "WGS", "title": "H1", "sequence": "GCGCGC" * 200})

    store = MatchingStore(db_path=strain_db_path)
    panel = store.upsert_panel({"name": "Wet-Dry Panel"})
    store.upsert_assays_batch(
        [
            {
                "phage_sample_id": "p1",
                "phage_name": "Phage_One",
                "host_strain_id": "h1",
                "host_name": "Host_One",
                "host_species": "K. pneumoniae",
                "spot_grade": "CL",
                "eop": 0.95,
                "moi": 0.1,
            },
            {
                "phage_sample_id": "p2",
                "phage_name": "Phage_Two",
                "host_strain_id": "h2",
                "host_name": "Host_Two",
                "host_species": "E. coli",
                "spot_grade": "+",
                "eop": 0.05,
            },
        ],
        default_panel_id=panel["id"],
    )

    bridge = BiobankGenomicBridge(
        strain_db_path=strain_db_path,
        seq_db_path=seq_db_path,
        annotation_db_path=opt_dbs["annotation"],
        phage_discovery_db_path=opt_dbs["phage_discovery"],
        phage_structure_db_path=opt_dbs["phage_structure"],
    )

    readiness = bridge.get_genomic_readiness(["p1", "p2", "h1", "h2"])
    assert readiness["p1"]["readiness_level"] == "full"
    assert readiness["p1"]["has_wgs"] is True
    assert readiness["p1"]["analysis_links"]["annotation"]["lifestyle"] == "Lytic"
    assert readiness["p1"]["analysis_links"]["annotation"]["checkv_completeness"] == pytest.approx(98.5)
    assert readiness["p1"]["analysis_links"]["phage_structure"]["morphotype"] == "Myoviridae-like"
    assert readiness["p2"]["readiness_level"] == "sequence_only"
    assert readiness["h1"]["readiness_level"] == "full"
    assert readiness["h1"]["analysis_links"]["annotation"]["defense_count"] == 3
    assert readiness["h1"]["analysis_links"]["phage_discovery"]["region_count"] == 2
    assert readiness["h2"]["readiness_level"] == "unsequenced"

    panel_bridge = bridge.get_panel_genomic_bridge(panel_id=panel["id"])
    assert panel_bridge["summary"]["total_pairs"] == 2
    assert panel_bridge["summary"]["both_sequenced_pairs"] == 1
    assert panel_bridge["summary"]["both_full_pairs"] == 1

    exported = bridge.export_wet_dry_dataset(panel_id=panel["id"], fmt="json")
    assert exported["count"] == 2
    expected_cols = {
        "phage_sample_id",
        "phage_name",
        "phage_has_wgs",
        "phage_morphotype",
        "phage_lifestyle",
        "phage_checkv_completeness",
        "host_strain_id",
        "host_name",
        "host_species",
        "host_has_wgs",
        "host_defense_count",
        "lysis_score",
        "spot_grade",
        "eop",
        "growth_inhibition_pct",
        "auc_ratio",
        "moi",
    }
    assert expected_cols.issubset(set(exported["columns"]))
    row_p1 = next(r for r in exported["rows"] if r["phage_sample_id"] == "p1")
    assert row_p1["phage_morphotype"] == "Myoviridae-like"
    assert row_p1["phage_lifestyle"] == "Lytic"
    assert row_p1["phage_checkv_completeness"] == pytest.approx(98.5)
    assert row_p1["host_defense_count"] == 3

    tsv_export = bridge.export_wet_dry_dataset(panel_id=panel["id"], fmt="tsv")
    parsed_tsv = list(csv.DictReader(io.StringIO(tsv_export["content"]), delimiter="\t"))
    assert len(parsed_tsv) == 2


def test_storage_archive_security_and_lifecycle(tmp_path: Path) -> None:
    from src.backend.services.biobank.storage_archive import (
        MAX_ATTACHMENT_BYTES,
        BiobankArchiveService,
    )

    storage_dir = tmp_path / "attachments"
    svc = BiobankArchiveService(db_path=tmp_path / "strain.db", storage_dir=storage_dir)

    # 非法扩展名与实体类型校验
    with pytest.raises(ValueError):
        svc.save_attachment("sample", "smp_1", "payload.exe", b"mz")
    with pytest.raises(ValueError):
        svc.save_attachment("invalid_type", "smp_1", "note.txt", b"ok")
    with pytest.raises(ValueError):
        svc.save_attachment("sample", "smp_1", "big.png", b"a" * (MAX_ATTACHMENT_BYTES + 1))

    # 路径穿越文件名清洗并校验物理落盘在 base_dir 内
    saved = svc.save_attachment("panel", "panel_1", "../../plate_photo.png", b"PNGDATA123", notes="37C 16h")
    assert saved["file_ext"] == ".png"
    assert saved["size_bytes"] == 10
    assert len(saved["sha256"]) == 64

    resolved_path, meta = svc.resolve_attachment_file(saved["id"])
    assert resolved_path.is_file()
    assert resolved_path.resolve().is_relative_to(storage_dir.resolve())
    assert meta["notes"] == "37C 16h"

    # 若数据库中的 relative_path 被恶意篡改越界，二次校验必须拒绝
    evil_outside = tmp_path / "secret.txt"
    evil_outside.write_text("secret", encoding="utf-8")
    with sqlite3.connect(tmp_path / "strain.db") as conn:
        conn.execute("UPDATE biobank_attachments SET relative_path = ? WHERE id = ?", ("../secret.txt", saved["id"]))
        conn.commit()
    with pytest.raises(ValueError):
        svc.resolve_attachment_file(saved["id"])

    # 还原合法路径后删除，且物理文件缺失时不崩溃
    rel_good = resolved_path.relative_to(storage_dir).as_posix()
    with sqlite3.connect(tmp_path / "strain.db") as conn:
        conn.execute("UPDATE biobank_attachments SET relative_path = ? WHERE id = ?", (rel_good, saved["id"]))
        conn.commit()
    resolved_path.unlink()
    assert svc.delete_attachment(saved["id"]) is True
    assert svc.list_attachments(entity_type="panel", entity_id="panel_1") == []


def test_biobank_matching_routes_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, strain_mgr, seq_mgr, _ = _create_isolated_biobank_app(tmp_path, monkeypatch)
    strain_mgr.save_records_batch(
        [
            {"id": "p_rec_1", "name": "Phage_R1", "sampleCode": "PHG-R1", "sampleType": "phage", "sequenceType": "WGS"},
            {"id": "h_rec_1", "name": "Host_R1", "sampleCode": "BAC-R1", "sampleType": "bacteria", "species": "K. pneumoniae"},
        ]
    )
    seq_mgr.save_sequence({"id": "seq_r1", "sample_id": "p_rec_1", "seq_type": "WGS", "title": "R1", "sequence": "ATGC" * 100})

    # 1. Panel CRUD
    create_resp = client.post("/api/biobank/panels", json={"name": "API Panel", "assay_method": "spot"})
    assert create_resp.status_code == 200
    panel_id = create_resp.json()["item"]["id"]

    update_resp = client.put(f"/api/biobank/panels/{panel_id}", json={"name": "API Panel v2", "default_metric": "eop"})
    assert update_resp.status_code == 200
    assert update_resp.json()["item"]["name"] == "API Panel v2"

    list_resp = client.get("/api/biobank/panels")
    assert list_resp.status_code == 200
    assert list_resp.json()["total"] == 1

    # 2. Batch assays + OD curve + matrix + resolve + auto-create + coverage + bridge + export
    batch_resp = client.post(
        "/api/biobank/matching/assays/batch",
        json={
            "default_panel_id": panel_id,
            "items": [
                {"phage_name": "PHG-R1", "host_name": "BAC-R1", "spot_grade": "CL", "eop": 1.0},
                {"phage_name": "Unlinked_Phi", "host_name": "Unlinked_Host", "host_species": "E. coli", "spot_grade": "++", "eop": 0.3},
            ],
        },
    )
    assert batch_resp.status_code == 200
    assays = batch_resp.json()["items"]
    assert len(assays) == 2

    od_resp = client.post(
        "/api/biobank/matching/assays/od-curve",
        json={
            "assay_id": assays[0]["id"],
            "points": [{"t": 0.0, "od": 0.1}, {"t": 2.0, "od": 0.1}],
            "control_points": [{"t": 0.0, "od": 0.1}, {"t": 2.0, "od": 0.5}],
        },
    )
    assert od_resp.status_code == 200
    assert od_resp.json()["item"]["growth_inhibition_pct"] == pytest.approx(66.6667, rel=1e-3)

    resolve_resp = client.post("/api/biobank/matching/entities/resolve", json={"panel_id": panel_id})
    assert resolve_resp.status_code == 200
    assert resolve_resp.json()["auto_linked_count"] == 2
    assert len(resolve_resp.json()["unresolved_phages"]) == 1

    autocreate_resp = client.post(
        "/api/biobank/matching/entities/auto-create",
        json={
            "entities": [
                {"role": "phage", "name": "Unlinked_Phi"},
                {"role": "host", "name": "Unlinked_Host", "species": "E. coli"},
            ]
        },
    )
    assert autocreate_resp.status_code == 200
    assert autocreate_resp.json()["created_count"] == 2

    matrix_resp = client.get(f"/api/biobank/matching/matrix?panel_id={panel_id}&cluster_rows=true&cluster_cols=true")
    assert matrix_resp.status_code == 200
    assert matrix_resp.json()["assay_count"] == 2
    assert matrix_resp.json()["row_newick"] is not None

    cov_resp = client.get(f"/api/biobank/matching/coverage?panel_id={panel_id}")
    assert cov_resp.status_code == 200
    assert cov_resp.json()["total_hosts"] == 2

    bridge_resp = client.get(f"/api/biobank/matching/genomic-bridge?panel_id={panel_id}")
    assert bridge_resp.status_code == 200
    assert bridge_resp.json()["summary"]["total_pairs"] == 2

    export_json = client.get(f"/api/biobank/matching/export/wet-dry?panel_id={panel_id}&fmt=json")
    assert export_json.status_code == 200
    assert export_json.json()["count"] == 2

    export_csv = client.get(f"/api/biobank/matching/export/wet-dry?panel_id={panel_id}&fmt=csv")
    assert export_csv.status_code == 200
    assert "phage_sample_id" in export_csv.text

    # 3. Attachments upload, list, download, delete
    upload_resp = client.post(
        "/api/biobank/attachments/upload",
        data={"entity_type": "panel", "entity_id": panel_id, "notes": "spot image"},
        files={"file": ("spot_plate.png", b"FAKEPNG", "image/png")},
    )
    assert upload_resp.status_code == 200
    att_id = upload_resp.json()["item"]["id"]

    att_list = client.get(f"/api/biobank/attachments?entity_type=panel&entity_id={panel_id}")
    assert att_list.status_code == 200
    assert att_list.json()["total"] == 1

    att_file = client.get(f"/api/biobank/attachments/{att_id}/file")
    assert att_file.status_code == 200
    assert att_file.content == b"FAKEPNG"

    att_del = client.delete(f"/api/biobank/attachments/{att_id}")
    assert att_del.status_code == 200
    assert att_del.json()["success"] is True

    del_panel = client.delete(f"/api/biobank/panels/{panel_id}?cascade_assays=true")
    assert del_panel.status_code == 200
    assert del_panel.json()["success"] is True


def test_coverage_and_genomic_bridge_species_classification(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """按宿主种属分类返回覆盖率明细，且支持仅统计单一种属的覆盖率与测序进度。"""
    from src.backend.services.biobank.matching_analytics import compute_coverage_and_set_cover
    from src.backend.services.biobank.matching_store import MatchingStore

    client, strain_mgr, seq_mgr, _storage = _create_isolated_biobank_app(tmp_path, monkeypatch)

    strain_mgr.save_records_batch(
        [
            {
                "id": "rec_p_sp1",
                "name": "SMPS0001",
                "sampleCode": "SMPS0001",
                "species": "沙门氏菌噬菌体",
                "sampleType": "Phage",
                "sequenceType": "WGS",
            },
            {
                "id": "rec_h_sm1",
                "name": "SMBS0001",
                "sampleCode": "SMBS0001",
                "species": "沙门氏菌",
                "sampleType": "Bacteria",
                "sequenceType": "WGS",
            },
        ]
    )
    seq_mgr.save_sequence(
        {
            "id": "seq_p_sp1",
            "sample_id": "rec_p_sp1",
            "title": "SMPS0001_wgs",
            "seq_type": "WGS",
            "sequence": "ATGCGTACGT" * 20,
        }
    )
    seq_mgr.save_sequence(
        {
            "id": "seq_h_sm1",
            "sample_id": "rec_h_sm1",
            "title": "SMBS0001_wgs",
            "seq_type": "WGS",
            "sequence": "ATGCGTACGT" * 20,
        }
    )

    store = MatchingStore(db_path=strain_mgr.db_path)
    store.upsert_assays_batch(
        [
            {"phage_sample_id": "rec_p_sp1", "phage_name": "SMPS0001", "host_strain_id": "rec_h_sm1", "host_name": "SMBS0001", "host_species": "沙门氏菌", "spot_grade": "CL", "lysis_score": 5},
            {"phage_sample_id": "rec_p_sp1", "phage_name": "SMPS0001", "host_name": "SMBS0002", "host_species": "沙门氏菌", "spot_grade": "++", "lysis_score": 3},
            {"phage_sample_id": "rec_p_sp1", "phage_name": "SMPS0001", "host_name": "SMBS0003", "host_species": "沙门氏菌", "spot_grade": "-", "lysis_score": 0},
            {"phage_name": "HJPV0001", "host_name": "HJBV0001", "host_species": "副溶血弧菌", "spot_grade": "+++", "lysis_score": 4},
            {"phage_name": "HJPV0001", "host_name": "HJBV0002", "host_species": "副溶血弧菌", "spot_grade": "-", "lysis_score": 0},
        ]
    )

    all_report = compute_coverage_and_set_cover(store)
    assert all_report["available_species"] == ["副溶血弧菌", "沙门氏菌"]
    by_sp = {item["species"]: item for item in all_report["species_breakdown"]}
    assert set(by_sp.keys()) == {"沙门氏菌", "副溶血弧菌"}
    assert by_sp["沙门氏菌"]["total_hosts"] == 3
    assert by_sp["沙门氏菌"]["covered_hosts_count"] == 2
    assert by_sp["沙门氏菌"]["coverage_pct"] == pytest.approx(66.67, rel=1e-2)
    assert by_sp["沙门氏菌"]["positive_assays"] == 2
    assert by_sp["沙门氏菌"]["total_assays"] == 3
    assert by_sp["副溶血弧菌"]["total_hosts"] == 2
    assert by_sp["副溶血弧菌"]["covered_hosts_count"] == 1
    assert by_sp["副溶血弧菌"]["coverage_pct"] == pytest.approx(50.0, rel=1e-2)

    sm_resp = client.get("/api/biobank/matching/coverage?host_species=沙门氏菌")
    assert sm_resp.status_code == 200
    sm_data = sm_resp.json()
    assert sm_data["host_species"] == "沙门氏菌"
    assert sm_data["total_hosts"] == 3
    assert sm_data["covered_hosts_count"] == 2
    assert sm_data["available_species"] == ["副溶血弧菌", "沙门氏菌"]
    assert len(sm_data["species_breakdown"]) == 2

    bridge_resp = client.get("/api/biobank/matching/genomic-bridge?host_species=沙门氏菌")
    assert bridge_resp.status_code == 200
    bridge_data = bridge_resp.json()
    assert bridge_data["host_species"] == "沙门氏菌"
    assert bridge_data["summary"]["total_hosts"] == 3
    assert bridge_data["summary"]["sequenced_hosts"] == 1
    assert bridge_data["summary"]["total_phages"] == 1
    assert bridge_data["summary"]["sequenced_phages"] == 1


    strain_mgr.cleanup()
