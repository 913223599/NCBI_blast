# -*- coding: utf-8 -*-
"""配型板录入数据与在线表格回流（拉取）的去重与溯源保护测试。"""
from __future__ import annotations

import math
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

project_root = Path(__file__).resolve().parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

pytestmark = pytest.mark.offline


def _layout(count: int) -> Dict[str, Any]:
    side = int(math.ceil(math.sqrt(count)))
    points: List[Dict[str, Any]] = []
    for idx in range(count):
        row, col = divmod(idx, side)
        points.append(
            {
                "label": f"{chr(65 + row)}{col + 1}",
                "index": idx,
                "row": row,
                "col": col,
                "x": 0.1 + (col + 0.5) / side * 0.8,
                "y": 0.1 + (row + 0.5) / side * 0.8,
            }
        )
    return {"shape": "square", "points": points}


def _build_pipeline(tmp_path: Path):
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.strain_db import StrainDBManager

    db_path = tmp_path / "strain.db"
    StrainDBManager(db_path=db_path)
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=BiobankSecretStore(tmp_path / ".secrets.json"),
        plugin_manager=ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins"),
        snapshots_dir=tmp_path / "snapshots",
    )
    return pipeline, db_path


def _seed_plate_experiment(db_path: Path, panel_name: str, host_code: str, phage_codes: List[str], grade: str):
    from src.backend.services.biobank.matching_plates import generate_plates, submit_readings
    from src.backend.services.biobank.matching_store import MatchingStore

    store = MatchingStore(db_path=db_path)
    panel = store.upsert_panel({"name": panel_name})
    result = generate_plates(
        store,
        panel["id"],
        {
            "hosts": [{"id": f"h_{panel_name}", "name": host_code}],
            "phages": [{"id": f"p_{code}", "name": code} for code in phage_codes],
            "layout": _layout(len(phage_codes)),
            "experiment_code": "E1209",
        },
    )
    plate_id = result["plates"][0]["id"]
    detail = store.get_plate(plate_id)
    assert detail is not None
    submit_readings(
        store,
        plate_id,
        [{"well_label": well["well_label"], "spot_grade": grade} for well in detail["wells"]],
    )
    assays = store.list_assays(panel_id=panel["id"])
    return panel["id"], plate_id, assays


def _pull_row(
    panel_name: str,
    host_code: str,
    phage_code: str,
    *,
    grade: str,
    score: int,
    replicate_index: int = 1,
) -> Dict[str, Any]:
    return {
        "phage_code": phage_code,
        "phage_name": phage_code,
        "host_code": host_code,
        "host_name": host_code,
        "host_species": "Klebsiella pneumoniae",
        "assay_type": "spot",
        "spot_grade": grade,
        "lysis_score": score,
        "eop": None,
        "plaque_diameter_mm": None,
        "halo_diameter_mm": None,
        "moi": None,
        "replicate_index": replicate_index,
        "assay_date": "2026-12-09",
        "operator": "Op",
        "notes": None,
        "panel_name": panel_name,
        "external_row_key": f"{panel_name}::{phage_code}::{host_code}::{replicate_index}",
    }


def test_pull_updates_plate_linked_assay_without_duplicate(tmp_path: Path) -> None:
    """在线表回流应命中板录入的同一条测定，而不是新增重复记录。"""
    from src.backend.services.biobank.matching_store import MatchingStore

    pipeline, db_path = _build_pipeline(tmp_path)
    panel_id, plate_id, assays = _seed_plate_experiment(
        db_path, "在线回流实验", "HJBV0001", ["HJV0001", "HJV0002"], "++"
    )
    assert len(assays) == 2
    target = next(a for a in assays if a["phage_name"] == "HJV0001")

    conn = pipeline._connect()
    rows = [_pull_row("在线回流实验", "HJBV0001", "HJV0001", grade="+++", score=4)]
    # 不显式传 panel_id，靠「所属面板」列解析，模拟连接器自动同步
    items, counts = pipeline._classify_assay_diff(conn, rows, None)
    assert counts["conflict"] == 1 and counts["new"] == 0
    assert items[0][0] == "conflict" and items[0][1] == target["id"]

    inserted, updated, _conflict, _skipped, _deleted, _guard = pipeline._apply_matching_assays(
        conn,
        items,
        "overwrite_remote",
        "conn_online",
        None,
        "2026-12-09T10:00:00",
        mark_missing_for_connector=False,
    )
    assert (inserted, updated) == (0, 1)
    conn.commit()

    after = MatchingStore(db_path=db_path).list_assays(panel_id=panel_id)
    assert len(after) == 2  # 未新增重复记录
    updated_row = next(a for a in after if a["id"] == target["id"])
    assert updated_row["spot_grade"] == "+++"
    assert updated_row["plate_id"] == plate_id
    assert updated_row["well_label"] == target["well_label"]
    assert updated_row["source_type"] == "manual"  # 板数据不被改写成连接器数据


def test_pull_does_not_cross_match_other_experiment(tmp_path: Path) -> None:
    """同一「宿主 + 噬菌体」在不同实验各有一块板时，回流只能命中本实验的板读数。"""
    pipeline, db_path = _build_pipeline(tmp_path)
    panel_a, _plate_a, assays_a = _seed_plate_experiment(
        db_path, "实验A", "HJBV0001", ["HJV0001"], "++"
    )
    panel_b, _plate_b, assays_b = _seed_plate_experiment(
        db_path, "实验B", "HJBV0001", ["HJV0001"], "CL"
    )
    assert panel_a != panel_b

    conn = pipeline._connect()
    rows = [_pull_row("实验A", "HJBV0001", "HJV0001", grade="+", score=2)]
    items, _counts = pipeline._classify_assay_diff(conn, rows, None)
    assert items[0][0] == "conflict"
    assert items[0][1] == assays_a[0]["id"]
    assert items[0][1] != assays_b[0]["id"]


def test_ambiguous_duplicate_rows_are_skipped_not_inserted(tmp_path: Path) -> None:
    """同一实验内出现重复的「宿主 + 噬菌体 + 复孔」时，回流跳过并计数，避免再制造重复。"""
    from src.backend.services.biobank.matching_store import MatchingStore

    pipeline, db_path = _build_pipeline(tmp_path)
    panel_id, _plate_id, assays = _seed_plate_experiment(
        db_path, "重复实验", "HJBV0001", ["HJV0001"], "++"
    )
    store = MatchingStore(db_path=db_path)
    store.upsert_assays_batch(
        [
            {
                "phage_sample_id": assays[0]["phage_sample_id"],
                "phage_name": "HJV0001",
                "host_strain_id": assays[0]["host_strain_id"],
                "host_name": "HJBV0001",
                "spot_grade": "CL",
                "replicate_index": 1,
            }
        ],
        default_panel_id=panel_id,
    )
    assert len(store.list_assays(panel_id=panel_id)) == 2

    conn = pipeline._connect()
    rows = [_pull_row("重复实验", "HJBV0001", "HJV0001", grade="+++", score=4)]
    items, counts = pipeline._classify_assay_diff(conn, rows, None)
    assert counts["ambiguous_duplicate"] == 1
    assert items[0][0] == "skip"

    inserted, _updated, _conflict, skipped, _deleted, _guard = pipeline._apply_matching_assays(
        conn,
        items,
        "overwrite_remote",
        "conn_online",
        None,
        "2026-12-09T10:00:00",
        mark_missing_for_connector=False,
    )
    conn.commit()
    assert (inserted, skipped) == (0, 1)
    assert len(MatchingStore(db_path=db_path).list_assays(panel_id=panel_id)) == 2


def test_online_sync_ignores_void_plate_assays_during_diff(tmp_path: Path) -> None:
    """作废板中的历史读数不参与在线回流去重比对，避免作废重做后触发 ambiguous_duplicate。"""
    from src.backend.services.biobank.matching_plates import set_plate_void
    from src.backend.services.biobank.matching_store import MatchingStore

    pipeline, db_path = _build_pipeline(tmp_path)
    panel_id, plate_id, assays = _seed_plate_experiment(
        db_path, "作废重做实验", "HJBV0001", ["HJV0001"], "++"
    )
    store = MatchingStore(db_path=db_path)
    set_plate_void(store, plate_id, notes="重做前旧板")
    # 新录一条有效测定
    store.upsert_assays_batch(
        [
            {
                "phage_sample_id": assays[0]["phage_sample_id"],
                "phage_name": "HJV0001",
                "host_strain_id": assays[0]["host_strain_id"],
                "host_name": "HJBV0001",
                "spot_grade": "+",
                "replicate_index": 1,
            }
        ],
        default_panel_id=panel_id,
    )

    conn = pipeline._connect()
    rows = [_pull_row("作废重做实验", "HJBV0001", "HJV0001", grade="CL", score=5)]
    items, counts = pipeline._classify_assay_diff(conn, rows, panel_id)
    assert counts["ambiguous_duplicate"] == 0
    assert counts["conflict"] == 1
    assert items[0][0] == "conflict"
    conn.close()

