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
