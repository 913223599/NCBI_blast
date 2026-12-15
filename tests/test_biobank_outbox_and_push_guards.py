# -*- coding: utf-8 -*-
"""批次 4 P0 回归测试：保藏/挪盒/附件 Outbox 事务钩子、云推送只读守卫与并发互斥锁、StrainDB 代际重连。"""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import closing
from pathlib import Path

import pytest

from src.backend.services.biobank.freezer_box_transfer import commit_move_boxes
from src.backend.services.biobank.preservation_service import PreservationService
from src.backend.services.biobank.schema import ensure_biobank_schema
from src.backend.services.biobank.storage_archive import BiobankArchiveService
from src.backend.services.cloud_db import outbox_store, push_engine, write_hooks
from src.backend.strain_db import StrainDBManager

pytestmark = pytest.mark.offline


def _init_temp_strain_db(tmp_path: Path) -> Path:
    db_path = tmp_path / "biobank_test.db"
    mgr = StrainDBManager(db_path=db_path)
    mgr._close_connection()
    with closing(sqlite3.connect(db_path)) as conn:
        ensure_biobank_schema(conn.cursor())
        outbox_store.ensure_outbox_schema(conn)
        conn.commit()
    return db_path


def test_preservation_commit_enqueues_outbox_and_notifies_listener(tmp_path: Path) -> None:
    db_path = _init_temp_strain_db(tmp_path)
    svc = PreservationService(db_path=db_path)

    notified: list[str] = []
    write_hooks.register_local_write_listener(notified.append)
    try:
        prepared_items = [
            {
                "id": "item_001",
                "record_id": "rec_pres_001",
                "sample_code": "YB01001",
                "source_flag": "-",
                "genus_code": "YB01",
                "sheet_name": "YB01",
                "serial_number": 1,
                "species_cn": "大肠埃希菌",
                "species_latin": "Escherichia coli",
                "box_id": "YB01-B1",
                "box_code": "YB01-B1",
                "position": "YB01-B1 (1-3)",
                "slot_range": "1-3",
                "tube_slots": ["1", "2", "3"],
                "storage_date": "2026-12-15",
                "sample_type": "Bacteria",
                "code_category": "Bacteria",
                "original_code": "ORIG-1",
                "country": "武汉",
                "source": "水样",
                "host": "",
                "sequence": "",
            }
        ]
        committed_items, _ = svc._persist_preservation_in_conn(
            batch_id="batch_test_001",
            connector=None,
            source_module="manual",
            sync_to_remote=False,
            prepared_items=prepared_items,
            freezers=[],
            binding_plan={"item_bindings": [{}]},
            tsv_by_sheet={},
        )
        created_rec_id = committed_items[0]["record_id"]
    finally:
        write_hooks.unregister_local_write_listener(notified.append)

    with closing(sqlite3.connect(db_path)) as conn:
        rows = conn.execute(
            "SELECT db_target, table_name, entity_id, operation FROM sync_outbox WHERE status = 'pending'"
        ).fetchall()

    tables_and_entities = {(r[0], r[1], r[2], r[3]) for r in rows}
    assert ("bacterial", "bacterial_samples", created_rec_id, "upsert") in tables_and_entities
    assert any(t == "sample_slot_occupancies" for _, t, _, _ in tables_and_entities)
    assert "bacterial" in notified


def test_move_boxes_enqueues_records_and_freezer_outbox(tmp_path: Path) -> None:
    db_path = _init_temp_strain_db(tmp_path)
    structure = [
        {
            "id": "s1",
            "name": "第1层",
            "cabinets": [
                {
                    "id": "c1",
                    "name": "A架",
                    "drawers": [
                        {
                            "id": "d1",
                            "name": "1抽屉",
                            "boxes": [
                                {
                                    "id": "box_src",
                                    "name": "YB01-B1",
                                    "rows": 10,
                                    "cols": 10,
                                    "positions": [
                                        {"label": "1", "occupied": True, "sampleId": "rec_move_1"},
                                        {"label": "2", "occupied": False, "sampleId": None},
                                    ],
                                },
                                {
                                    "id": "box_dst",
                                    "name": "空盒-2",
                                    "rows": 10,
                                    "cols": 10,
                                    "positions": [
                                        {"label": "1", "occupied": False, "sampleId": None},
                                        {"label": "2", "occupied": False, "sampleId": None},
                                    ],
                                },
                            ],
                        }
                    ],
                }
            ],
        }
    ]
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute(
            "INSERT INTO freezers (id, name, model, location, structure, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("f1", "1号冰箱", "M1", "L1", json.dumps(structure, ensure_ascii=False), "2026-01-01", "2026-01-01"),
        )
        conn.execute(
            """
            INSERT INTO records (
                id, name, species, sample_type, freezer_id, shelf_id, cabinet_id, drawer_id, box_id, position,
                sample_code, code_category, metadata, added_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "rec_move_1",
                "YB01001",
                "Escherichia coli",
                "Bacteria",
                "f1",
                "s1",
                "c1",
                "d1",
                "box_src",
                "1",
                "YB01001",
                "Bacteria",
                json.dumps({"tubeSlots": ["1"], "physicalBoxId": "box_src"}, ensure_ascii=False),
                "2026-01-01",
            ),
        )
        conn.commit()

        notified: list[str] = []
        write_hooks.register_local_write_listener(notified.append)
        try:
            commit_move_boxes(
                conn,
                moves=[
                    {
                        "source": {"freezer_id": "f1", "shelf_id": "s1", "cabinet_id": "c1", "drawer_id": "d1", "box_id": "box_src"},
                        "target": {"freezer_id": "f1", "shelf_id": "s1", "cabinet_id": "c1", "drawer_id": "d1", "box_id": "box_dst"},
                    }
                ],
                mode="move",
            )
        finally:
            write_hooks.unregister_local_write_listener(notified.append)

        rows = conn.execute(
            "SELECT db_target, table_name, entity_id, operation FROM sync_outbox WHERE status = 'pending'"
        ).fetchall()

    events = {(r[0], r[1], r[2], r[3]) for r in rows}
    assert ("bacterial", "bacterial_samples", "rec_move_1", "upsert") in events
    assert ("bacterial", "freezers", "f1", "upsert") in events
    assert "bacterial" in notified


def test_attachment_save_and_delete_enqueue_outbox(tmp_path: Path) -> None:
    db_path = _init_temp_strain_db(tmp_path)
    archive = BiobankArchiveService(db_path=db_path, storage_dir=tmp_path / "attachments")

    notified: list[str] = []
    write_hooks.register_local_write_listener(notified.append)
    try:
        att = archive.save_attachment(
            entity_type="panel",
            entity_id="panel_01",
            file_name="plate.txt",
            content_bytes=b"hello plate",
            notes="test",
        )
        att_id = att["id"]
        with closing(sqlite3.connect(db_path)) as conn:
            upsert_rows = conn.execute(
                "SELECT db_target, table_name, entity_id, operation FROM sync_outbox WHERE entity_id = ?",
                (att_id,),
            ).fetchall()
        assert ("viral", "biobank_attachments", att_id, "upsert") in set(upsert_rows)

        assert archive.delete_attachment(att_id) is True
        with closing(sqlite3.connect(db_path)) as conn:
            del_rows = conn.execute(
                "SELECT db_target, table_name, entity_id, operation FROM sync_outbox WHERE entity_id = ? AND operation = 'delete'",
                (att_id,),
            ).fetchall()
        assert ("viral", "biobank_attachments", att_id, "delete") in set(del_rows)
        assert "viral" in notified
    finally:
        write_hooks.unregister_local_write_listener(notified.append)


def test_push_engine_enforces_read_only_mode_guard(tmp_path: Path) -> None:
    db_path = _init_temp_strain_db(tmp_path)
    outbox_store.set_sync_enabled(True, db_path=db_path)
    outbox_store.set_read_only_mode(True, db_path=db_path)

    conn_called = False

    def _boom_conn():
        nonlocal conn_called
        conn_called = True
        raise AssertionError("read_only_mode 开启时严禁建连推送")

    res = push_engine.push_outbox_to_cloud(
        "bacterial",
        dry_run=False,
        strain_db_path=db_path,
        outbox_db_path=db_path,
        connection_factory=_boom_conn,
    )
    assert res["ok"] is False
    assert res["error_code"] == "read_only_mode"
    assert conn_called is False


def test_push_engine_blocks_concurrent_push_for_same_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = _init_temp_strain_db(tmp_path)
    outbox_store.set_sync_enabled(True, db_path=db_path)
    outbox_store.set_read_only_mode(False, db_path=db_path)

    entered = threading.Event()
    release = threading.Event()
    orig_fold = outbox_store.fold_pending_outbox

    def _slow_fold(*args, **kwargs):
        entered.set()
        release.wait(timeout=5)
        return orig_fold(*args, **kwargs)

    monkeypatch.setattr(outbox_store, "fold_pending_outbox", _slow_fold)

    first_res: dict = {}

    def _worker():
        first_res.update(
            push_engine.push_outbox_to_cloud(
                "bacterial",
                dry_run=False,
                strain_db_path=db_path,
                outbox_db_path=db_path,
            )
        )

    t = threading.Thread(target=_worker)
    t.start()
    assert entered.wait(timeout=3), "首个推送线程未及时进入临界区"

    second_res = push_engine.push_outbox_to_cloud(
        "bacterial",
        dry_run=False,
        strain_db_path=db_path,
        outbox_db_path=db_path,
    )
    release.set()
    t.join(timeout=5)

    assert second_res["ok"] is False
    assert second_res["error_code"] == "sync_in_progress"
    assert first_res.get("ok") is True


def test_strain_db_busy_timeout_and_cross_thread_close_recovery(tmp_path: Path) -> None:
    db_path = tmp_path / "strain_thread_recovery.db"
    mgr = StrainDBManager(db_path=db_path)

    result_box: dict = {}

    def _thread_b_open_then_reopen():
        c1 = mgr._get_connection()
        result_box["timeout_before"] = c1.execute("PRAGMA busy_timeout").fetchone()[0]
        # 通知主线程关闭全部受管连接
        closed_ready.set()
        main_closed.wait(timeout=5)
        # 再次获取连接必须自动重建，不得复用已关闭连接抛 ProgrammingError
        c2 = mgr._get_connection()
        result_box["alive_after"] = c2.execute("SELECT 1").fetchone()[0]

    closed_ready = threading.Event()
    main_closed = threading.Event()
    t = threading.Thread(target=_thread_b_open_then_reopen)
    t.start()
    assert closed_ready.wait(timeout=5)
    mgr._close_connection()
    main_closed.set()
    t.join(timeout=5)
    mgr._close_connection()

    assert result_box.get("timeout_before", 0) >= 5000
    assert result_box.get("alive_after") == 1
