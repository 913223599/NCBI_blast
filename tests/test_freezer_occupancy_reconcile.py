# -*- coding: utf-8 -*-
"""冻存盒孔位占用缓存与 records 事实源校准测试。

覆盖场景：记录被删除后 freezers.structure 残留的孤儿占用标记，
导致批量保藏工作台误报“目标盒内孔位已被占用”。
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List

import pytest

pytestmark = pytest.mark.offline

_FREEZER_ID = "frz_y"
_BOX_ID = "pbox_ybbb_aa"
_BOX_NAME = "YBBB-AA"


def _slot_label(index: int) -> str:
    return f"{index:02d}" if index < 100 else str(index)


def _make_positions(occupied: Dict[str, str]) -> List[Dict[str, Any]]:
    positions: List[Dict[str, Any]] = []
    for index in range(1, 101):
        label = _slot_label(index)
        entry: Dict[str, Any] = {
            "row": (index - 1) // 10,
            "col": (index - 1) % 10 + 1,
            "label": label,
            "occupied": label in occupied,
        }
        if label in occupied:
            entry["sampleId"] = occupied[label]
        positions.append(entry)
    return positions


def _seed_frozen_box(db_path: Path) -> None:
    """构造 YBBB-AA 盒：01~36 由 12 条记录占用，37~42 孤儿子记录残留占用。"""
    from src.backend.strain_db import StrainDBManager

    StrainDBManager(db_path).cleanup()

    occupied: Dict[str, str] = {}
    records: List[tuple] = []
    for serial in range(1, 13):
        record_id = f"rec_{serial:02d}"
        start = (serial - 1) * 3 + 1
        for offset in range(3):
            occupied[_slot_label(start + offset)] = record_id
        records.append(
            (
                record_id,
                f"YBBB{serial:04d}",
                f"{_BOX_NAME}-{_slot_label(start)}~{_slot_label(start + 2)}",
                f"YBBB{serial:04d}",
            )
        )
    for slot in range(37, 43):
        occupied[_slot_label(slot)] = "rec_deleted"

    shelves = [
        {
            "id": "shf_1",
            "name": "L1",
            "cabinets": [
                {
                    "id": "cab_ybbb",
                    "name": "YBBB",
                    "drawers": [
                        {
                            "id": "drw_1",
                            "name": "D1",
                            "boxes": [
                                {
                                    "id": _BOX_ID,
                                    "name": _BOX_NAME,
                                    "rows": 10,
                                    "cols": 10,
                                    "positions": _make_positions(occupied),
                                }
                            ],
                        }
                    ],
                }
            ],
        }
    ]

    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            INSERT INTO freezers (id, name, model, location, structure, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                _FREEZER_ID,
                "Y 超低温冰箱",
                "MDF-86",
                "Lab-Y",
                json.dumps(shelves, ensure_ascii=False),
                "2026-12-01T00:00:00Z",
                "2026-12-01T00:00:00Z",
            ),
        )
        for record_id, name, position, sample_code in records:
            conn.execute(
                """
                INSERT INTO records (id, name, species, sample_type, box_id, position, sample_code, code_genus)
                VALUES (?, ?, 'Vibrio', 'Bacteria', ?, ?, ?, 'YBBB')
                """,
                (record_id, name, _BOX_NAME, position, sample_code),
            )
        conn.commit()
    finally:
        conn.close()


def _load_box(freezers: List[Dict[str, Any]]) -> Dict[str, Any]:
    for freezer in freezers:
        for shelf in freezer.get("shelves") or []:
            for cabinet in shelf.get("cabinets") or []:
                for drawer in cabinet.get("drawers") or []:
                    for box in drawer.get("boxes") or []:
                        if box.get("id") == _BOX_ID:
                            return box
    raise AssertionError("未找到目标物理盒")


def test_reconcile_clears_orphan_slot_occupancy_and_plan_passes(tmp_path: Path) -> None:
    from src.backend.services.biobank.freezer_binding import (
        load_freezers_rows,
        reconcile_freezer_occupancy,
        resolve_physical_bindings_for_plan,
    )

    db_path = tmp_path / "strain.db"
    _seed_frozen_box(db_path)

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        freezers = load_freezers_rows(conn)
        result = reconcile_freezer_occupancy(conn, freezers)
        conn.commit()
        assert result == {"cleared": 6, "freezers": 1}

        # 持久化生效：重新加载后 37~42 已释放，01~36 仍占用
        reloaded = load_freezers_rows(conn)
        box = _load_box(reloaded)
        occupied_labels = [pos["label"] for pos in box["positions"] if pos.get("occupied")]
        assert occupied_labels == [_slot_label(i) for i in range(1, 37)]
        assert all(
            str(pos.get("sampleId") or "").startswith("rec_")
            for pos in box["positions"]
            if pos.get("occupied")
        )

        # 二次校准幂等，不会继续清理正常占用
        assert reconcile_freezer_occupancy(conn, reloaded)["cleared"] == 0

        # 校准后同一盒的 37~39 不再误报冲突
        plan = resolve_physical_bindings_for_plan(
            reloaded,
            [{"position": f"{_BOX_NAME}-37~39", "box_id": _BOX_NAME}],
            manual_bindings={
                _BOX_NAME: {"mode": "box", "freezer_id": _FREEZER_ID, "physical_box_id": _BOX_ID}
            },
        )
        binding = plan["box_bindings"][0]
        assert binding["physical_conflict"] is False
        assert binding["physical_box_id"] == _BOX_ID
    finally:
        conn.close()


def test_reconcile_keeps_legacy_manual_occupancy(tmp_path: Path) -> None:
    """无 sampleId 的历史手工占用无法核对，必须保留，避免误清人工占位。"""
    from src.backend.strain_db import StrainDBManager
    from src.backend.services.biobank.freezer_binding import (
        load_freezers_rows,
        reconcile_freezer_occupancy,
    )

    db_path = tmp_path / "strain.db"
    StrainDBManager(db_path).cleanup()

    shelves = [
        {
            "id": "shf_1",
            "name": "L1",
            "cabinets": [
                {
                    "id": "cab_ybbb",
                    "name": "YBBB",
                    "drawers": [
                        {
                            "id": "drw_1",
                            "name": "D1",
                            "boxes": [
                                {
                                    "id": _BOX_ID,
                                    "name": _BOX_NAME,
                                    "rows": 10,
                                    "cols": 10,
                                    "positions": _make_positions({"01": "", "02": "", "03": ""}),
                                }
                            ],
                        }
                    ],
                }
            ],
        }
    ]
    # 无 sampleId 的 legacy 占用：occupied 为真但 sampleId 为空
    for pos in shelves[0]["cabinets"][0]["drawers"][0]["boxes"][0]["positions"]:
        if pos["occupied"]:
            pos.pop("sampleId", None)

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute(
            """
            INSERT INTO freezers (id, name, model, location, structure, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                _FREEZER_ID,
                "Y 超低温冰箱",
                "MDF-86",
                "Lab-Y",
                json.dumps(shelves, ensure_ascii=False),
                "2026-12-01T00:00:00Z",
                "2026-12-01T00:00:00Z",
            ),
        )
        conn.commit()

        freezers = load_freezers_rows(conn)
        assert reconcile_freezer_occupancy(conn, freezers)["cleared"] == 0
        box = _load_box(freezers)
        assert [pos["label"] for pos in box["positions"] if pos.get("occupied")] == ["01", "02", "03"]
    finally:
        conn.close()


def test_reconcile_clears_unassigned_and_cross_freezer_moved_records(tmp_path: Path) -> None:
    """记录被移出冰箱（位置字段全空）或迁往另一台冰箱同名盒时，也应清理原冰箱陈旧占用。"""
    from src.backend.services.biobank.freezer_binding import (
        load_freezers_rows,
        reconcile_freezer_occupancy,
    )

    db_path = tmp_path / "strain.db"
    _seed_frozen_box(db_path)

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        # rec_01 完全移出冰箱；rec_02 迁往另一台冰箱 frz_other（仍使用同名逻辑盒 YBBB-AA）
        conn.execute(
            "UPDATE records SET freezer_id = NULL, box_id = '', position = '', metadata = '{}' WHERE id = 'rec_01'"
        )
        conn.execute(
            "UPDATE records SET freezer_id = 'frz_other' WHERE id = 'rec_02'"
        )
        conn.commit()

        freezers = load_freezers_rows(conn)
        res = reconcile_freezer_occupancy(conn, freezers)
        # 37~42(6) + rec_01(3) + rec_02(3) = 12 个孔位应全部清理
        assert res["cleared"] == 12
        box = _load_box(freezers)
        occupied_sample_ids = {pos.get("sampleId") for pos in box["positions"] if pos.get("occupied")}
        assert "rec_01" not in occupied_sample_ids
        assert "rec_02" not in occupied_sample_ids
        assert "rec_03" in occupied_sample_ids
    finally:
        conn.close()
