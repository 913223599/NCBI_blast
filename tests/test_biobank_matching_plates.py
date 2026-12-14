# -*- coding: utf-8 -*-
"""配型实验「实验设计 → 板 → 点位 → 整板读数」离线单元测试。"""
from __future__ import annotations

import math
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

project_root = Path(__file__).resolve().parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

pytestmark = pytest.mark.offline


def _square_layout(count: int, rows: Optional[int] = None, cols: Optional[int] = None) -> Dict[str, Any]:
    """生成方皿布局（与前端 plateLayout.generateSquareLayout 同构）。"""
    side_cols = cols or math.ceil(math.sqrt(count))
    side_rows = rows or math.ceil(count / side_cols)
    points: List[Dict[str, Any]] = []
    for row in range(side_rows):
        for col in range(side_cols):
            if len(points) >= count:
                break
            points.append(
                {
                    "label": f"{chr(65 + row)}{col + 1}",
                    "index": row * side_cols + col,
                    "row": row,
                    "col": col,
                    "x": round(0.1 + (col + 0.5) / side_cols * 0.8, 6),
                    "y": round(0.1 + (row + 0.5) / side_rows * 0.8, 6),
                }
            )
    return {"shape": "square", "points": points}


def _hosts(names: List[str]) -> List[Dict[str, Any]]:
    return [{"id": f"h{i}", "name": name, "species": "Klebsiella pneumoniae"} for i, name in enumerate(names)]


def _phages(names: List[str]) -> List[Dict[str, Any]]:
    return [{"id": f"p{i}", "name": name, "species": "Phage"} for i, name in enumerate(names)]


@pytest.fixture()
def store(tmp_path: Path):
    from src.backend.services.biobank.matching_store import MatchingStore

    return MatchingStore(db_path=tmp_path / "strain.db")


@pytest.fixture()
def panel(store):
    return store.upsert_panel({"name": "配型实验A", "assay_method": "spot"})


def test_preview_plan_counts_and_warnings() -> None:
    from src.backend.services.biobank.matching_plates import preview_plan

    result = preview_plan(host_count=30, phage_count=82, capacity=36, replicate_count=1)
    assert result["blocks"] == 3
    assert result["total_plates"] == 90
    assert result["total_wells"] == 90 * 36
    assert result["last_block_fill"] == 10
    assert any("间距" in w or "较密" in w for w in result["warnings"])

    empty = preview_plan(host_count=0, phage_count=82, capacity=36)
    assert empty["total_plates"] == 0
    assert empty["warnings"]

    replicated = preview_plan(host_count=2, phage_count=5, capacity=4, replicate_count=2)
    assert replicated["total_plates"] == 8


def test_generate_plates_binds_wells_and_is_idempotent(store, panel) -> None:
    from src.backend.services.biobank.matching_plates import generate_plates

    payload = {
        "hosts": _hosts(["宿主1", "宿主2"]),
        "phages": _phages([f"噬菌体{i}" for i in range(1, 6)]),
        "layout": _square_layout(4),
        "fill_order": "row",
        "experiment_code": "E0101-01",
    }
    first = generate_plates(store, panel["id"], payload)
    assert first["generated_plates"] == 4  # 2 宿主 × ceil(5/4) 分段
    plates = first["plates"]
    assert {p["plate_no"] for p in plates} == {
        "E0101-01-宿主1-01",
        "E0101-01-宿主1-02",
        "E0101-01-宿主2-01",
        "E0101-01-宿主2-02",
    }
    assert all(p["well_count"] == 4 for p in plates)
    assigned = sorted(p["assigned_count"] for p in plates)
    assert assigned == [1, 1, 4, 4]

    first_plate = next(p for p in plates if p["block_index"] == 1 and p["host_name"] == "宿主1")
    detail = store.get_plate(first_plate["id"])
    assert [w["well_label"] for w in detail["wells"]] == ["A1", "A2", "B1", "B2"]
    assert [w["phage_name"] for w in detail["wells"]] == ["噬菌体1", "噬菌体2", "噬菌体3", "噬菌体4"]

    # 手工改动绑定后再生成，不得覆盖用户编辑
    from src.backend.services.biobank.matching_plates import update_wells

    swapped = list(detail["wells"])
    swapped[0]["phage_sample_id"], swapped[1]["phage_sample_id"] = (
        swapped[1]["phage_sample_id"],
        swapped[0]["phage_sample_id"],
    )
    swapped[0]["phage_name"], swapped[1]["phage_name"] = swapped[1]["phage_name"], swapped[0]["phage_name"]
    update_wells(store, detail["id"], swapped)

    second = generate_plates(store, panel["id"], payload)
    assert second["generated_plates"] == 4
    assert len(second["plates"]) == 4
    detail_after = store.get_plate(detail["id"])
    assert [w["phage_name"] for w in detail_after["wells"]][:2] == ["噬菌体2", "噬菌体1"]

    saved_panel = store.get_panel(panel["id"])
    assert saved_panel["experiment_code"] == "E0101-01"
    assert saved_panel["plate_capacity"] == 4
    assert saved_panel["status"] == "designed"
    assert saved_panel["layout"]["scope"]["hosts"][0]["name"] == "宿主1"


def test_generate_plates_rejects_invalid_layout(store, panel) -> None:
    from src.backend.services.biobank.matching_plates import generate_plates

    base = {
        "hosts": _hosts(["宿主1"]),
        "phages": _phages(["噬菌体1"]),
        "layout": _square_layout(4),
    }
    with pytest.raises(ValueError):
        generate_plates(store, panel["id"], {**base, "layout": {"shape": "square", "points": []}})
    with pytest.raises(ValueError):
        generate_plates(
            store,
            panel["id"],
            {
                **base,
                "layout": {
                    "shape": "square",
                    "points": [
                        {"label": "A1", "x": 0.2, "y": 0.2},
                        {"label": "A1", "x": 0.4, "y": 0.4},
                    ],
                },
            },
        )
    with pytest.raises(ValueError):
        generate_plates(store, panel["id"], {**base, "hosts": []})
    with pytest.raises(LookupError):
        generate_plates(store, "panel_missing", base)


def test_round_layout_generates_grid_wells(store, panel) -> None:
    """圆皿与方皿同样使用行列网格：应保留 row/col 且标签为 A1..。"""
    from src.backend.services.biobank.matching_plates import generate_plates

    layout = {**_square_layout(24, rows=4, cols=6), "shape": "round"}
    result = generate_plates(
        store,
        panel["id"],
        {
            "hosts": _hosts(["宿主1"]),
            "phages": _phages([f"P{i}" for i in range(1, 25)]),
            "layout": layout,
        },
    )
    assert result["generated_plates"] == 1
    plate = result["plates"][0]
    detail = store.get_plate(plate["id"])
    assert detail["layout"]["shape"] == "round"
    assert [w["well_label"] for w in detail["wells"]][:6] == ["A1", "A2", "A3", "A4", "A5", "A6"]
    assert detail["wells"][-1]["well_label"] == "D6"
    assert all(w["row"] is not None and w["col"] is not None for w in detail["wells"])
    assert all(0.0 <= w["pos_x"] <= 1.0 and 0.0 <= w["pos_y"] <= 1.0 for w in detail["wells"])


def test_submit_readings_upserts_by_well_with_provenance(store, panel) -> None:
    from src.backend.services.biobank.matching_plates import generate_plates, submit_readings

    result = generate_plates(
        store,
        panel["id"],
        {
            "hosts": _hosts(["宿主1"]),
            "phages": _phages(["噬菌体1", "噬菌体2", "噬菌体3"]),
            "layout": _square_layout(4),
        },
    )
    plate = result["plates"][0]
    plate_id = plate["id"]

    submitted = submit_readings(
        store,
        plate_id,
        [
            {"well_label": "A1", "spot_grade": "+++"},
            {"well_label": "A2", "spot_grade": "-"},
            {"well_label": "B1", "eop": 0.35},
            {"well_label": "B2", "spot_grade": "CL"},  # 空孔，应被跳过
        ],
    )
    assert submitted["success"] is True
    assert submitted["inserted_count"] == 3
    assert submitted["updated_count"] == 0
    assert submitted["skipped"] and submitted["skipped"][0]["well_label"] == "B2"

    assays = store.list_assays(panel_id=panel["id"])
    assert len(assays) == 3
    assert all(a["plate_id"] == plate_id for a in assays)
    assert {a["well_label"] for a in assays} == {"A1", "A2", "B1"}
    a1 = next(a for a in assays if a["well_label"] == "A1")
    assert a1["spot_grade"] == "+++"
    assert a1["lysis_score"] == 4
    assert a1["host_name"] == "宿主1"

    # 重复提交按 (板, 点位) 覆盖而非新增
    resubmitted = submit_readings(store, plate_id, [{"well_label": "A1", "spot_grade": "CL"}])
    assert resubmitted["inserted_count"] == 0
    assert resubmitted["updated_count"] == 1
    assays = store.list_assays(panel_id=panel["id"])
    assert len(assays) == 3
    assert next(a for a in assays if a["well_label"] == "A1")["spot_grade"] == "CL"

    assert store.get_plate(plate_id)["status"] == "read"


def test_void_plate_blocks_readings_and_excludes_matrix(store, panel) -> None:
    from src.backend.services.biobank.matching_analytics import build_matching_matrix
    from src.backend.services.biobank.matching_plates import (
        generate_plates,
        set_plate_void,
        submit_readings,
    )

    result = generate_plates(
        store,
        panel["id"],
        {
            "hosts": _hosts(["宿主1"]),
            "phages": _phages(["噬菌体1", "噬菌体2"]),
            "layout": _square_layout(4),
        },
    )
    plate_id = result["plates"][0]["id"]
    submit_readings(store, plate_id, [{"well_label": "A1", "spot_grade": "CL"}])

    matrix = build_matching_matrix(store, panel_id=panel["id"])
    assert matrix["assay_count"] == 1

    set_plate_void(store, plate_id, notes="污染")
    matrix_after = build_matching_matrix(store, panel_id=panel["id"])
    assert matrix_after["assay_count"] == 0
    # 明细查询默认排除作废板，但显式包含时仍可追溯
    assert len(store.list_assays(panel_id=panel["id"])) == 0
    assert len(store.list_assays(panel_id=panel["id"], include_void_plates=True)) == 1

    with pytest.raises(ValueError):
        submit_readings(store, plate_id, [{"well_label": "A1", "spot_grade": "++"}])
    with pytest.raises(LookupError):
        submit_readings(store, "plate_missing", [{"well_label": "A1", "spot_grade": "++"}])


def test_plate_no_uses_experiment_code_host_code_and_block(store, panel) -> None:
    """板号规则：实验短码-宿主编号-分板号；未传短码时默认 E{MMDD}。"""
    import re
    from datetime import datetime

    from src.backend.services.biobank.matching_plates import generate_plates

    result = generate_plates(
        store,
        panel["id"],
        {
            "hosts": [{"id": "h1", "name": "HJBV0001", "species": "Klebsiella pneumoniae"}],
            "phages": _phages([f"噬菌体{i}" for i in range(1, 4)]),
            "layout": _square_layout(2),
        },
    )
    plate = result["plates"][0]
    expected_code = f"E{datetime.now():%m%d}"
    assert plate["plate_no"] == f"{expected_code}-HJBV0001-01"
    assert re.match(r"^E\d{4}-[A-Za-z0-9_.-]+-\d{2}$", plate["plate_no"])

    # 复孔追加 -R{n} 后缀，且不与首块板重号
    panel2 = store.upsert_panel({"name": "复孔实验"})
    replicated = generate_plates(
        store,
        panel2["id"],
        {
            "hosts": [{"id": "h1", "name": "HJBV0001"}],
            "phages": _phages(["P1"]),
            "layout": _square_layout(2),
            "replicate_count": 2,
            "experiment_code": "E1209",
        },
    )
    assert [p["plate_no"] for p in replicated["plates"]] == [
        "E1209-HJBV0001-01-R1",
        "E1209-HJBV0001-01-R2",
    ]


def test_assignment_supports_serpentine_and_custom_point_order(store) -> None:
    """填充顺序支持蛇形与自定义 point_order。"""
    from src.backend.services.biobank.matching_plates import generate_plates

    layout = _square_layout(6, rows=2, cols=3)
    phages = _phages([f"P{i}" for i in range(1, 7)])

    serpentine = generate_plates(
        store,
        store.upsert_panel({"name": "蛇形顺序"})["id"],
        {"hosts": _hosts(["H1"]), "phages": phages, "layout": layout, "fill_order": "serpentine"},
    )
    plate = store.get_plate(serpentine["plates"][0]["id"])
    bound = {w["well_label"]: w["phage_name"] for w in plate["wells"]}
    assert bound["A1"] == "P1"
    assert bound["A3"] == "P3"
    assert bound["B3"] == "P4"
    assert bound["B1"] == "P6"

    custom = generate_plates(
        store,
        store.upsert_panel({"name": "自定义顺序"})["id"],
        {
            "hosts": _hosts(["H1"]),
            "phages": phages,
            "layout": {**layout, "point_order": ["B3", "B2", "B1", "A3", "A2", "A1"]},
        },
    )
    custom_plate = store.get_plate(custom["plates"][0]["id"])
    custom_bound = {w["well_label"]: w["phage_name"] for w in custom_plate["wells"]}
    assert custom_bound["B3"] == "P1"
    assert custom_bound["A1"] == "P6"
    assert custom_plate["layout"]["point_order"] == ["B3", "B2", "B1", "A3", "A2", "A1"]


def test_void_well_skipped_and_per_plate_order_saved(store, panel) -> None:
    """单点作废不参与读数；单板可单独调整点位顺序（well_index）。"""
    from src.backend.services.biobank.matching_plates import (
        generate_plates,
        submit_readings,
        update_wells,
    )

    result = generate_plates(
        store,
        panel["id"],
        {
            "hosts": _hosts(["宿主1"]),
            "phages": _phages(["噬菌体1", "噬菌体2", "噬菌体3", "噬菌体4"]),
            "layout": _square_layout(4),
        },
    )
    plate_id = result["plates"][0]["id"]
    detail = store.get_plate(plate_id)
    wells = [dict(well) for well in detail["wells"]]

    # 标记 A1 异常（污染/双斑），并把顺序改成 B1 优先
    for well in wells:
        if well["well_label"] == "A1":
            well["well_status"] = "void"
            well["notes"] = "双斑，按异常处理"
    wells[2]["well_index"] = 0
    wells[3]["well_index"] = 1
    wells[0]["well_index"] = 2
    wells[1]["well_index"] = 3
    update_wells(store, plate_id, wells)

    updated = store.get_plate(plate_id)
    assert [w["well_label"] for w in updated["wells"]][:2] == ["B1", "B2"]
    a1 = next(w for w in updated["wells"] if w["well_label"] == "A1")
    assert a1["well_status"] == "void"
    assert a1["notes"] == "双斑，按异常处理"

    submitted = submit_readings(
        store,
        plate_id,
        [
            {"well_label": "A1", "spot_grade": "CL"},
            {"well_label": "B1", "spot_grade": "++"},
        ],
    )
    assert submitted["inserted_count"] == 1
    assert any(item["well_label"] == "A1" for item in submitted["skipped"])
    # 作废点位不产生测定记录
    assert {a["well_label"] for a in store.list_assays(panel_id=panel["id"])} == {"B1"}


def test_partial_design_save_preserves_panel_metadata(store) -> None:
    """生成实验板只提交设计字段，不得抹掉面板说明、连接器绑定与默认条件。"""
    from src.backend.services.biobank.matching_plates import generate_plates

    panel = store.upsert_panel(
        {
            "name": "带连接器的实验",
            "description": "腾讯文档同步实验",
            "connector_id": "conn_1",
            "default_conditions": {"moi": 0.1},
        }
    )
    generate_plates(
        store,
        panel["id"],
        {
            "hosts": _hosts(["宿主1"]),
            "phages": _phages(["噬菌体1"]),
            "layout": _square_layout(4),
        },
    )
    saved = store.get_panel(panel["id"])
    assert saved["description"] == "腾讯文档同步实验"
    assert saved["connector_id"] == "conn_1"
    assert saved["default_conditions"]["moi"] == 0.1
    assert saved["name"] == "带连接器的实验"
    assert saved["status"] == "designed"


def test_matching_plate_routes_smoke(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.backend.routes import biobank_matching as biobank_route
    from src.backend.services.biobank.matching_store import MatchingStore

    store = MatchingStore(db_path=tmp_path / "strain.db")
    monkeypatch.setattr(biobank_route, "get_matching_store", lambda: store)

    app = FastAPI()
    app.include_router(biobank_route.router)
    client = TestClient(app)

    created = client.post("/api/biobank/panels", json={"name": "路由实验"}).json()
    panel_id = created["item"]["id"]

    preview = client.post(
        "/api/biobank/matching/experiments/preview",
        json={"host_count": 2, "phage_count": 3, "capacity": 4},
    ).json()
    assert preview["total_plates"] == 2

    generated = client.post(
        f"/api/biobank/panels/{panel_id}/plates/generate",
        json={
            "hosts": _hosts(["宿主1", "宿主2"]),
            "phages": _phages(["噬菌体1", "噬菌体2", "噬菌体3"]),
            "layout": _square_layout(4),
        },
    )
    assert generated.status_code == 200
    payload = generated.json()
    assert payload["generated_plates"] == 2

    listed = client.get(f"/api/biobank/panels/{panel_id}/plates").json()
    assert listed["total"] == 2
    plate_id = listed["items"][0]["id"]

    detail = client.get(f"/api/biobank/plates/{plate_id}").json()
    assert detail["item"]["well_count"] == 4

    wells = detail["item"]["wells"]
    swapped = [
        {**well, "phage_sample_id": wells[1]["phage_sample_id"], "phage_name": wells[1]["phage_name"]}
        if idx == 0
        else {**well, "phage_sample_id": wells[0]["phage_sample_id"], "phage_name": wells[0]["phage_name"]}
        if idx == 1
        else well
        for idx, well in enumerate(wells)
    ]
    updated = client.put(f"/api/biobank/plates/{plate_id}/wells", json={"wells": swapped})
    assert updated.status_code == 200

    readings = client.post(
        f"/api/biobank/plates/{plate_id}/readings",
        json={"readings": [{"well_label": "A1", "spot_grade": "++"}]},
    ).json()
    assert readings["success"] is True
    assert readings["inserted_count"] == 1

    voided = client.post(f"/api/biobank/plates/{plate_id}/void", json={"notes": "打翻"}).json()
    assert voided["plate"]["status"] == "void"

    assert client.get("/api/biobank/plates/plate_missing").status_code == 404
    assert (
        client.post(
            f"/api/biobank/panels/{panel_id}/plates/generate",
            json={"hosts": [], "phages": [], "layout": _square_layout(4)},
        ).status_code
        == 400
    )

def test_placeholder_points_keep_position_but_skip_phage_assignment(store) -> None:
    """占位孔保留物理位置，但不分配噬菌体，也不占用每板可用点位数。"""
    from src.backend.services.biobank.matching_plates import generate_plates

    layout = _square_layout(4)
    layout["points"][1]["placeholder"] = True
    result = generate_plates(
        store,
        store.upsert_panel({"name": "占位孔实验"})["id"],
        {
            "hosts": _hosts(["H1"]),
            "phages": _phages(["P1", "P2", "P3"]),
            "layout": layout,
        },
    )
    plate = store.get_plate(result["plates"][0]["id"])
    bound = {well["well_label"]: well["phage_name"] for well in plate["wells"]}
    assert plate["capacity"] == 4
    assert bound["A1"] == "P1"
    assert bound["A2"] is None
    assert bound["B1"] == "P2"
    assert bound["B2"] == "P3"
    assert result["generated_plates"] == 1  # 3 个噬菌体 / 3 个可用点位 = 1 块板

    # 4 个噬菌体 + 1 个占位孔 -> 可用 3 位/板，拆成 2 块
    many = generate_plates(
        store,
        store.upsert_panel({"name": "占位孔分板"})["id"],
        {
            "hosts": _hosts(["H1"]),
            "phages": _phages(["P1", "P2", "P3", "P4"]),
            "layout": layout,
        },
    )
    assert many["generated_plates"] == 2

def test_well_index_follows_point_order(store) -> None:
    """应用自定义点位顺序后，well_index 必须按应用后的顺序编号，读数页才能按新顺序录入。"""
    from src.backend.services.biobank.matching_plates import generate_plates

    layout = _square_layout(4)
    layout["point_order"] = ["B2", "A1", "B1", "A2"]
    result = generate_plates(
        store,
        store.upsert_panel({"name": "顺序生效验证"})["id"],
        {
            "hosts": _hosts(["H1"]),
            "phages": _phages(["P1", "P2"]),
            "layout": layout,
        },
    )
    plate = store.get_plate(result["plates"][0]["id"])
    ordered = sorted(plate["wells"], key=lambda well: int(well["well_index"]))
    assert [well["well_label"] for well in ordered] == ["B2", "A1", "B1", "A2"]
    assert ordered[0]["phage_name"] == "P1"
    assert ordered[1]["phage_name"] == "P2"
    assert ordered[2]["phage_name"] is None

def test_regenerate_refreshes_unread_plate_but_keeps_read_plate(store) -> None:
    """尚未录入读数的板在重新生成时应按最新点位顺序刷新；已有读数的板保留原样。"""
    from src.backend.services.biobank.matching_plates import generate_plates, submit_readings

    panel_id = store.upsert_panel({"name": "重复生成"})["id"]
    layout = _square_layout(4)
    payload = {
        "hosts": _hosts(["H1"]),
        "phages": _phages(["P1", "P2"]),
        "layout": layout,
    }
    first = generate_plates(store, panel_id, payload)
    plate_id = first["plates"][0]["id"]

    layout2 = _square_layout(4)
    layout2["point_order"] = ["B2", "A1", "B1", "A2"]
    second = generate_plates(store, panel_id, {**payload, "layout": layout2})
    assert second["generated_plates"] == 1
    plate = store.get_plate(plate_id)
    ordered = sorted(plate["wells"], key=lambda well: int(well["well_index"]))
    assert [well["well_label"] for well in ordered] == ["B2", "A1", "B1", "A2"]
    assert ordered[0]["phage_name"] == "P1"

    # 录入读数后再次改顺序重新生成：不得覆盖已有读数板的绑定
    submit_readings(store, plate_id, [{"well_label": "B2", "spot_grade": "CL"}])
    layout3 = _square_layout(4)
    layout3["point_order"] = ["A1", "A2", "B1", "B2"]
    generate_plates(store, panel_id, {**payload, "layout": layout3})
    kept = store.get_plate(plate_id)
    kept_ordered = sorted(kept["wells"], key=lambda well: int(well["well_index"]))
    assert kept_ordered[0]["well_label"] == "B2"
    assert kept_ordered[0]["phage_name"] == "P1"

def test_same_name_hosts_generate_separate_plates(store) -> None:
    """不同宿主记录可以同名：板按 host_strain_id 区分，不能因重名被合并。"""
    from src.backend.services.biobank.matching_plates import generate_plates

    result = generate_plates(
        store,
        store.upsert_panel({"name": "重名宿主实验"})["id"],
        {
            "hosts": [
                {"sample_id": "h1", "name": "同名宿主", "species": "沙门氏菌"},
                {"sample_id": "h2", "name": "同名宿主", "species": "沙门氏菌"},
            ],
            "phages": _phages(["P1"]),
            "layout": _square_layout(4),
        },
    )
    assert result["generated_plates"] == 2
    assert result["saved_plates"] == 2
    assert "warning" not in result
    host_ids = {plate["host_strain_id"] for plate in result["plates"]}
    assert host_ids == {"h1", "h2"}
    plate_nos = {plate["plate_no"] for plate in result["plates"]}
    assert len(plate_nos) == 2


def test_legacy_plate_table_unique_constraint_is_migrated(tmp_path: Path) -> None:
    """旧库 matching_plates 带 UNIQUE(panel_id, host_name,...) 时，初始化应重建为按宿主 ID 唯一。"""
    import sqlite3

    from src.backend.services.biobank.matching_store import MatchingStore

    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE matching_plates (
            id TEXT PRIMARY KEY,
            panel_id TEXT NOT NULL,
            plate_no TEXT NOT NULL,
            host_strain_id TEXT,
            host_name TEXT NOT NULL,
            host_species TEXT,
            block_index INTEGER NOT NULL DEFAULT 1,
            replicate_index INTEGER NOT NULL DEFAULT 1,
            capacity INTEGER NOT NULL DEFAULT 36,
            layout_json TEXT,
            orientation_json TEXT,
            status TEXT NOT NULL DEFAULT 'designed',
            spotted_at TEXT,
            read_at TEXT,
            notes TEXT,
            created_at TEXT,
            updated_at TEXT,
            UNIQUE(panel_id, host_name, block_index, replicate_index)
        );
        INSERT INTO matching_plates (id, panel_id, plate_no, host_strain_id, host_name, block_index, replicate_index)
        VALUES ('plate_old', 'panel_old', 'OLD-01', 'h1', '同名宿主', 1, 1);
        """
    )
    conn.commit()
    conn.close()

    store = MatchingStore(db_path=db_path)
    store.create_plates(
        [
            {
                "panel_id": "panel_old",
                "plate_no": "OLD-02",
                "host_strain_id": "h2",
                "host_name": "同名宿主",
                "block_index": 1,
                "replicate_index": 1,
                "capacity": 4,
                "wells": [
                    {"well_label": "A1", "well_index": 0, "pos_x": 0.2, "pos_y": 0.2},
                ],
            }
        ]
    )
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT id, host_strain_id FROM matching_plates WHERE panel_id='panel_old'").fetchall()
    assert {row["host_strain_id"] for row in rows} == {"h1", "h2"}
    assert len(rows) == 2
    table_sql = conn.execute("SELECT sql FROM sqlite_master WHERE name='matching_plates'").fetchone()[0]
    assert "UNIQUE(panel_id, host_name" not in " ".join(table_sql.split())
    conn.close()


def test_delete_panel_cascades_plates_and_wells_and_clears_plate_ref(tmp_path: Path) -> None:
    import sqlite3

    from src.backend.services.biobank.matching_plates import generate_plates, submit_readings
    from src.backend.services.biobank.matching_store import MatchingStore

    db_path = tmp_path / "cascade.db"
    store = MatchingStore(db_path=db_path)
    panel = store.upsert_panel({"name": "待删实验"})
    gen = generate_plates(
        store,
        panel["id"],
        {"hosts": _hosts(["H1"]), "phages": _phages(["P1"]), "layout": _square_layout(4)},
    )
    plate_id = gen["plates"][0]["id"]
    submit_readings(store, plate_id, [{"well_label": "A1", "spot_grade": "++"}])

    assert store.delete_panel(panel["id"], cascade_assays=False) is True
    assert store.list_plates(panel["id"]) == []
    conn = sqlite3.connect(db_path)
    assert conn.execute("SELECT COUNT(*) FROM matching_plates WHERE panel_id=?", (panel["id"],)).fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM matching_plate_wells WHERE plate_id=?", (plate_id,)).fetchone()[0] == 0
    # 保留的测定应解绑 plate_id / well_label，防止幽灵关联
    row = conn.execute("SELECT panel_id, plate_id, well_label FROM phage_host_assays").fetchone()
    assert row == (None, None, None)
    conn.close()


def test_void_well_and_void_plate_excluded_from_assays_and_panel_counts(tmp_path: Path) -> None:
    from src.backend.services.biobank.matching_plates import (
        generate_plates,
        set_plate_void,
        submit_readings,
        update_wells,
    )
    from src.backend.services.biobank.matching_store import MatchingStore

    store = MatchingStore(db_path=tmp_path / "void_wells.db")
    panel = store.upsert_panel({"name": "异常孔排除实验"})
    gen = generate_plates(
        store,
        panel["id"],
        {"hosts": _hosts(["H1"]), "phages": _phages(["P1", "P2"]), "layout": _square_layout(4)},
    )
    plate_id = gen["plates"][0]["id"]
    submit_readings(
        store,
        plate_id,
        [
            {"well_label": "A1", "spot_grade": "CL"},
            {"well_label": "A2", "spot_grade": "++"},
        ],
    )
    assert len(store.list_assays(panel_id=panel["id"])) == 2
    assert (store.get_panel(panel["id"]) or {}).get("assay_count") == 2

    # 标记 A1 点位为异常作废，已录读数应立即排除出 list_assays 与 panel assay_count
    plate_detail = store.get_plate(plate_id)
    assert plate_detail is not None
    updated_wells = [
        {**w, "well_status": "void" if w["well_label"] == "A1" else "normal"}
        for w in plate_detail["wells"]
    ]
    update_wells(store, plate_id, updated_wells)
    active = store.list_assays(panel_id=panel["id"])
    assert [a["well_label"] for a in active] == ["A2"]
    assert (store.get_panel(panel["id"]) or {}).get("assay_count") == 1
    assert any(p["id"] == panel["id"] and p["assay_count"] == 1 for p in store.list_panels())

    # 整板作废后计数为 0
    set_plate_void(store, plate_id, notes="污染")
    assert store.list_assays(panel_id=panel["id"]) == []
    assert (store.get_panel(panel["id"]) or {}).get("assay_count") == 0


def test_update_wells_unbinds_stale_assay_when_phage_reassigned(tmp_path: Path) -> None:
    from src.backend.services.biobank.matching_plates import generate_plates, submit_readings, update_wells
    from src.backend.services.biobank.matching_store import MatchingStore

    store = MatchingStore(db_path=tmp_path / "rebind.db")
    panel = store.upsert_panel({"name": "换绑防错位实验"})
    gen = generate_plates(
        store,
        panel["id"],
        {"hosts": _hosts(["H1"]), "phages": _phages(["P1", "P2"]), "layout": _square_layout(4)},
    )
    plate_id = gen["plates"][0]["id"]
    submit_readings(store, plate_id, [{"well_label": "A1", "spot_grade": "CL"}])

    plate_detail = store.get_plate(plate_id)
    assert plate_detail is not None
    # 将 A1 改绑为 p1 (P2)
    wells_swapped = []
    for w in plate_detail["wells"]:
        if w["well_label"] == "A1":
            wells_swapped.append({**w, "phage_sample_id": "p1", "phage_name": "P2"})
        elif w["well_label"] == "A2":
            wells_swapped.append({**w, "phage_sample_id": "p0", "phage_name": "P1"})
        else:
            wells_swapped.append(w)
    update_wells(store, plate_id, wells_swapped)

    # 原 A1 (p0) 的读数应解绑 plate_id/well_label，避免张冠李戴
    assert store.get_plate_assay_index(plate_id) == {}


def test_plate_status_writes_read_at_and_updates_panel_status(tmp_path: Path) -> None:
    from src.backend.services.biobank.matching_plates import generate_plates, submit_readings
    from src.backend.services.biobank.matching_store import MatchingStore

    store = MatchingStore(db_path=tmp_path / "status_flow.db")
    panel = store.upsert_panel({"name": "状态流转实验"})
    gen = generate_plates(
        store,
        panel["id"],
        {"hosts": _hosts(["H1", "H2"]), "phages": _phages(["P1"]), "layout": _square_layout(4)},
    )
    assert len(gen["plates"]) == 2
    p1_id, p2_id = gen["plates"][0]["id"], gen["plates"][1]["id"]

    res1 = submit_readings(store, p1_id, [{"well_label": "A1", "spot_grade": "++"}])
    assert res1["plate"]["read_at"]
    assert (store.get_panel(panel["id"]) or {}).get("status") == "in_progress"

    submit_readings(store, p2_id, [{"well_label": "A1", "spot_grade": "CL"}])
    assert (store.get_panel(panel["id"]) or {}).get("status") == "completed"


def test_regenerate_updates_plate_no_prunes_unread_and_avoids_slug_collision(tmp_path: Path) -> None:
    from src.backend.services.biobank.matching_plates import build_plate_specs, generate_plates, submit_readings
    from src.backend.services.biobank.matching_store import MatchingStore

    # 1. 重名 slug 撞名防冲突: ["A", "A-3", "A"]
    specs = build_plate_specs(
        "panel_slug",
        [
            {"id": "h1", "name": "A"},
            {"id": "h2", "name": "A-3"},
            {"id": "h3", "name": "A"},
        ],
        _phages(["P1"]),
        _square_layout(4),
        experiment_code="E0101",
    )
    plate_nos = [s["plate_no"] for s in specs]
    assert len(set(plate_nos)) == 3

    # 2. 改 experiment_code + 缩小范围：更新未读板 plate_no，清理超出范围的未读板，保留已读板
    store = MatchingStore(db_path=tmp_path / "regen_prune.db")
    panel = store.upsert_panel({"name": "重生成清理实验"})
    gen1 = generate_plates(
        store,
        panel["id"],
        {
            "hosts": _hosts(["H1", "H2", "H3"]),
            "phages": _phages(["P1"]),
            "layout": _square_layout(4),
            "experiment_code": "E1001",
        },
    )
    by_host = {p["host_name"]: p["id"] for p in gen1["plates"]}
    # H3 已读数，H2 未读数，新设计只保留 H1
    submit_readings(store, by_host["H3"], [{"well_label": "A1", "spot_grade": "+"}])

    gen2 = generate_plates(
        store,
        panel["id"],
        {
            "hosts": [_hosts(["H1"])[0]],
            "phages": _phages(["P1"]),
            "layout": _square_layout(4),
            "experiment_code": "E1002",
        },
    )
    remaining = {p["host_name"]: p for p in gen2["plates"]}
    assert "H2" not in remaining
    assert "H3" in remaining  # 已读板受保护保留
    assert remaining["H1"]["plate_no"].startswith("E1002-")


def test_plate_readings_persist_halo_turbid_timepoint_and_expose_in_matrix(tmp_path: Path) -> None:
    """板读数 H/T 与读板时点写入 condition_json，阴性自动清理，且不覆盖已有备注并在矩阵 cell_meta 透出。"""
    from src.backend.services.biobank.matching_analytics import build_matching_matrix
    from src.backend.services.biobank.matching_plates import generate_plates, submit_readings
    from src.backend.services.biobank.matching_store import MatchingStore

    store = MatchingStore(db_path=tmp_path / "ht_plate.db")
    panel = store.upsert_panel({"name": "晕环与温和标记实验"})
    gen = generate_plates(
        store,
        panel["id"],
        {
            "hosts": _hosts(["HJBV0001"]),
            "phages": _phages(["P1", "P2"]),
            "layout": _square_layout(4),
        },
    )
    plate_id = gen["plates"][0]["id"]

    submit_readings(
        store,
        plate_id,
        [
            {
                "well_label": "A1",
                "spot_grade": "+++",
                "has_halo": True,
                "is_turbid": True,
                "read_timepoint": "48h",
                "notes": "人工原始备注",
            },
            {
                "well_label": "A2",
                "spot_grade": "-",
                "has_halo": True,  # 无裂解时应自动清除 H/T 标记防脏数据
                "is_turbid": True,
                "read_timepoint": "48h",
            },
        ],
    )
    plate_after = store.get_plate(plate_id)
    assert plate_after is not None
    assays = {a["well_label"]: a for a in plate_after["assays"]}
    assert assays["A1"]["condition"]["has_halo"] is True
    assert assays["A1"]["condition"]["is_turbid"] is True
    assert assays["A1"]["condition"]["read_timepoint"] == "48h"
    assert assays["A1"]["notes"] == "人工原始备注"
    assert assays["A1"]["halo_diameter_mm"] is None  # 绝不伪造毫米数
    assert assays["A2"]["condition"].get("has_halo") is not True
    assert assays["A2"]["condition"].get("is_turbid") is not True

    # 仅改等级再提交时，不应把旧备注抹空
    submit_readings(store, plate_id, [{"well_label": "A1", "spot_grade": "CL", "has_halo": True, "is_turbid": False}])
    plate_re = store.get_plate(plate_id)
    assert plate_re is not None
    re_a1 = {a["well_label"]: a for a in plate_re["assays"]}["A1"]
    assert re_a1["notes"] == "人工原始备注"
    assert re_a1["condition"]["has_halo"] is True
    assert re_a1["condition"].get("is_turbid") is False

    # 二维矩阵 cell_meta 正确透出 has_halo / is_turbid
    matrix = build_matching_matrix(store, panel_id=panel["id"])
    r_idx = matrix["row_labels"].index("P1")
    meta = matrix["cell_meta"][r_idx][0]
    assert meta["has_halo"] is True
    assert meta["is_turbid"] is False



