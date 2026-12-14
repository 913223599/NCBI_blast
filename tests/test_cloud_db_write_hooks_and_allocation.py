# -*- coding: utf-8 -*-
"""Phase 2C 本地写路径实时 Outbox 钩子与并发选号/临时编号转正守卫离线测试。"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple
from unittest.mock import patch

import pytest

from src.backend.sequence_db import SequenceDBManager
from src.backend.services.biobank.matching_store import MatchingStore
from src.backend.services.cloud_db import outbox_store, row_mapper
from src.backend.strain_db import StrainDBManager

pytestmark = pytest.mark.offline


def _read_outbox_rows(
    db_path: Path,
    *,
    db_target: str | None = None,
    table_name: str | None = None,
) -> List[Dict[str, Any]]:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        clauses: List[str] = []
        params: List[Any] = []
        if db_target is not None:
            clauses.append("db_target = ?")
            params.append(db_target)
        if table_name is not None:
            clauses.append("table_name = ?")
            params.append(table_name)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = conn.execute(
            f"SELECT * FROM sync_outbox {where_sql} ORDER BY rowid ASC",
            tuple(params),
        ).fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            raw_json = item.get("payload_json")
            item["payload"] = json.loads(raw_json) if raw_json else None
            out.append(item)
        return out


def _seed_entity_version(
    db_path: Path,
    db_target: str,
    table_name: str,
    entity_id: str,
    version: int,
) -> None:
    with closing(sqlite3.connect(db_path)) as conn:
        outbox_store.ensure_outbox_schema(conn)
        outbox_store.upsert_entity_versions_in_tx(
            conn,
            db_target=db_target,
            table_name=table_name,
            entries=[
                {
                    "entity_id": entity_id,
                    "remote_sync_version": version,
                    "remote_updated_at": "2026-12-08T00:00:00Z",
                    "payload_hash": "seed",
                    "is_deleted": 0,
                }
            ],
        )
        conn.commit()


class _FakeCloudCursor:
    def __init__(
        self,
        *,
        sample_rows: Sequence[Tuple[Any, ...]] = (),
        slot_rows: Sequence[Tuple[Any, ...]] = (),
        raise_on_execute: Exception | None = None,
    ) -> None:
        self._sample_rows = list(sample_rows)
        self._slot_rows = list(slot_rows)
        self._raise_on_execute = raise_on_execute
        self._current_rows: List[Tuple[Any, ...]] = []

    def __enter__(self) -> "_FakeCloudCursor":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False

    def execute(self, sql: str, params: Any = None) -> None:
        if self._raise_on_execute is not None:
            raise self._raise_on_execute
        lowered = sql.lower()
        if "sample_slot_occupancies" in lowered:
            self._current_rows = list(self._slot_rows)
        else:
            self._current_rows = list(self._sample_rows)

    def fetchall(self) -> List[Tuple[Any, ...]]:
        return list(self._current_rows)


class _FakeCloudConn:
    def __init__(self, cursor_obj: _FakeCloudCursor) -> None:
        self._cursor_obj = cursor_obj
        self.closed = False

    def cursor(self) -> _FakeCloudCursor:
        return self._cursor_obj

    def autocommit(self, flag: bool) -> None:
        _ = flag

    def close(self) -> None:
        self.closed = True


def test_write_listeners_register_notify_and_isolate_errors() -> None:
    from src.backend.services.cloud_db import write_hooks

    received: List[str] = []

    def _good_listener(target: str) -> None:
        received.append(target)

    def _bad_listener(target: str) -> None:
        raise RuntimeError(f"boom:{target}")

    write_hooks.register_local_write_listener(_bad_listener)
    write_hooks.register_local_write_listener(_good_listener)
    try:
        write_hooks.emit_after_commit(["bacterial", "invalid_target", "bacterial", "viral"])
        assert received == ["bacterial", "viral"]
    finally:
        write_hooks.unregister_local_write_listener(_bad_listener)
        write_hooks.unregister_local_write_listener(_good_listener)


def test_freezer_save_and_delete_write_hooks(tmp_path: Path) -> None:
    from src.backend.services.cloud_db import write_hooks

    db_path = tmp_path / "strain.db"
    db = StrainDBManager(db_path)
    _seed_entity_version(db_path, "bacterial", "freezers", "fz_1", 4)
    _seed_entity_version(db_path, "viral", "freezers", "fz_1", 7)

    events: List[str] = []
    write_hooks.register_local_write_listener(events.append)
    try:
        ok = db.save_freezer(
            {
                "id": "fz_1",
                "name": "-80C-A",
                "model": "Haier",
                "location": "Room 101",
                "shelves": [
                    {
                        "id": "sh_1",
                        "cabinets": [
                            {
                                "id": "cab_1",
                                "drawers": [
                                    {
                                        "id": "drw_1",
                                        "boxes": [
                                            {
                                                "id": "QDBA-AA",
                                                "rows": 10,
                                                "cols": 10,
                                                "positions": [
                                                    {"row": 0, "col": 1, "label": "01", "occupied": False},
                                                    {
                                                        "row": 0,
                                                        "col": 2,
                                                        "label": "02",
                                                        "occupied": True,
                                                        "sampleId": "smp_b1",
                                                    },
                                                ],
                                            }
                                        ],
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
        )
        assert ok is True
        assert events == ["bacterial", "viral"]

        bac_freezers = _read_outbox_rows(db_path, db_target="bacterial", table_name="freezers")
        vir_freezers = _read_outbox_rows(db_path, db_target="viral", table_name="freezers")
        assert len(bac_freezers) == 1
        assert len(vir_freezers) == 1
        assert bac_freezers[0]["operation"] == "upsert"
        assert bac_freezers[0]["base_sync_version"] == 4
        assert vir_freezers[0]["base_sync_version"] == 7
        parsed_struct = json.loads(bac_freezers[0]["payload"]["structure_json"])
        box_obj = parsed_struct[0]["cabinets"][0]["drawers"][0]["boxes"][0]
        assert box_obj["positions_sparse"] is True
        assert len(box_obj["positions"]) == 1

        # 插入挂载在该冰箱上的样本，然后删除冰箱触发级联墓碑
        assert db.save_records_batch(
            [
                {
                    "id": "smp_b1",
                    "name": "Bact-1",
                    "sampleType": "Bacteria",
                    "sampleCode": "QDBA0001",
                    "codeCategory": "B",
                    "codeGenus": "QDBA",
                    "codeSerial": 1,
                    "freezerId": "fz_1",
                    "boxId": "QDBA-AA",
                    "position": "QDBA-AA-01~03",
                }
            ]
        )
        events.clear()
        assert db.delete_freezer("fz_1") is True
        assert set(events) == {"bacterial", "viral"}

        bac_del_samples = [
            r
            for r in _read_outbox_rows(db_path, db_target="bacterial", table_name="bacterial_samples")
            if r["operation"] == "delete"
        ]
        assert len(bac_del_samples) == 1
        assert bac_del_samples[0]["entity_id"] == "smp_b1"
        assert bac_del_samples[0]["payload"]["deleted_at"]

        bac_del_slots = [
            r
            for r in _read_outbox_rows(db_path, db_target="bacterial", table_name="sample_slot_occupancies")
            if r["operation"] == "delete"
        ]
        assert len(bac_del_slots) == 3

        vir_del_freezers = [
            r
            for r in _read_outbox_rows(db_path, db_target="viral", table_name="freezers")
            if r["operation"] == "delete"
        ]
        assert len(vir_del_freezers) == 1
        assert vir_del_freezers[0]["base_sync_version"] == 7
    finally:
        write_hooks.unregister_local_write_listener(events.append)


def test_sample_move_slots_and_delete_tombstones(tmp_path: Path) -> None:
    from src.backend.services.cloud_db import write_hooks

    db_path = tmp_path / "strain.db"
    db = StrainDBManager(db_path)
    outbox_store.set_operator_name("张实验员", db_path=db_path)

    assert db.save_records_batch(
        [
            {
                "id": "smp_b1",
                "name": "Aero-1",
                "sampleType": "Bacteria",
                "sampleCode": "QDBA0010",
                "codeCategory": "B",
                "codeGenus": "QDBA",
                "codeSerial": 10,
                "boxId": "QDBA-AA",
                "position": "QDBA-AA-01~03",
            }
        ]
    )
    _seed_entity_version(db_path, "bacterial", "bacterial_samples", "smp_b1", 5)

    # 挪盒/改孔: 从 QDBA-AA-01~03 变为 QDBA-AB-04~06
    assert db.save_records_batch(
        [
            {
                "id": "smp_b1",
                "name": "Aero-1-moved",
                "sampleType": "Bacteria",
                "sampleCode": "QDBA0010",
                "codeCategory": "B",
                "codeGenus": "QDBA",
                "codeSerial": 10,
                "boxId": "QDBA-AB",
                "position": "QDBA-AB-04~06",
            }
        ]
    )

    sample_rows = _read_outbox_rows(db_path, db_target="bacterial", table_name="bacterial_samples")
    latest_sample = sample_rows[-1]
    assert latest_sample["base_sync_version"] == 5
    assert latest_sample["payload"]["updated_by"] == "张实验员"
    assert latest_sample["payload"]["box_id"] == "QDBA-AB"

    slot_rows = _read_outbox_rows(db_path, db_target="bacterial", table_name="sample_slot_occupancies")
    deleted_old = [
        (r["payload"]["box_id"], r["payload"]["slot_number"])
        for r in slot_rows
        if r["operation"] == "delete"
    ]
    upserted_new = [
        (r["payload"]["box_id"], r["payload"]["slot_number"])
        for r in slot_rows
        if r["operation"] == "upsert"
    ]
    assert set(deleted_old) == {("QDBA-AA", 1), ("QDBA-AA", 2), ("QDBA-AA", 3)}
    assert ("QDBA-AB", 4) in upserted_new
    assert ("QDBA-AB", 5) in upserted_new
    assert ("QDBA-AB", 6) in upserted_new

    # 挂载子表并物理删除样本，确认级联墓碑
    batch = db.upsert_sample_batch({"id": "bat_1", "sampleId": "smp_b1", "batchCode": "P1"})
    assert batch is not None
    link = db.upsert_analysis_link(
        {
            "sampleId": "smp_b1",
            "module": "annotation",
            "taskId": "tsk_1",
            "taskName": "Prokka",
            "resultPath": "storage/tasks/tsk_1/out.gff",
        }
    )
    assert link is not None

    assert db.delete_records_batch(["smp_b1"]) is True
    del_batches = [
        r
        for r in _read_outbox_rows(db_path, db_target="bacterial", table_name="bacterial_sample_batches")
        if r["operation"] == "delete"
    ]
    del_links = [
        r
        for r in _read_outbox_rows(db_path, db_target="bacterial", table_name="sample_analysis_links")
        if r["operation"] == "delete"
    ]
    assert len(del_batches) == 1
    assert del_batches[0]["entity_id"] == "bat_1"
    assert len(del_links) == 1
    assert del_links[0]["entity_id"] == row_mapper.make_analysis_link_id("smp_b1", "annotation", "tsk_1")
    _ = write_hooks


def test_matching_store_and_sequence_hooks(tmp_path: Path) -> None:
    from src.backend.services.cloud_db import write_hooks

    strain_db_path = tmp_path / "strain.db"
    seq_db_path = tmp_path / "sequences.db"
    isolated_seq_path = tmp_path / "isolated" / "only_seq.db"

    strain_db = StrainDBManager(strain_db_path)
    assert strain_db.save_records_batch(
        [
            {
                "id": "smp_p1",
                "name": "Phage-1",
                "sampleType": "Phage",
                "sampleCode": "SMPS0001",
                "codeCategory": "P",
                "codeGenus": "SMPS",
                "codeSerial": 1,
            },
            {
                "id": "smp_b2",
                "name": "Host-2",
                "sampleType": "Bacteria",
                "sampleCode": "SMBS0002",
                "codeCategory": "B",
                "codeGenus": "SMBS",
                "codeSerial": 2,
            },
        ]
    )

    store = MatchingStore(strain_db_path)
    panel = store.upsert_panel({"id": "pnl_1", "name": "沙门氏菌裂解谱"})
    assert panel["id"] == "pnl_1"

    ext_key = "conn1:row99"
    res = store.upsert_assays_batch(
        [
            {
                "panel_id": "pnl_1",
                "phage_sample_id": "smp_p1",
                "phage_name": "Phage-1",
                "host_strain_id": "smp_b2",
                "host_name": "Host-2",
                "spot_grade": "+++",
                "source_type": "connector",
                "source_connector_id": "conn1",
                "external_row_key": ext_key,
            }
        ]
    )
    assert res["count"] == 1
    local_assay_id = res["items"][0]["id"]
    expected_cloud_assay_id = row_mapper.make_assay_id(ext_key)

    store.save_od_curve(
        local_assay_id,
        [{"t": 0.0, "od": 0.1}, {"t": 1.0, "od": 0.12}],
        [{"t": 0.0, "od": 0.1}, {"t": 1.0, "od": 0.8}],
    )
    assert store.delete_panel("pnl_1", cascade_assays=True) is True

    panel_events = _read_outbox_rows(strain_db_path, db_target="viral", table_name="matching_panels")
    assert [e["operation"] for e in panel_events] == ["upsert", "delete"]

    assay_events = _read_outbox_rows(strain_db_path, db_target="viral", table_name="phage_host_assays")
    assert all(e["entity_id"] == expected_cloud_assay_id for e in assay_events)
    assert assay_events[0]["payload"]["phage_code"] == "SMPS0001"
    assert assay_events[-1]["operation"] == "delete"

    curve_events = _read_outbox_rows(strain_db_path, db_target="viral", table_name="phage_assay_curves")
    assert any(e["operation"] == "upsert" and e["entity_id"] == expected_cloud_assay_id for e in curve_events)
    assert curve_events[-1]["operation"] == "delete"

    # SequenceDBManager 同目录存在 strain.db 时触发出队，细菌 WGS 降级置空正文
    events: List[str] = []
    write_hooks.register_local_write_listener(events.append)
    try:
        seq_mgr = SequenceDBManager(seq_db_path)
        assert seq_mgr.save_sequence(
            {
                "id": "seq_wgs_1",
                "sampleId": "smp_b2",
                "sampleCode": "SMBS0002",
                "seqType": "WGS",
                "title": "Draft Genome",
                "sequence": "ATGC" * 50,
            }
        )
        assert "bacterial" in events
        seq_outbox = _read_outbox_rows(strain_db_path, db_target="bacterial", table_name="bacterial_sequences")
        assert len(seq_outbox) == 1
        assert seq_outbox[0]["payload"]["sequence_text"] is None
        assert seq_outbox[0]["payload"]["seq_sha256"]

        assert seq_mgr.delete_sequences_by_sample("smp_b2") is True
        seq_outbox_after = _read_outbox_rows(
            strain_db_path, db_target="bacterial", table_name="bacterial_sequences"
        )
        assert seq_outbox_after[-1]["operation"] == "delete"
    finally:
        write_hooks.unregister_local_write_listener(events.append)

    # 独立测试序列库在无 strain.db 时零污染
    iso_mgr = SequenceDBManager(isolated_seq_path)
    assert iso_mgr.save_sequence(
        {
            "id": "seq_iso_1",
            "sampleId": "smp_b2",
            "sampleCode": "SMBS0002",
            "seqType": "16S",
            "sequence": "ATGCGT",
        }
    )
    assert not (isolated_seq_path.parent / "strain.db").exists()


def test_hook_failure_never_blocks_local_save(tmp_path: Path) -> None:
    db_path = tmp_path / "strain.db"
    db = StrainDBManager(db_path)

    with patch.object(
        outbox_store,
        "enqueue_sample_move_or_delete_with_slots",
        side_effect=RuntimeError("simulated outbox failure"),
    ):
        ok = db.save_records_batch(
            [
                {
                    "id": "smp_safe",
                    "name": "SafeStrain",
                    "sampleType": "Bacteria",
                    "sampleCode": "QDBA0099",
                }
            ]
        )
        assert ok is True

    records = db.load_all_data()["records"]
    assert len(records) == 1
    assert records[0]["id"] == "smp_safe"


def test_allocation_guard_probe_temp_code_and_promote(tmp_path: Path) -> None:
    from src.backend.services.cloud_db import allocation_guard

    # 1. 云端在线探针正常返回
    fake_cursor = _FakeCloudCursor(
        sample_rows=[("QDBA0012", 12), ("QDBA0015", 15)],
        slot_rows=[("QDBA-AE#061",), ("QDBA-AE#062",), ("QDBA-AE#063",)],
    )
    res = allocation_guard.probe_cloud_occupied_codes_and_slots(
        "bacterial",
        "QDBA",
        box_ids=["QDBA-AE"],
        connection_factory=lambda: _FakeCloudConn(fake_cursor),
    )
    assert res["online"] is True
    assert res["degraded"] is False
    assert res["max_serial"] == 15
    assert res["occupied_codes"] == ["QDBA0012", "QDBA0015"]
    assert res["occupied_slots_by_box"] == {"QDBA-AE": [61, 62, 63]}

    # 2. 云端异常 / 无 pymysql 优雅降级
    err_cursor = _FakeCloudCursor(raise_on_execute=TimeoutError("connect timed out"))
    degraded = allocation_guard.probe_cloud_occupied_codes_and_slots(
        "bacterial",
        "QDBA",
        box_ids=["QDBA-AE"],
        connection_factory=lambda: _FakeCloudConn(err_cursor),
    )
    assert degraded["online"] is False
    assert degraded["degraded"] is True
    assert degraded["max_serial"] == 0
    assert degraded["occupied_codes"] == []
    assert degraded["occupied_slots_by_box"] == {}

    with patch.object(allocation_guard, "_load_pymysql_module", return_value=None):
        no_driver = allocation_guard.probe_cloud_occupied_codes_and_slots("bacterial", "QDBA")
        assert no_driver["online"] is False
        assert no_driver["degraded"] is True

    # 3. 临时编号生成
    tmp_code = allocation_guard.generate_offline_temp_code("dev_42f405a1b2c3d4e5", 1)
    assert tmp_code == "TMP-42F405-0001"

    # 4. 临时编号转正与同事务 Outbox
    db_path = tmp_path / "strain.db"
    db = StrainDBManager(db_path)
    assert db.save_records_batch(
        [
            {
                "id": "smp_tmp_1",
                "name": "TempAero",
                "sampleType": "Bacteria",
                "sampleCode": tmp_code,
                "codeCategory": "B",
                "codeGenus": "QDBA",
                "codeSerial": 0,
                "boxId": "QDBA-AE",
                "position": "QDBA-AE-01~03",
            }
        ]
    )

    with pytest.raises(ValueError, match="TMP-"):
        allocation_guard.promote_temp_sample_codes(
            "bacterial",
            [{"sample_id": "smp_tmp_1", "new_sample_code": "TMP-42F405-0002"}],
            strain_db_path=db_path,
        )

    promote_res = allocation_guard.promote_temp_sample_codes(
        "bacterial",
        [
            {
                "sample_id": "smp_tmp_1",
                "new_sample_code": "QDBA0088",
                "box_id": "QDBA-AF",
                "position": "QDBA-AF-04~06",
            }
        ],
        strain_db_path=db_path,
    )
    assert promote_res["promoted_count"] == 1

    rec = db.load_all_data()["records"][0]
    assert rec["sampleCode"] == "QDBA0088"
    assert rec["codeGenus"] == "QDBA"
    assert rec["codeSerial"] == 88
    assert rec["boxId"] == "QDBA-AF"
    assert rec["position"] == "QDBA-AF-04~06"

    sample_outbox = _read_outbox_rows(db_path, db_target="bacterial", table_name="bacterial_samples")
    assert sample_outbox[-1]["payload"]["sample_code"] == "QDBA0088"
    slot_outbox = _read_outbox_rows(db_path, db_target="bacterial", table_name="sample_slot_occupancies")
    assert any(
        r["operation"] == "delete" and r["payload"]["box_id"] == "QDBA-AE" and r["payload"]["slot_number"] == 1
        for r in slot_outbox
    )
    assert any(
        r["operation"] == "upsert" and r["payload"]["box_id"] == "QDBA-AF" and r["payload"]["slot_number"] == 4
        for r in slot_outbox
    )


def test_matching_non_cascade_delete_lysis_and_strain_subtables(tmp_path: Path) -> None:
    db_path = tmp_path / "strain.db"
    db = StrainDBManager(db_path)
    assert db.save_records_batch(
        [
            {
                "id": "smp_p9",
                "name": "Phage-9",
                "sampleType": "Phage",
                "sampleCode": "SMPS0009",
                "codeCategory": "P",
                "codeGenus": "SMPS",
                "codeSerial": 9,
            },
            {
                "id": "smp_b9",
                "name": "Host-9",
                "sampleType": "Bacteria",
                "sampleCode": "SMBS0009",
                "codeCategory": "B",
                "codeGenus": "SMBS",
                "codeSerial": 9,
            },
        ]
    )

    # StrainDBManager 直接删子表与宿主谱测定
    assay = db.upsert_host_assay(
        {
            "id": "asy_direct_1",
            "phageSampleId": "smp_p9",
            "hostStrainId": "smp_b9",
            "hostName": "Host-9",
            "lysisScore": 3,
        }
    )
    assert assay is not None
    assert db.delete_host_assay("asy_direct_1") is True

    batch = db.upsert_sample_batch({"id": "bat_9", "sampleId": "smp_p9", "batchCode": "P2"})
    assert batch is not None
    assert db.delete_sample_batch("bat_9") is True

    link = db.upsert_analysis_link(
        {"sampleId": "smp_p9", "module": "phage_discovery", "taskId": "tsk_9"}
    )
    assert link is not None
    assert db.delete_analysis_link(link["id"]) is True

    # MatchingStore 非级联删 panel + lysis_links + auto_create_missing_records
    store = MatchingStore(db_path)
    store.upsert_panel({"id": "pnl_keep", "name": "保留测定面板"})
    res = store.upsert_assays_batch(
        [
            {
                "id": "asy_keep_1",
                "panel_id": "pnl_keep",
                "phage_sample_id": "smp_p9",
                "phage_name": "Phage-9",
                "host_strain_id": "smp_b9",
                "host_name": "Host-9",
                "spot_grade": "++",
            }
        ]
    )
    assert res["count"] == 1
    assert store.delete_panel("pnl_keep", cascade_assays=False) is True

    assay_rows = _read_outbox_rows(db_path, db_target="viral", table_name="phage_host_assays")
    assert assay_rows[-1]["entity_id"] == "asy_keep_1"
    assert assay_rows[-1]["operation"] == "upsert"
    assert assay_rows[-1]["payload"]["panel_id"] is None

    lysis_res = store.save_lysis_links(
        {
            "anchor_type": "phage",
            "anchor_record_id": "smp_p9",
            "targets": [{"record_id": "smp_b9", "spot_grade": "+++"}],
        }
    )
    assert lysis_res["created_count"] + lysis_res["updated_count"] == 1
    lysis_assay_id = lysis_res["items"][0]["id"]
    assert store.delete_lysis_link(lysis_assay_id) is True

    assay_rows_after = _read_outbox_rows(db_path, db_target="viral", table_name="phage_host_assays")
    assert assay_rows_after[-1]["entity_id"] == lysis_assay_id
    assert assay_rows_after[-1]["operation"] == "delete"

    # auto_create_missing_records
    created_res = store.auto_create_missing_records(
        [{"role": "phage", "name": "Phage-Auto", "sample_code": "SMPS0088"}]
    )
    assert created_res["created_count"] == 1
    auto_id = created_res["records"][0]["id"]
    viral_samples = _read_outbox_rows(db_path, db_target="viral", table_name="viral_samples")
    assert any(r["entity_id"] == auto_id and r["operation"] == "upsert" for r in viral_samples)


def test_matching_plates_and_wells_outbox_mapper_and_applier(tmp_path: Path) -> None:
    from src.backend.services.biobank.matching_plates import generate_plates, submit_readings
    from src.backend.services.biobank.matching_store import MatchingStore
    from src.backend.services.cloud_db import local_applier, row_mapper

    db_path = tmp_path / "strain.db"
    store = MatchingStore(db_path=db_path)
    panel = store.upsert_panel({"name": "云同步配型实验"})
    gen = generate_plates(
        store,
        panel["id"],
        {
            "hosts": [{"id": "h1", "name": "HJBV0001", "species": "Vibrio"}],
            "phages": [{"id": "p1", "name": "HJPV0001"}],
            "layout": {
                "shape": "square",
                "points": [
                    {"label": "A1", "index": 0, "row": 0, "col": 0, "x": 0.25, "y": 0.25},
                    {"label": "A2", "index": 1, "row": 0, "col": 1, "x": 0.75, "y": 0.25},
                ],
            },
            "experiment_code": "E1214",
        },
    )
    plate_id = gen["plates"][0]["id"]
    submit_readings(store, plate_id, [{"well_label": "A1", "spot_grade": "CL"}])

    plate_events = _read_outbox_rows(db_path, db_target="viral", table_name="matching_plates")
    well_events = _read_outbox_rows(db_path, db_target="viral", table_name="matching_plate_wells")
    assay_events = _read_outbox_rows(db_path, db_target="viral", table_name="phage_host_assays")
    assert any(e["entity_id"] == plate_id and e["payload"]["status"] == "read" for e in plate_events)
    assert len(well_events) >= 2
    assert any(e["payload"].get("plate_id") == plate_id and e["payload"].get("well_label") == "A1" for e in assay_events)

    # 验证 row_mapper 提取与 local_applier 拉取落地闭环
    extracted = row_mapper.extract_local_rows_for_target(
        "viral", strain_db_path=db_path, sequences_db_path=tmp_path / "seq.db"
    )
    assert len(extracted["matching_plates"]) == 1
    assert len(extracted["matching_plate_wells"]) == 2
    assert extracted["matching_panels"][0]["experiment_code"] == "E1214"
    assert extracted["phage_host_assays"][0]["plate_id"] == plate_id

    replica_db = tmp_path / "replica.db"
    replica_seq = tmp_path / "replica_seq.db"
    local_applier.ensure_local_biobank_schema(strain_db_path=replica_db, sequences_db_path=replica_seq)
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(replica_db)) as s_conn, closing(sqlite3.connect(replica_seq)) as q_conn:
        for tbl in ("matching_panels", "matching_plates", "matching_plate_wells", "phage_host_assays"):
            local_applier.apply_pulled_page_in_tx(
                s_conn, q_conn, db_target="viral", table_name=tbl, rows=extracted[tbl]
            )
        s_conn.commit()
        assert s_conn.execute("SELECT COUNT(*) FROM matching_plates").fetchone()[0] == 1
        assert s_conn.execute("SELECT COUNT(*) FROM matching_plate_wells").fetchone()[0] == 2
        assert s_conn.execute("SELECT plate_id, well_label FROM phage_host_assays").fetchone() == (plate_id, "A1")


def test_online_strain_sync_enqueues_outbox_and_emits_after_commit(tmp_path: Path) -> None:
    """验证菌株/噬菌体入库表在线同步的新增、更新与缺失删除均写入 Outbox 并广播目标库。"""
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.services.cloud_db import write_hooks

    db_path = tmp_path / "strain.db"
    StrainDBManager(db_path)

    csv_path = tmp_path / "phage_and_strain_sheet.csv"
    csv_path.write_text(
        "\n".join(
            [
                "编号,种名,菌株来源,保存位置,入库时间",
                "SMPS0101,Vibrio phage vB_VspP_101,海水,SMPS-AA-01~03,2026-12-14",
                "SMBS0101,Vibrio parahaemolyticus,沉积物,SMBS-AA-01~03,2026-12-14",
            ]
        ),
        encoding="utf-8",
    )

    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=BiobankSecretStore(store_path=tmp_path / "secrets.json"),
        plugin_manager=ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins"),
        snapshots_dir=tmp_path / "snapshots",
    )
    connector = pipeline.create_connector(
        {
            "plugin_id": "local_file_sync",
            "name": "入库表同步钩子测试",
            "target_type": "strain_records",
            "config": {"path": str(csv_path)},
        }
    )

    emitted: List[str] = []
    write_hooks.register_local_write_listener(emitted.append)
    try:
        # 1. 首次新增：噬菌体入 viral_samples，细菌入 bacterial_samples
        run1 = pipeline.commit_sync(connector["id"])
        assert run1["inserted_count"] == 2
        assert "viral" in emitted
        assert "bacterial" in emitted

        viral_events = _read_outbox_rows(db_path, db_target="viral", table_name="viral_samples")
        bact_events = _read_outbox_rows(db_path, db_target="bacterial", table_name="bacterial_samples")
        assert any(e["operation"] == "upsert" and e["payload"].get("sample_code") == "SMPS0101" for e in viral_events)
        assert any(e["operation"] == "upsert" and e["payload"].get("sample_code") == "SMBS0101" for e in bact_events)

        # 2. 更新噬菌体来源 + 远端移除细菌记录（触发 delete 墓碑）
        emitted.clear()
        csv_path.write_text(
            "\n".join(
                [
                    "编号,种名,菌株来源,保存位置,入库时间",
                    "SMPS0101,Vibrio phage vB_VspP_101,近岸海水复核,SMPS-AA-04~06,2026-12-14",
                ]
            ),
            encoding="utf-8",
        )
        run2 = pipeline.commit_sync(connector["id"], conflict_strategy="overwrite_remote")
        assert run2["updated_count"] == 1
        assert "viral" in emitted
        assert "bacterial" in emitted

        viral_after = _read_outbox_rows(db_path, db_target="viral", table_name="viral_samples")
        assert viral_after[-1]["operation"] == "upsert"
        assert viral_after[-1]["payload"].get("sample_code") == "SMPS0101"
        assert viral_after[-1]["payload"].get("source") == "近岸海水复核"

        viral_slots = _read_outbox_rows(db_path, db_target="viral", table_name="sample_slot_occupancies")
        assert any(
            e["operation"] == "delete" and e["payload"].get("box_id") == "SMPS-AA" and e["payload"].get("slot_number") == 1
            for e in viral_slots
        )
        assert any(
            e["operation"] == "upsert" and e["payload"].get("box_id") == "SMPS-AA" and e["payload"].get("slot_number") == 4
            for e in viral_slots
        )

        bact_after = _read_outbox_rows(db_path, db_target="bacterial", table_name="bacterial_samples")
        assert bact_after[-1]["operation"] == "delete"
        assert bact_after[-1]["payload"].get("sample_code") == "SMBS0101"
    finally:
        write_hooks.unregister_local_write_listener(emitted.append)


