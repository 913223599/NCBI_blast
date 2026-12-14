# -*- coding: utf-8 -*-
"""配型矩阵/覆盖度的属表与多物种过滤测试。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

project_root = Path(__file__).resolve().parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

pytestmark = pytest.mark.offline


def _seed(store) -> None:
    store.upsert_assays_batch(
        [
            {
                "phage_sample_id": "p1",
                "phage_name": "SMPS0001",
                "host_strain_id": "h1",
                "host_name": "SMBS0001",
                "host_species": "沙门氏菌",
                "spot_grade": "++",
                "lysis_score": 3,
            },
            {
                "phage_sample_id": "p1",
                "phage_name": "SMPS0001",
                "host_strain_id": "h2",
                "host_name": "SMBS0002",
                "host_species": "沙门氏菌",
                "spot_grade": "-",
                "lysis_score": 0,
            },
            {
                "phage_sample_id": "p2",
                "phage_name": "SMPS0002",
                "host_strain_id": "h3",
                "host_name": "SMBS0003",
                "host_species": "肠道沙门氏菌",
                "spot_grade": "+++",
                "lysis_score": 4,
            },
        ]
    )


def test_matrix_supports_multi_species_filter_and_genus_metadata(tmp_path: Path) -> None:
    from src.backend.services.biobank.matching_analytics import build_matching_matrix
    from src.backend.services.biobank.matching_store import MatchingStore

    store = MatchingStore(db_path=tmp_path / "strain.db")
    _seed(store)

    full = build_matching_matrix(store)
    assert full["available_species"] == ["沙门氏菌", "肠道沙门氏菌"]
    assert full["species_genera"]["沙门氏菌"] == "SMBS"
    assert full["species_host_counts"]["沙门氏菌"] == 2

    only_one = build_matching_matrix(store, host_species="沙门氏菌")
    assert len(only_one["col_ids"]) == 2

    both = build_matching_matrix(store, host_species="沙门氏菌,肠道沙门氏菌")
    assert len(both["col_ids"]) == 3
    assert both["species_genera"]["肠道沙门氏菌"] == "SMBS"


def test_coverage_supports_multi_species_and_exposes_genus(tmp_path: Path) -> None:
    from src.backend.services.biobank.matching_analytics import compute_coverage_and_set_cover

    store = None
    from src.backend.services.biobank.matching_store import MatchingStore

    store = MatchingStore(db_path=tmp_path / "strain.db")
    _seed(store)

    report = compute_coverage_and_set_cover(store, host_species="肠道沙门氏菌,沙门氏菌")
    assert report["total_hosts"] == 3
    assert report["species_genera"]["沙门氏菌"] == "SMBS"
    genera = {row["species"]: row["genus_code"] for row in report["species_breakdown"]}
    assert genera["肠道沙门氏菌"] == "SMBS"

    filtered = compute_coverage_and_set_cover(store, host_species="肠道沙门氏菌")
    assert filtered["total_hosts"] == 1

def test_matrix_sorts_rows_and_columns_naturally_without_clustering(tmp_path: Path) -> None:
    from src.backend.services.biobank.matching_analytics import build_matching_matrix
    from src.backend.services.biobank.matching_store import MatchingStore

    store = MatchingStore(db_path=tmp_path / "strain.db")
    store.upsert_assays_batch(
        [
            {
                "phage_sample_id": "p10",
                "phage_name": "SMPS0010",
                "host_strain_id": "h10",
                "host_name": "SMBS0010",
                "host_species": "沙门氏菌",
                "spot_grade": "++",
                "lysis_score": 3,
            },
            {
                "phage_sample_id": "p2",
                "phage_name": "SMPS0002",
                "host_strain_id": "h2",
                "host_name": "SMBS0002",
                "host_species": "沙门氏菌",
                "spot_grade": "++",
                "lysis_score": 3,
            },
            {
                "phage_sample_id": "p1",
                "phage_name": "SMPS0001",
                "host_strain_id": "h1",
                "host_name": "SMBS0001",
                "host_species": "肠道沙门氏菌",
                "spot_grade": "-",
                "lysis_score": 0,
            },
        ]
    )

    matrix = build_matching_matrix(store)
    assert matrix["row_labels"] == ["SMPS0001", "SMPS0002", "SMPS0010"]
    assert matrix["col_labels"] == ["SMBS0001", "SMBS0002", "SMBS0010"]
    # 值仍与排序后的行列对齐
    assert matrix["values"][0][0] == 0
    assert matrix["values"][2][2] == 3

def test_row_clustering_reorders_on_distinct_profiles(tmp_path: Path) -> None:
    """行聚类应按裂解谱重排噬菌体行（与自然顺序不同），并返回 Newick。"""
    from src.backend.services.biobank.matching_analytics import build_matching_matrix
    from src.backend.services.biobank.matching_store import MatchingStore

    store = MatchingStore(db_path=tmp_path / "strain.db")
    patterns = {
        "p1": [5, 5, 0, 0],
        "p2": [0, 0, 5, 5],
        "p3": [5, 0, 5, 0],
    }
    items = []
    for pid, values in patterns.items():
        for idx, value in enumerate(values):
            items.append(
                {
                    "phage_sample_id": pid,
                    "phage_name": pid.upper(),
                    "host_strain_id": f"h{idx}",
                    "host_name": f"H{idx}",
                    "host_species": "种A",
                    "lysis_score": value,
                    "spot_grade": "CL" if value == 5 else "-",
                }
            )
    store.upsert_assays_batch(items)

    plain = build_matching_matrix(store)
    clustered = build_matching_matrix(store, cluster_rows=True)
    assert clustered["row_newick"]
    assert clustered["row_labels"] != plain["row_labels"]
    assert set(clustered["row_labels"]) == set(plain["row_labels"])
    # 行重排后数值跟随标签对齐：P2 的整行应全为 5/5 在后两列
    p2_idx = clustered["row_labels"].index("P2")
    assert clustered["values"][p2_idx] == [0, 0, 5, 5]


def test_species_genus_uses_standard_code_majority_and_ignores_free_text_prefix(tmp_path: Path) -> None:
    """外源自由命名不应被截取前 2-6 字母冒充属码，同物种应按有效标准属码众数归类。"""
    from src.backend.services.biobank.matching_analytics import build_matching_matrix, compute_coverage_and_set_cover
    from src.backend.services.biobank.matching_store import MatchingStore

    store = MatchingStore(db_path=tmp_path / "strain.db")
    store.upsert_assays_batch(
        [
            {"phage_sample_id": "p1", "phage_name": "P1", "host_name": "Vibrio-01", "host_species": "副溶血弧菌", "lysis_score": 3},
            {"phage_sample_id": "p1", "phage_name": "P1", "host_name": "HJBV0001", "host_species": "副溶血弧菌", "lysis_score": 4},
            {"phage_sample_id": "p1", "phage_name": "P1", "host_name": "HJBV0002", "host_species": "副溶血弧菌", "lysis_score": 5},
            {"phage_sample_id": "p1", "phage_name": "P1", "host_name": "Ecoli-K12", "host_species": "大肠杆菌", "lysis_score": 2},
        ]
    )

    matrix = build_matching_matrix(store)
    assert matrix["species_genera"]["副溶血弧菌"] == "HJBV"
    assert matrix["species_genera"]["大肠杆菌"] == "其他"

    cov = compute_coverage_and_set_cover(store)
    assert cov["species_genera"]["副溶血弧菌"] == "HJBV"
    assert cov["species_genera"]["大肠杆菌"] == "其他"


def test_species_filter_handles_species_names_containing_commas(tmp_path: Path) -> None:
    """包含英文逗号的物种名在单选与 JSON 数组多选下均应精确命中。"""
    import json

    from src.backend.services.biobank.matching_analytics import build_matching_matrix, compute_coverage_and_set_cover
    from src.backend.services.biobank.matching_store import MatchingStore

    store = MatchingStore(db_path=tmp_path / "strain.db")
    sp_comma = "Vibrio sp., strain X"
    store.upsert_assays_batch(
        [
            {"phage_sample_id": "p1", "phage_name": "P1", "host_name": "HJBV0001", "host_species": sp_comma, "lysis_score": 5},
            {"phage_sample_id": "p1", "phage_name": "P1", "host_name": "SMBS0001", "host_species": "沙门氏菌", "lysis_score": 4},
            {"phage_sample_id": "p1", "phage_name": "P1", "host_name": "QDBA0001", "host_species": "嗜水气单胞菌", "lysis_score": 3},
        ]
    )

    single = build_matching_matrix(store, host_species=sp_comma)
    assert single["col_labels"] == ["HJBV0001"]

    multi_json = json.dumps([sp_comma, "沙门氏菌"], ensure_ascii=False)
    multi = build_matching_matrix(store, host_species=multi_json)
    assert set(multi["col_labels"]) == {"HJBV0001", "SMBS0001"}

    cov = compute_coverage_and_set_cover(store, host_species=multi_json)
    assert cov["total_hosts"] == 2

