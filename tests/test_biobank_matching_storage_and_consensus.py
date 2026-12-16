from __future__ import annotations

import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest

pytestmark = pytest.mark.offline

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


def test_normalize_assay_date_strips_midnight_timestamp_on_write(tmp_path: Path) -> None:
    from src.backend.services.biobank.matching_store import MatchingStore, normalize_assay_date

    assert normalize_assay_date("2026-10-15 00:00:00") == "2026-10-15"
    assert normalize_assay_date("2026-10-15T00:00:00.000Z") == "2026-10-15"
    assert normalize_assay_date("2026/10/5") == "2026-10-05"
    assert normalize_assay_date("") is None

    store = MatchingStore(db_path=tmp_path / "strain.db")
    res = store.upsert_assays_batch(
        [
            {
                "phage_sample_id": "p1",
                "phage_name": "SMPS0001",
                "host_strain_id": "h1",
                "host_name": "SMBS0001",
                "host_species": "肠道沙门氏菌",
                "spot_grade": "++",
                "lysis_score": 3,
                "assay_date": "2026-10-15 00:00:00",
            }
        ]
    )
    assert res["count"] == 1
    assert res["items"][0]["assay_date"] == "2026-10-15"


def test_upsert_exact_duplicate_guard_and_safe_cleanup_with_outbox(tmp_path: Path) -> None:
    from src.backend.services.biobank.matching_store import MatchingStore
    from src.backend.services.cloud_db import outbox_store, row_mapper

    db_path = tmp_path / "strain.db"
    store = MatchingStore(db_path=db_path)

    # 1. 同一等价测定重复写入（无不同 external_row_key，但日期分别带/不带 00:00:00）
    first = store.upsert_assays_batch(
        [
            {
                "phage_sample_id": "p1",
                "phage_name": "SMPS0001",
                "host_strain_id": "h1",
                "host_name": "SMBS0001",
                "host_species": "肠道沙门氏菌",
                "assay_type": "spot",
                "spot_grade": "-",
                "lysis_score": 0,
                "replicate_index": 1,
                "assay_date": "2026-10-15 00:00:00",
            }
        ]
    )
    second = store.upsert_assays_batch(
        [
            {
                "phage_sample_id": "p1",
                "phage_name": "SMPS0001",
                "host_strain_id": "h1",
                "host_name": "SMBS0001",
                "host_species": "肠道沙门氏菌",
                "assay_type": "spot",
                "spot_grade": "-",
                "lysis_score": 0,
                "replicate_index": 1,
                "assay_date": "2026-10-15",
            }
        ]
    )
    assert first["items"][0]["id"] == second["items"][0]["id"]
    assert len(store.list_assays(limit=100)) == 1

    # 2. 模拟历史遗留精确重复行（一条带 plate_id，一条为无板孔冗余导入，一条为不同复测结果不可删除）
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            """
            INSERT INTO phage_host_assays (
                id, phage_sample_id, phage_name, host_strain_id, host_name, host_species,
                assay_type, spot_grade, lysis_score, replicate_index, assay_date,
                plate_id, well_label, external_row_key, is_verified, created_at, updated_at
            ) VALUES
            ('asy_dup_plain_1', 'p2', 'SMPS0002', 'h2', 'SMBS0002', '沙门氏菌',
             'spot', '+++', 4, 1, '2026-10-10 00:00:00', NULL, NULL, 'conn1::SMPS0002::SMBS0002', 1, '2026-10-10T10:00:00', '2026-10-10T10:00:00'),
            ('asy_dup_plate_keep', 'p2', 'SMPS0002', 'h2', 'SMBS0002', '沙门氏菌',
             'spot', '+++', 4, 1, '2026-10-10', 'plt_001', 'A1', 'conn1::SMPS0002::SMBS0002::2026-10-10', 1, '2026-10-11T10:00:00', '2026-10-11T10:00:00'),
            ('asy_dup_plain_3', 'p2', 'SMPS0002', 'h2', 'SMBS0002', '沙门氏菌',
             'spot', '+++', 4, 1, '2026-10-10', NULL, NULL, 'conn1::SMPS0002::SMBS0002::extra', 1, '2026-10-12T10:00:00', '2026-10-12T10:00:00'),
            ('asy_diff_grade_keep', 'p2', 'SMPS0002', 'h2', 'SMBS0002', '沙门氏菌',
             'spot', '+', 2, 1, '2026-11-01', NULL, NULL, 'conn1::SMPS0002::SMBS0002::2026-11-01', 1, '2026-11-01T10:00:00', '2026-11-01T10:00:00')
            """
        )
        conn.commit()

    preview = store.deduplicate_exact_assays(dry_run=True)
    assert preview["dry_run"] is True
    assert preview["duplicate_groups"] == 1
    assert preview["deleted_count"] == 2
    assert set(preview["deleted_ids"]) == {"asy_dup_plain_1", "asy_dup_plain_3"}
    assert preview["kept_ids"] == ["asy_dup_plate_keep"]

    result = store.deduplicate_exact_assays(dry_run=False)
    assert result["dry_run"] is False
    assert result["deleted_count"] == 2
    remaining = {row["id"]: row for row in store.list_assays(limit=100)}
    assert "asy_dup_plate_keep" in remaining
    assert "asy_diff_grade_keep" in remaining
    assert "asy_dup_plain_1" not in remaining
    assert "asy_dup_plain_3" not in remaining
    # 顺便把保留主记录的 00:00:00 日期格式规整或保持干净
    assert remaining["asy_dup_plate_keep"]["plate_id"] == "plt_001"

    # 验证 deleted_ids 已进入 TiDB Outbox 删除墓碑
    outbox_store.ensure_outbox_schema(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        del_rows = conn.execute(
            "SELECT entity_id, operation FROM sync_outbox WHERE db_target = 'viral' AND table_name = 'phage_host_assays' AND operation = 'delete'"
        ).fetchall()
    expected_del_cloud_ids = {
        row_mapper.make_assay_id("conn1::SMPS0002::SMBS0002"),
        row_mapper.make_assay_id("conn1::SMPS0002::SMBS0002::extra"),
    }
    assert expected_del_cloud_ids.issubset({str(r["entity_id"]) for r in del_rows})


def test_unified_pair_consensus_across_sheet_matrix_coverage_and_lysis_links(tmp_path: Path) -> None:
    from src.backend.services.biobank.matching_analytics import (
        compute_coverage_and_set_cover,
        resolve_pair_consensus,
    )
    from src.backend.services.biobank.matching_sheet_sync import _build_matrix_sheet_grid
    from src.backend.services.biobank.matching_store import MatchingStore

    db_path = tmp_path / "strain.db"
    store = MatchingStore(db_path=db_path)

    # 先测：2026-10-01 强阳性 +++ (4)；后复测：2026-12-01 阴性 - (0)
    # 另一组同日复测但等级一致：SMPS0001 x SMBS0002 (2026-12-01 两孔 ++ with halo & turbid)
    store.upsert_assays_batch(
        [
            {
                "phage_sample_id": "p1",
                "phage_name": "SMPS0001",
                "host_strain_id": "h1",
                "host_name": "SMBS0001",
                "host_species": "肠道沙门氏菌",
                "spot_grade": "+++",
                "lysis_score": 4,
                "assay_date": "2026-10-01",
                "replicate_index": 1,
                "is_verified": 1,
                "condition_json": json.dumps({"has_halo": True}, ensure_ascii=False),
            },
            {
                "phage_sample_id": "p1",
                "phage_name": "SMPS0001",
                "host_strain_id": "h1",
                "host_name": "SMBS0001",
                "host_species": "肠道沙门氏菌",
                "spot_grade": "-",
                "lysis_score": 0,
                "assay_date": "2026-12-01",
                "replicate_index": 1,
                "is_verified": 1,
            },
            {
                "phage_sample_id": "p1",
                "phage_name": "SMPS0001",
                "host_strain_id": "h2",
                "host_name": "SMBS0002",
                "host_species": "肠道沙门氏菌",
                "spot_grade": "++",
                "lysis_score": 3,
                "assay_date": "2026-12-01",
                "replicate_index": 1,
                "is_verified": 1,
                "condition_json": json.dumps({"has_halo": True, "is_turbid": True}, ensure_ascii=False),
            },
        ]
    )

    all_rows = store.list_assays(limit=100)
    h1_rows = [r for r in all_rows if r["host_name"] == "SMBS0001"]
    c1 = resolve_pair_consensus(h1_rows)
    assert c1["spot_grade"] == "-"
    assert c1["lysis_score"] == 0
    assert c1["is_positive"] is False
    assert c1["assay_count"] == 2
    assert c1["has_conflict"] is True
    assert c1["latest_assay_date"] == "2026-12-01"
    assert c1["max_lysis_score"] == 4

    h2_rows = [r for r in all_rows if r["host_name"] == "SMBS0002"]
    c2 = resolve_pair_consensus(h2_rows)
    assert c2["spot_grade"] == "++"
    assert c2["lysis_score"] == 3
    assert c2["has_halo"] is True
    assert c2["is_turbid"] is True
    assert c2["has_conflict"] is False

    # 1. 在线矩阵导出网格也采纳最新复测结论（SMBS0001 为 "-" 而非历史最高 "+++"，SMBS0002 含标记 "++(H,T)"）
    headers, grid_rows = _build_matrix_sheet_grid(all_rows, {}, {})
    idx_h1 = headers.index("SMBS0001")
    idx_h2 = headers.index("SMBS0002")
    assert grid_rows[0][idx_h1] == "-"
    assert grid_rows[0][idx_h2] == "++(H,T)"

    # 2. 覆盖率统计：SMBS0001 最新复测已转阴，故仅覆盖 SMBS0002（1/2 = 50%）
    cov = compute_coverage_and_set_cover(store, min_lysis_score=2)
    assert cov["covered_hosts_count"] == 1
    assert cov["coverage_pct"] == 50.0
    assert [h["host_name"] for h in cov["refractory_hosts"]] == ["SMBS0001"]

    # 3. 双向裂解关联与全库摘要均与最新共识一致：SMBS0001 最新复测转阴 "-"，p1 仅裂解 1 株有效宿主
    links = store.list_lysis_links("p1")
    assert links["positive_as_phage_count"] == 1
    assert links["non_lytic_as_phage_count"] == 1
    by_host = {item["host_strain_id"]: item for item in links["as_phage"]}
    assert by_host["h1"]["spot_grade"] == "-"
    assert by_host["h1"]["is_lytic"] is False
    assert by_host["h1"]["has_conflict"] is True
    assert by_host["h1"]["assay_count"] == 2
    assert by_host["h2"]["spot_grade"] == "++"
    assert by_host["h2"]["has_halo"] is True
    assert by_host["h2"]["is_turbid"] is True

    summary = store.get_lysis_link_summary()
    assert summary["total_links"] == 1
    assert summary["as_phage"].get("p1") == 1
