from __future__ import annotations

import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest

pytestmark = pytest.mark.offline

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


def test_phage_host_profiles_materialization_and_incremental_refresh(tmp_path: Path) -> None:
    from src.backend.services.biobank.matching_store import MatchingStore

    db_path = tmp_path / "strain.db"
    store = MatchingStore(db_path=db_path)
    pnl = store.upsert_panel({"id": "pnl_c1", "name": "物化面板"})

    # 1. 同一配对先阳后阴 -> 物化画像按最新共识归为阴性且标记冲突
    store.upsert_assays_batch(
        [
            {
                "id": "asy_old",
                "panel_id": pnl["id"],
                "phage_sample_id": "p1",
                "phage_name": "SMPS0001",
                "host_strain_id": "h1",
                "host_name": "SMBS0001",
                "host_species": "肠道沙门氏菌",
                "spot_grade": "+++",
                "lysis_score": 4,
                "assay_date": "2026-10-01",
            },
            {
                "id": "asy_new",
                "panel_id": pnl["id"],
                "phage_sample_id": "p1",
                "phage_name": "SMPS0001",
                "host_strain_id": "h1",
                "host_name": "SMBS0001",
                "host_species": "肠道沙门氏菌",
                "spot_grade": "-",
                "lysis_score": 0,
                "assay_date": "2026-10-10",
            },
            {
                "id": "asy_p2",
                "phage_sample_id": "p2",
                "phage_name": "SMPS0002",
                "host_strain_id": "h1",
                "host_name": "SMBS0001",
                "host_species": "肠道沙门氏菌",
                "spot_grade": "++",
                "lysis_score": 3,
                "assay_date": "2026-10-10",
            },
        ]
    )

    profiles = store.list_host_profiles()
    by_pair = {(p["phage_key"], p["host_key"]): p for p in profiles}
    assert ("p1", "SMBS0001") in by_pair
    p1_prof = by_pair[("p1", "SMBS0001")]
    assert p1_prof["spot_grade"] == "-"
    assert p1_prof["lysis_score"] == 0
    assert p1_prof["is_positive"] is False
    assert p1_prof["has_conflict"] is True
    assert p1_prof["assay_count"] == 2
    assert p1_prof["latest_assay_id"] == "asy_new"
    assert p1_prof["max_lysis_score"] == 4

    # 2. 更新该对最新记录为 CL -> 画像自动转阳并更新 latest_assay_id
    store.upsert_assays_batch(
        [
            {
                "id": "asy_new",
                "panel_id": pnl["id"],
                "phage_sample_id": "p1",
                "phage_name": "SMPS0001",
                "host_strain_id": "h1",
                "host_name": "SMBS0001",
                "spot_grade": "CL",
                "lysis_score": 5,
                "assay_date": "2026-10-12",
            }
        ]
    )
    refreshed = {(p["phage_key"], p["host_key"]): p for p in store.list_host_profiles()}[("p1", "SMBS0001")]
    assert refreshed["spot_grade"] == "CL"
    assert refreshed["lysis_score"] == 5
    assert refreshed["is_positive"] is True

    # 3. 级联删除面板后 p1 清理；p2 无面板应继续保留
    assert store.delete_panel(pnl["id"], cascade_assays=True) is True
    after_del = store.list_host_profiles()
    assert [(p["phage_key"], p["host_key"]) for p in after_del] == [("p2", "SMBS0001")]

    # 4. 清空画像表后调用 rebuild_profiles() 能完整重建
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("DELETE FROM phage_host_profiles")
        conn.commit()
    rebuilt = store.rebuild_profiles()
    assert rebuilt["profile_count"] == 1
    assert len(store.list_host_profiles()) == 1


def test_sparse_cell_meta_omits_empty_objects_and_aligns_on_clustering(tmp_path: Path) -> None:
    from src.backend.services.biobank.matching_analytics import build_matching_matrix
    from src.backend.services.biobank.matching_store import MatchingStore

    store = MatchingStore(db_path=tmp_path / "strain.db")
    store.upsert_assays_batch(
        [
            {"phage_sample_id": "p1", "phage_name": "P1", "host_name": "H1", "host_species": "S1", "spot_grade": "CL", "lysis_score": 5},
            {"phage_sample_id": "p1", "phage_name": "P1", "host_name": "H2", "host_species": "S1", "spot_grade": "++", "lysis_score": 3},
            {"phage_sample_id": "p2", "phage_name": "P2", "host_name": "H4", "host_species": "S1", "spot_grade": "+", "lysis_score": 2},
            # 构造 H3 列使其成为只有 p1 为 0、p2 未测（空白）
            {"phage_sample_id": "p1", "phage_name": "P1", "host_name": "H3", "host_species": "S1", "spot_grade": "-", "lysis_score": 0},
        ]
    )

    matrix = build_matching_matrix(store, cluster_rows=True, cluster_cols=True)
    # p2 x H1, p2 x H2, p2 x H3, p1 x H4 均为空白未测格
    for r_idx, row_vals in enumerate(matrix["values"]):
        for c_idx, val in enumerate(row_vals):
            meta = matrix["cell_meta"][r_idx][c_idx]
            if val is None:
                assert meta is None
            else:
                assert isinstance(meta, dict)
                assert meta["count"] >= 1
                assert "has_conflict" in meta


def test_od_curve_split_table_and_plate_well_unique_index(tmp_path: Path) -> None:
    from src.backend.services.biobank.matching_store import MatchingStore
    from src.backend.services.cloud_db import outbox_store, row_mapper

    db_path = tmp_path / "strain.db"
    store = MatchingStore(db_path=db_path)
    pnl = store.upsert_panel({"id": "pnl_od", "name": "OD面板"})
    res = store.upsert_assays_batch(
        [
            {
                "id": "asy_curve_1",
                "panel_id": pnl["id"],
                "phage_sample_id": "p1",
                "phage_name": "SMPS0001",
                "host_strain_id": "h1",
                "host_name": "SMBS0001",
                "spot_grade": "++",
                "lysis_score": 3,
                "assay_type": "liquid_od",
            }
        ]
    )
    aid = res["items"][0]["id"]
    updated = store.save_od_curve(
        aid,
        [{"t": 0.0, "od": 0.1}, {"t": 2.0, "od": 0.15}],
        [{"t": 0.0, "od": 0.1}, {"t": 2.0, "od": 0.85}],
    )
    assert updated["od_curve"] is not None
    assert updated["auc_ratio"] is not None

    # 独立表 phage_assay_curves 持久化曲线，而主表不再冗余堆积大 JSON
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        curve_row = conn.execute("SELECT * FROM phage_assay_curves WHERE assay_id = ?", (aid,)).fetchone()
        main_row = conn.execute("SELECT od_curve_json FROM phage_host_assays WHERE id = ?", (aid,)).fetchone()
    assert curve_row is not None
    assert curve_row["od_curve_json"]
    assert main_row["od_curve_json"] is None

    # get_assay / row_mapper / write_hooks 仍无缝透出并同步云端
    fetched = store.get_assay(aid)
    assert fetched is not None and fetched["od_curve"] is not None
    extracted = row_mapper.extract_local_rows_for_target("viral", strain_db_path=db_path)
    assert len(extracted["phage_assay_curves"]) == 1

    # 删除测定同步级联清理独立曲线表与 Outbox 删除墓碑
    outbox_store.ensure_outbox_schema(db_path)
    assert store.delete_lysis_link(aid) is True
    with closing(sqlite3.connect(db_path)) as conn:
        cnt = conn.execute("SELECT COUNT(*) FROM phage_assay_curves WHERE assay_id = ?", (aid,)).fetchone()[0]
        del_curves = conn.execute(
            "SELECT * FROM sync_outbox WHERE db_target = 'viral' AND table_name = 'phage_assay_curves' AND operation = 'delete'"
        ).fetchall()
    assert cnt == 0
    assert len(del_curves) >= 1

    # 验证部分唯一索引：相同非空 (plate_id, well_label) 被拦截；不同空 (NULL, NULL) 仍可共存
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            "INSERT INTO phage_host_assays (id, phage_sample_id, host_name, plate_id, well_label) VALUES ('u1', 'p1', 'H1', 'plt_1', 'A1')"
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO phage_host_assays (id, phage_sample_id, host_name, plate_id, well_label) VALUES ('u2', 'p2', 'H2', 'plt_1', 'A1')"
            )
        conn.execute(
            "INSERT INTO phage_host_assays (id, phage_sample_id, host_name, plate_id, well_label) VALUES ('n1', 'p1', 'H1', NULL, NULL)"
        )
        conn.execute(
            "INSERT INTO phage_host_assays (id, phage_sample_id, host_name, plate_id, well_label) VALUES ('n2', 'p1', 'H1', NULL, NULL)"
        )
        conn.commit()


def test_plate_layout_dedup_and_in_place_well_bindings(tmp_path: Path) -> None:
    from src.backend.services.biobank.matching_plates import generate_plates, update_wells
    from src.backend.services.biobank.matching_store import MatchingStore

    db_path = tmp_path / "strain.db"
    store = MatchingStore(db_path=db_path)
    shared_layout = {
        "shape": "square",
        "points": [
            {"label": "A1", "index": 0, "row": 0, "col": 0, "x": 0.25, "y": 0.5},
            {"label": "A2", "index": 1, "row": 0, "col": 1, "x": 0.75, "y": 0.5},
        ],
    }
    pnl = store.upsert_panel({"name": "布板去重测试", "layout": shared_layout})
    gen = generate_plates(
        store,
        pnl["id"],
        {
            "hosts": [{"id": "h1", "name": "SMBS0001", "species": "沙门氏菌"}],
            "phages": [{"id": "p1", "name": "SMPS0001"}, {"id": "p2", "name": "SMPS0002"}],
            "layout": shared_layout,
        },
    )
    plate_id = gen["plates"][0]["id"]

    # 1. 板布局与面板完全一致时，DB 不冗余存储整份 layout_json，而 get_plate 仍透明回填展示
    with closing(sqlite3.connect(db_path)) as conn:
        raw_layout = conn.execute("SELECT layout_json FROM matching_plates WHERE id = ?", (plate_id,)).fetchone()[0]
    assert raw_layout is None
    plate_view = store.get_plate(plate_id)
    assert plate_view is not None
    assert plate_view["layout"]["shape"] == "square"
    assert len(plate_view["layout"]["points"]) == 2

    # 2. 原位修改孔位 A1：A1 与 A2 的 well.id 必须保持原值，且 Outbox 零 delete 墓碑
    before_ids = {w["well_label"]: w["id"] for w in plate_view["wells"]}
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("DELETE FROM sync_outbox")
        conn.commit()

    updated_wells_payload = [
        {**w, "phage_sample_id": "p2", "phage_name": "SMPS0002"} if w["well_label"] == "A1" else dict(w)
        for w in plate_view["wells"]
    ]
    update_wells(
        store,
        plate_id,
        updated_wells_payload,
    )
    after_plate = store.get_plate(plate_id)
    assert after_plate is not None
    after_ids = {w["well_label"]: w["id"] for w in after_plate["wells"]}
    assert after_ids == before_ids

    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        well_events = conn.execute(
            "SELECT entity_id, operation FROM sync_outbox WHERE db_target = 'viral' AND table_name = 'matching_plate_wells'"
        ).fetchall()
    assert not any(e["operation"] == "delete" for e in well_events)
    assert [e["entity_id"] for e in well_events] == [before_ids["A1"]]


def test_cloud_sync_id_prevents_pk_drift_on_external_key_mutation(tmp_path: Path) -> None:
    from src.backend.services.biobank.matching_store import MatchingStore
    from src.backend.services.cloud_db import row_mapper

    db_path = tmp_path / "strain.db"
    store = MatchingStore(db_path=db_path)
    ext_orig = "conn1::SMPS0001::SMBS0001"
    res = store.upsert_assays_batch(
        [
            {
                "phage_sample_id": "p1",
                "phage_name": "SMPS0001",
                "host_strain_id": "h1",
                "host_name": "SMBS0001",
                "spot_grade": "++",
                "source_type": "connector",
                "source_connector_id": "conn1",
                "external_row_key": ext_orig,
            }
        ]
    )
    local_id = res["items"][0]["id"]
    anchored_cloud_id = row_mapper.make_assay_id(ext_orig)

    with closing(sqlite3.connect(db_path)) as conn:
        saved_cid = conn.execute("SELECT cloud_sync_id FROM phage_host_assays WHERE id = ?", (local_id,)).fetchone()[0]
    assert saved_cid == anchored_cloud_id

    # 模拟后续外键规则变更，修改了该行的 external_row_key
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            "UPDATE phage_host_assays SET external_row_key = ? WHERE id = ?",
            ("conn1::SMPS0001::SMBS0001::date=2026-10-15", local_id),
        )
        conn.commit()

    extracted = row_mapper.extract_local_rows_for_target("viral", strain_db_path=db_path)
    assert len(extracted["phage_host_assays"]) == 1
    assert extracted["phage_host_assays"][0]["id"] == anchored_cloud_id

    # 模拟日期已经合规但 cloud_sync_id 为空的存量行，执行维护去重时同步完成原地锚定
    legacy_ext = "conn1::SMPS0002::SMBS0002"
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            """
            INSERT INTO phage_host_assays (
                id, phage_sample_id, phage_name, host_name, spot_grade, lysis_score,
                assay_date, source_type, external_row_key, cloud_sync_id, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
            """,
            (
                "assay_legacy_no_cid",
                "p2",
                "SMPS0002",
                "SMBS0002",
                "+",
                2,
                "2026-12-10",
                "connector",
                legacy_ext,
                "2026-12-10T00:00:00",
                "2026-12-10T00:00:00",
            ),
        )
        conn.commit()
    dedup_res = store.deduplicate_exact_assays(dry_run=False)
    assert dedup_res["anchored_cloud_id_count"] >= 1
    with closing(sqlite3.connect(db_path)) as conn:
        fixed_cid = conn.execute(
            "SELECT cloud_sync_id FROM phage_host_assays WHERE id = ?",
            ("assay_legacy_no_cid",),
        ).fetchone()[0]
    assert fixed_cid == row_mapper.make_assay_id(legacy_ext)
