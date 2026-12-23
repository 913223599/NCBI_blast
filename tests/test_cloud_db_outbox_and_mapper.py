# -*- coding: utf-8 -*-
"""Phase 2A 云端同步行映射器与本地 Outbox 存储单元测试（TDD）。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any, Dict

import pytest

from src.backend.services.cloud_db import (
    SYNC_TABLE_REGISTRY,
    get_tables_for_profile,
)
from src.backend.services.cloud_db.outbox_store import (
    DEFAULT_SEQUENCES_DB_PATH,
    DEFAULT_STRAIN_DB_PATH,
    enqueue_local_snapshot,
    enqueue_outbox_event,
    enqueue_sample_move_or_delete_with_slots,
    ensure_outbox_schema,
    fold_pending_outbox,
    get_device_id,
    get_sync_enabled,
    get_sync_status,
    list_conflicts,
    mark_outbox_items,
    record_conflict,
    requeue_failed_outbox,
    save_last_push_summary,
    set_sync_enabled,
)
from src.backend.services.cloud_db.row_mapper import (
    ROW_PAYLOAD_MAX_BYTES,
    SEQUENCE_INLINE_MAX_BYTES,
    TEMP_CODE_PREFIX,
    compact_freezer_structure_json,
    estimate_row_utf8_bytes,
    expand_freezer_structure_json,
    extract_local_rows_for_target,
    is_sequence_degraded,
    is_temp_sample_code,
    make_analysis_link_id,
    make_assay_id,
    make_slot_occupancy_id,
    sanitize_storage_uri,
    validate_and_normalize_row,
)

pytestmark = pytest.mark.offline


def _create_sample_local_dbs(tmp_path: Path) -> tuple[Path, Path]:
    """在临时目录构造贴近真实结构的 strain.db 与 sequences.db。"""
    strain_db = tmp_path / "strain.db"
    seq_db = tmp_path / "sequences.db"

    with sqlite3.connect(strain_db) as conn:
        cur = conn.cursor()
        cur.execute(
            """
            CREATE TABLE freezers (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                model TEXT,
                location TEXT,
                structure TEXT,
                created_at TEXT,
                updated_at TEXT
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE records (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                accession TEXT,
                species TEXT,
                strain TEXT,
                sample_type TEXT,
                sequence_type TEXT,
                source TEXT,
                host TEXT,
                collection_date TEXT,
                freezer_id TEXT,
                shelf_id TEXT,
                cabinet_id TEXT,
                drawer_id TEXT,
                box_id TEXT,
                position TEXT,
                metadata TEXT,
                added_at TEXT,
                sample_code TEXT,
                code_source TEXT,
                code_category TEXT,
                code_genus TEXT,
                code_species TEXT,
                code_passage INTEGER,
                code_serial INTEGER,
                sequence TEXT,
                country TEXT
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE biobank_genus_rules (
                genus_code TEXT PRIMARY KEY,
                genus_cn TEXT NOT NULL,
                genus_latin TEXT,
                sheet_name TEXT NOT NULL,
                is_builtin INTEGER DEFAULT 1,
                notes TEXT,
                created_at TEXT,
                updated_at TEXT
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE sample_batches (
                id TEXT PRIMARY KEY,
                sample_id TEXT NOT NULL,
                batch_code TEXT NOT NULL,
                passage_number INTEGER DEFAULT 0,
                initial_titer REAL,
                current_titer REAL,
                titer_unit TEXT DEFAULT 'PFU/mL',
                volume_ul REAL,
                storage_temp TEXT,
                measured_at TEXT,
                expires_at TEXT,
                notes TEXT,
                created_at TEXT,
                updated_at TEXT
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE matching_panels (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT,
                assay_method TEXT NOT NULL DEFAULT 'spot',
                default_metric TEXT NOT NULL DEFAULT 'lysis_score',
                default_conditions_json TEXT,
                connector_id TEXT,
                last_synced_at TEXT,
                is_local_archived INTEGER DEFAULT 1,
                created_at TEXT,
                updated_at TEXT
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE phage_host_assays (
                id TEXT PRIMARY KEY,
                phage_sample_id TEXT NOT NULL,
                host_strain_id TEXT,
                host_name TEXT NOT NULL,
                host_species TEXT,
                assay_type TEXT NOT NULL DEFAULT 'spot',
                lysis_score INTEGER DEFAULT 0,
                eop REAL,
                spot_grade TEXT,
                plaque_diameter_mm REAL,
                halo_diameter_mm REAL,
                moi REAL,
                assay_date TEXT,
                operator TEXT,
                notes TEXT,
                created_at TEXT,
                updated_at TEXT,
                panel_id TEXT,
                phage_name TEXT,
                condition_json TEXT,
                replicate_index INTEGER DEFAULT 1,
                growth_inhibition_pct REAL,
                auc_ratio REAL,
                od_curve_json TEXT,
                source_type TEXT DEFAULT 'manual',
                source_connector_id TEXT,
                external_row_key TEXT,
                synced_at TEXT,
                is_verified INTEGER DEFAULT 1
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE sample_analysis_links (
                id TEXT PRIMARY KEY,
                sample_id TEXT NOT NULL,
                module TEXT NOT NULL,
                task_id TEXT NOT NULL,
                task_name TEXT,
                status TEXT DEFAULT 'completed',
                summary_json TEXT,
                result_path TEXT,
                created_at TEXT,
                updated_at TEXT
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE biobank_attachments (
                id TEXT PRIMARY KEY,
                entity_type TEXT NOT NULL,
                entity_id TEXT NOT NULL,
                file_name TEXT NOT NULL,
                file_ext TEXT,
                mime_type TEXT,
                size_bytes INTEGER DEFAULT 0,
                sha256 TEXT,
                relative_path TEXT NOT NULL,
                notes TEXT,
                created_at TEXT
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE preservation_batches (
                id TEXT PRIMARY KEY,
                connector_id TEXT,
                source_module TEXT NOT NULL,
                status TEXT NOT NULL,
                total_items INTEGER DEFAULT 0,
                synced_items INTEGER DEFAULT 0,
                failed_items INTEGER DEFAULT 0,
                print_status TEXT DEFAULT 'pending',
                remote_error TEXT,
                tsv_by_sheet_json TEXT,
                created_at TEXT,
                updated_at TEXT
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE preservation_batch_items (
                id TEXT PRIMARY KEY,
                batch_id TEXT NOT NULL,
                record_id TEXT,
                sample_code TEXT NOT NULL,
                source_flag TEXT DEFAULT '-',
                genus_code TEXT NOT NULL,
                sheet_name TEXT NOT NULL,
                serial_number INTEGER NOT NULL,
                species_cn TEXT,
                species_latin TEXT,
                box_id TEXT NOT NULL,
                position TEXT NOT NULL,
                target_excel_row INTEGER,
                is_gap_fill INTEGER DEFAULT 0,
                storage_date TEXT,
                original_code TEXT,
                country TEXT,
                source TEXT,
                host TEXT,
                sequence TEXT,
                metadata_json TEXT,
                local_status TEXT DEFAULT 'pending',
                remote_status TEXT DEFAULT 'pending',
                print_status TEXT DEFAULT 'pending',
                error_message TEXT,
                created_at TEXT,
                updated_at TEXT
            )
            """
        )

        # 插入测试数据
        cur.execute(
            "INSERT INTO freezers VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                "frz_1",
                "1号超低温冰箱",
                "DW-86L",
                "302室",
                json.dumps([{"id": "sh_1", "name": "1层"}]),
                "2026-12-01T00:00:00Z",
                "2026-12-01T00:00:00Z",
            ),
        )
        cur.execute(
            "INSERT INTO biobank_genus_rules VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("QDBA", "气单胞菌属", "Aeromonas", "QDBA", 1, "", "2026-12-01T00:00:00Z", "2026-12-01T00:00:00Z"),
        )
        cur.execute(
            "INSERT INTO biobank_genus_rules VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("SMPS", "沙门氏菌噬菌体", "Salmonella phage", "SMPS", 1, "噬菌体属", "2026-12-01T00:00:00Z", "2026-12-01T00:00:00Z"),
        )
        cur.execute(
            "INSERT INTO biobank_genus_rules VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("CUST", "自定义细菌", "Custom", "CUST", 0, "常规细菌", "2026-12-01T00:00:00Z", "2026-12-01T00:00:00Z"),
        )

        bac_meta = {
            "speciesCn": "嗜水气单胞菌",
            "speciesLatin": "Aeromonas hydrophila",
            "storageDate": "2026-12-02",
            "rawOrigin": "江苏无锡",
            "hostSample": "鲫鱼肝脏",
            "virulenceGenes": "aerA,hlyA",
            "growthTemp": "28℃",
            "remoteRecordId": "rec_remote_01",
            "sourceSheet": "QDBA",
            "remoteRow": 12,
        }
        cur.execute(
            """
            INSERT INTO records (
                id, name, accession, species, strain, sample_type, sequence_type,
                source, host, collection_date, freezer_id, box_id, position,
                metadata, added_at, sample_code, code_source, code_category,
                code_genus, code_passage, code_serial, country
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "bac_1",
                "嗜水气单胞菌 0153",
                "ACC001",
                "Aeromonas hydrophila",
                "AH-153",
                "Bacteria",
                "16S",
                "池塘水",
                "鲫鱼",
                "2026-12-02",
                "frz_1",
                "QDBA-AE",
                "QDBA-AE-61~63",
                json.dumps(bac_meta, ensure_ascii=False),
                "2026-12-02T08:00:00Z",
                "QDBA0153",
                "-",
                "B",
                "QDBA",
                1,
                153,
                "江苏",
            ),
        )

        # 第二条细菌记录：通过 sample_type 大小写识别，且 position 为逗号分隔
        cur.execute(
            """
            INSERT INTO records (
                id, name, species, sample_type, box_id, position, metadata,
                added_at, sample_code, code_genus, code_serial
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "bac_2",
                "气单胞菌 0154",
                "Aeromonas",
                "bacteria",
                "QDBA-AE",
                "64,65",
                json.dumps({"tubeSlots": ["64", "65"]}),
                "2026-12-02T09:00:00Z",
                "QDBA0154",
                "QDBA",
                154,
            ),
        )

        phage_meta = {
            "phageOriginalCode": "Phage-SM-01",
            "initialHostCode": "SMBS0001",
            "optimalHostCode": "SMBS0002",
            "hostStrainCode": "QDBA0153",
            "hostStrainId": "bac_1",
            "maxTiter": "1e9 PFU/mL",
            "lifestyle": "Lytic",
            "sourceSheet": "SMPS",
        }
        cur.execute(
            """
            INSERT INTO records (
                id, name, species, sample_type, box_id, position, metadata,
                added_at, sample_code, code_source, code_category, code_genus, code_serial
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "vir_1",
                "沙门氏菌噬菌体 0001",
                "Salmonella phage",
                "Phage",
                "SMPS-AA",
                "5",
                json.dumps(phage_meta, ensure_ascii=False),
                "2026-12-02T10:00:00Z",
                "SMPS0001",
                "-",
                "P",
                "SMPS",
                1,
            ),
        )

        # 传代批次
        cur.execute(
            "INSERT INTO sample_batches (id, sample_id, batch_code, passage_number, titer_unit, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("bat_b1", "bac_1", "B-P1", 1, "CFU/mL", "2026-12-02T08:00:00Z", "2026-12-02T08:00:00Z"),
        )
        cur.execute(
            "INSERT INTO sample_batches (id, sample_id, batch_code, passage_number, titer_unit, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("bat_v1", "vir_1", "V-P1", 1, "PFU/mL", "2026-12-02T10:00:00Z", "2026-12-02T10:00:00Z"),
        )

        # 配型面板与配型明细（含 od_curve_json）
        cur.execute(
            "INSERT INTO matching_panels VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "panel_1",
                "水产配型面板",
                "描述",
                "liquid_od",
                "lysis_score",
                "{}",
                None,
                None,
                1,
                "2026-12-02T10:00:00Z",
                "2026-12-02T10:00:00Z",
            ),
        )
        cur.execute(
            """
            INSERT INTO phage_host_assays (
                id, phage_sample_id, host_strain_id, host_name, host_species,
                assay_type, lysis_score, spot_grade, assay_date, panel_id,
                phage_name, od_curve_json, source_type, external_row_key,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "local_assay_1",
                "vir_1",
                "bac_1",
                "QDBA0153",
                "Aeromonas hydrophila",
                "liquid_od",
                4,
                "+++",
                "2026-12-03",
                "panel_1",
                "SMPS0001",
                json.dumps({"t": [0, 1, 2], "od": [0.1, 0.12, 0.11]}),
                "sheet_sync",
                "sheet1::SMPS0001::QDBA0153::1",
                "2026-12-03T10:00:00Z",
                "2026-12-03T10:00:00Z",
            ),
        )
        cur.execute(
            """
            INSERT INTO phage_host_assays (
                id, phage_sample_id, host_strain_id, host_name, assay_type,
                lysis_score, panel_id, od_curve_json, external_row_key,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "local_assay_2",
                "vir_1",
                "bac_2",
                "QDBA0154",
                "spot",
                2,
                "panel_1",
                None,
                None,
                "2026-12-03T11:00:00Z",
                "2026-12-03T11:00:00Z",
            ),
        )

        # 分析任务联动
        cur.execute(
            "INSERT INTO sample_analysis_links VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "local_lnk_b1",
                "bac_1",
                "annotation",
                "task_anno_1",
                "基因注释任务1",
                "completed",
                json.dumps({"cds": 4100}),
                "storage/tasks/task_anno_1/result.tsv",
                "2026-12-03T12:00:00Z",
                "2026-12-03T12:00:00Z",
            ),
        )
        cur.execute(
            "INSERT INTO sample_analysis_links VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "local_lnk_v1",
                "vir_1",
                "phage_discovery",
                "task_ph_1",
                "噬菌体发现1",
                "completed",
                json.dumps({"score": 0.98}),
                "storage/tasks/task_ph_1/out.json",
                "2026-12-03T12:30:00Z",
                "2026-12-03T12:30:00Z",
            ),
        )

        # 附件
        cur.execute(
            "INSERT INTO biobank_attachments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "att_b1",
                "sample",
                "bac_1",
                "gel.png",
                ".png",
                "image/png",
                1024,
                "a" * 64,
                "storage/attachments/bac_1/gel.png",
                "电泳图",
                "2026-12-03T13:00:00Z",
            ),
        )
        cur.execute(
            "INSERT INTO biobank_attachments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "att_v1",
                "panel",
                "panel_1",
                "plate.jpg",
                ".jpg",
                "image/jpeg",
                2048,
                "b" * 64,
                "storage/attachments/panel_1/plate.jpg",
                "点斑图",
                "2026-12-03T13:10:00Z",
            ),
        )

        # 批量保藏批次及明细
        cur.execute(
            "INSERT INTO preservation_batches VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "pb_b1",
                None,
                "sangon_16s",
                "completed",
                1,
                1,
                0,
                "printed",
                None,
                json.dumps({"QDBA": "QDBA0153\t..."}),
                "2026-12-02T08:00:00Z",
                "2026-12-02T08:05:00Z",
            ),
        )
        cur.execute(
            """
            INSERT INTO preservation_batch_items (
                id, batch_id, record_id, sample_code, source_flag, genus_code,
                sheet_name, serial_number, species_cn, species_latin, box_id, position,
                sequence, metadata_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "pbi_b1",
                "pb_b1",
                "bac_1",
                "QDBA0153",
                "-",
                "QDBA",
                "QDBA",
                153,
                "嗜水气单胞菌",
                "Aeromonas hydrophila",
                "QDBA-AE",
                "QDBA-AE-61~63",
                "ATCGATCG",
                "{}",
                "2026-12-02T08:00:00Z",
                "2026-12-02T08:05:00Z",
            ),
        )

        cur.execute(
            "INSERT INTO preservation_batches VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "pb_v1",
                None,
                "manual",
                "completed",
                1,
                1,
                0,
                "pending",
                None,
                json.dumps({"SMPS": "SMPS0001\t..."}),
                "2026-12-02T10:00:00Z",
                "2026-12-02T10:05:00Z",
            ),
        )
        cur.execute(
            """
            INSERT INTO preservation_batch_items (
                id, batch_id, record_id, sample_code, source_flag, genus_code,
                sheet_name, serial_number, species_cn, species_latin, box_id, position,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "pbi_v1",
                "pb_v1",
                "vir_1",
                "SMPS0001",
                "-",
                "SMPS",
                "SMPS",
                1,
                "沙门氏菌噬菌体",
                "Salmonella phage",
                "SMPS-AA",
                "SMPS-AA-05",
                "2026-12-02T10:00:00Z",
                "2026-12-02T10:05:00Z",
            ),
        )
        conn.commit()

    with sqlite3.connect(seq_db) as conn:
        cur = conn.cursor()
        cur.execute(
            """
            CREATE TABLE sequences (
                id TEXT PRIMARY KEY,
                sample_id TEXT,
                sample_code TEXT,
                seq_type TEXT,
                title TEXT,
                sequence TEXT,
                seq_len INTEGER,
                gc_content REAL,
                metadata TEXT,
                added_at TEXT,
                created_at TEXT
            )
            """
        )
        cur.execute(
            "INSERT INTO sequences VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "seq_b1_16s",
                "bac_1",
                "QDBA0153",
                "16S",
                "16S rRNA",
                "ATCGATCGATCG",
                12,
                50.0,
                json.dumps({"storage_uri": "r2://biobank/16s/qdba0153.fasta"}),
                "2026-12-02T08:00:00Z",
                "2026-12-02T08:00:00Z",
            ),
        )
        cur.execute(
            "INSERT INTO sequences VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "seq_b1_wgs",
                "bac_1",
                "QDBA0153",
                "WGS",
                "Draft Genome",
                "ATGCCCAAAGGGTTT",
                15,
                53.33,
                json.dumps({"storageUri": "C:\\Users\\demo\\wgs.fasta"}),
                "2026-12-02T08:30:00Z",
                "2026-12-02T08:30:00Z",
            ),
        )
        cur.execute(
            "INSERT INTO sequences VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "seq_v1_genome",
                "vir_1",
                "SMPS0001",
                "Genome",
                "Phage Genome",
                "GGGAAATTTCCC",
                12,
                50.0,
                json.dumps({}),
                "2026-12-02T10:30:00Z",
                "2026-12-02T10:30:00Z",
            ),
        )
        conn.commit()

    return strain_db, seq_db


def test_constants_and_deterministic_uuids() -> None:
    assert SEQUENCE_INLINE_MAX_BYTES == 2 * 1024 * 1024
    assert ROW_PAYLOAD_MAX_BYTES == 4 * 1024 * 1024
    assert TEMP_CODE_PREFIX == "TMP-"

    slot_a1 = make_slot_occupancy_id("sample_a", "QDBA-AE", 61)
    slot_a1_again = make_slot_occupancy_id("sample_a", "QDBA-AE", 61)
    slot_b1 = make_slot_occupancy_id("sample_b", "QDBA-AE", 61)
    slot_a2 = make_slot_occupancy_id("sample_a", "QDBA-AE", 62)

    assert slot_a1 == slot_a1_again
    assert slot_a1 != slot_b1  # 孔位释放后新菌株复用不撞 PK
    assert slot_a1 != slot_a2

    assay_1 = make_assay_id("sheet1::SMPS0001::QDBA0153::1")
    assay_1_again = make_assay_id("sheet1::SMPS0001::QDBA0153::1")
    assay_2 = make_assay_id("sheet1::SMPS0001::QDBA0154::1")
    assert assay_1 == assay_1_again
    assert assay_1 != assay_2

    link_1 = make_analysis_link_id("bac_1", "annotation", "task_1")
    link_1_again = make_analysis_link_id("bac_1", "annotation", "task_1")
    link_2 = make_analysis_link_id("bac_1", "assembly", "task_1")
    assert link_1 == link_1_again
    assert link_1 != link_2


def test_temp_code_and_storage_uri_sanitization() -> None:
    assert is_temp_sample_code("TMP-20261207-001") is True
    assert is_temp_sample_code("  tmp-0001 ") is True
    assert is_temp_sample_code("QDBA0153") is False
    assert is_temp_sample_code("") is False

    allowed = (
        "r2://biobank/wgs/a.fa.gz",
        "s3://bucket/key",
        "oss://bucket/key",
        "cos://bucket/key",
        "https://example.org/seq.fa",
        "http://intranet.local/seq.fa",
        "smb://nas01/biobank/a.fa",
        "nas://lab/biobank/a.fa",
        "biobank://attachments/a.png",
    )
    for uri in allowed:
        assert sanitize_storage_uri(uri) == uri

    blocked = (
        r"C:\Users\alice\data\a.fa",
        r"F:\NCBI blast\storage\a.fa",
        "/Users/alice/a.fa",
        "/home/lab/a.fa",
        "file:///C:/data/a.fa",
        r"\\192.168.1.2\share\a.fa",
        "ftp://example.com/a.fa",
        "",
    )
    for uri in blocked:
        assert sanitize_storage_uri(uri) == ""


def test_estimate_row_utf8_bytes_and_payload_limit() -> None:
    sample_row: Dict[str, Any] = {
        "id": "pb_1",
        "device_id": "dev_1",
        "source_module": "manual",
        "status": "completed",
        "tsv_by_sheet_json": "中文测试",
    }
    byte_count = estimate_row_utf8_bytes(sample_row)
    assert byte_count > len("中文测试".encode("utf-8"))

    oversized_row = {
        "assay_id": "assay_big",
        "od_curve_json": "x" * ROW_PAYLOAD_MAX_BYTES,
    }
    norm, err = validate_and_normalize_row("viral", "phage_assay_curves", oversized_row)
    assert norm is None
    assert err is not None
    assert err["error_code"] == "row_payload_too_large"
    assert err["conflict_type"] == "payload_too_large"
    assert err["limit_bytes"] == ROW_PAYLOAD_MAX_BYTES
    assert err["actual_bytes"] >= ROW_PAYLOAD_MAX_BYTES


def test_validate_and_normalize_row_rules() -> None:
    # 1. TMP- 临时编号拦截
    norm_tmp, err_tmp = validate_and_normalize_row(
        "bacterial",
        "bacterial_samples",
        {"id": "s1", "sample_code": "tmp-999", "active_sample_code": "tmp-999", "extra_junk": 1},
    )
    assert norm_tmp is None
    assert err_tmp is not None
    assert err_tmp["error_code"] == "temp_sample_code_blocked"
    assert err_tmp["conflict_type"] == "temp_sample_code"

    # 2. 剔除虚拟生成列与冗余列
    norm_sample, err_sample = validate_and_normalize_row(
        "bacterial",
        "bacterial_samples",
        {
            "id": "s1",
            "sample_code": "QDBA0153",
            "active_sample_code": "QDBA0153",
            "non_existent_col": "drop_me",
        },
    )
    assert err_sample is None
    assert norm_sample is not None
    assert "active_sample_code" not in norm_sample
    assert "non_existent_col" not in norm_sample
    assert norm_sample["sample_code"] == "QDBA0153"

    # 3. 细菌 WGS 自动降级 + sha256/len 补算 + storage_uri 清洗
    raw_wgs = {
        "id": "seq_wgs",
        "sample_id": "s1",
        "sample_code": "QDBA0153",
        "seq_type": "whole_genome",
        "sequence_text": "ATCGATCG",
        "storage_uri": r"F:\secret\local.fasta",
    }
    norm_wgs, err_wgs = validate_and_normalize_row("bacterial", "bacterial_sequences", raw_wgs)
    assert err_wgs is None
    assert norm_wgs is not None
    assert norm_wgs["sequence_text"] is None
    assert is_sequence_degraded(raw_wgs, norm_wgs) is True
    assert norm_wgs["storage_uri"] == ""

    # 4. 细菌 全基因组 中文别名也降级
    raw_wgs_cn = {
        "id": "seq_wgs_cn",
        "sample_id": "s1",
        "seq_type": "全基因组",
        "sequence_text": "ATCG",
    }
    norm_wgs_cn, err_wgs_cn = validate_and_normalize_row("bacterial", "bacterial_sequences", raw_wgs_cn)
    assert err_wgs_cn is None
    assert norm_wgs_cn is not None
    assert norm_wgs_cn["sequence_text"] is None
    assert is_sequence_degraded(raw_wgs_cn, norm_wgs_cn) is True

    # 5. 常规 16S 小于 2 MiB 保留正文并补算 sha256 与 seq_len
    raw_16s = {
        "id": "seq_16s",
        "sample_id": "s1",
        "seq_type": "16S",
        "sequence_text": "ATCGATCG",
        "storage_uri": "r2://biobank/16s/qdba0153.fa",
    }
    norm_16s, err_16s = validate_and_normalize_row("bacterial", "bacterial_sequences", raw_16s)
    assert err_16s is None
    assert norm_16s is not None
    assert norm_16s["sequence_text"] == "ATCGATCG"
    assert norm_16s["seq_len"] == 8
    assert norm_16s["seq_sha256"] == hashlib.sha256(b"ATCGATCG").hexdigest()
    assert norm_16s["storage_uri"] == "r2://biobank/16s/qdba0153.fa"
    assert is_sequence_degraded(raw_16s, norm_16s) is False

    # 6. 病毒 > 2 MiB 自动降级
    big_seq = "A" * (SEQUENCE_INLINE_MAX_BYTES + 10)
    raw_big = {
        "id": "seq_big",
        "sample_id": "v1",
        "seq_type": "Genome",
        "sequence_text": big_seq,
    }
    norm_big, err_big = validate_and_normalize_row("viral", "viral_sequences", raw_big)
    assert err_big is None
    assert norm_big is not None
    assert norm_big["sequence_text"] is None
    assert is_sequence_degraded(raw_big, norm_big) is True

    # 7. 附件 storage_uri 清洗
    norm_att, err_att = validate_and_normalize_row(
        "viral",
        "biobank_attachments",
        {
            "id": "att_1",
            "entity_type": "sample",
            "entity_id": "v1",
            "file_name": "img.png",
            "storage_uri": "/Users/bob/img.png",
        },
    )
    assert err_att is None
    assert norm_att is not None
    assert norm_att["storage_uri"] == ""


def test_extract_local_rows_for_bacterial_and_viral(tmp_path: Path) -> None:
    strain_db, seq_db = _create_sample_local_dbs(tmp_path)

    bac_rows = extract_local_rows_for_target(
        "bacterial",
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
    )
    expected_bac_tables = {
        spec.name for spec in get_tables_for_profile("bacterial") if spec.sync_enabled
    }
    assert set(bac_rows.keys()) == expected_bac_tables
    assert len(expected_bac_tables) == 10

    assert len(bac_rows["freezers"]) == 1
    assert "structure_json" in bac_rows["freezers"][0]
    assert {r["genus_code"] for r in bac_rows["bacterial_genus_rules"]} == {"QDBA", "CUST"}
    assert {r["sample_code"] for r in bac_rows["bacterial_samples"]} == {"QDBA0153", "QDBA0154"}

    # 孔位展开：bac_1 (61,62,63) + bac_2 (64,65) = 5 行
    bac_slots = bac_rows["sample_slot_occupancies"]
    assert len(bac_slots) == 5
    slot_ids = {r["id"] for r in bac_slots}
    assert make_slot_occupancy_id("bac_1", "QDBA-AE", 61) in slot_ids
    assert make_slot_occupancy_id("bac_2", "QDBA-AE", 65) in slot_ids
    for s_row in bac_slots:
        assert "active_slot_key" not in s_row

    assert len(bac_rows["bacterial_sequences"]) == 2
    assert len(bac_rows["bacterial_sample_batches"]) == 1
    assert len(bac_rows["preservation_batches"]) == 1
    assert len(bac_rows["preservation_batch_items"]) == 1
    assert "sequence" not in bac_rows["preservation_batch_items"][0]
    assert len(bac_rows["sample_analysis_links"]) == 1
    assert bac_rows["sample_analysis_links"][0]["id"] == make_analysis_link_id(
        "bac_1", "annotation", "task_anno_1"
    )
    assert len(bac_rows["biobank_attachments"]) == 1

    # Viral 库 15 张同步表（含 matching_plates / matching_plate_wells）
    vir_rows = extract_local_rows_for_target(
        "viral",
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
    )
    expected_vir_tables = {
        spec.name for spec in get_tables_for_profile("viral") if spec.sync_enabled
    }
    assert set(vir_rows.keys()) == expected_vir_tables
    assert len(expected_vir_tables) == 15

    assert {r["genus_code"] for r in vir_rows["viral_genus_rules"]} == {"SMPS"}
    assert [r["sample_code"] for r in vir_rows["viral_samples"]] == ["SMPS0001"]
    assert len(vir_rows["sample_slot_occupancies"]) == 1
    assert vir_rows["sample_slot_occupancies"][0]["id"] == make_slot_occupancy_id(
        "vir_1", "SMPS-AA", 5
    )
    assert len(vir_rows["viral_sequences"]) == 1
    assert len(vir_rows["viral_sample_batches"]) == 1
    assert len(vir_rows["matching_panels"]) == 1
    assert len(vir_rows["phage_host_assays"]) == 2
    expected_assay_id = make_assay_id("sheet1::SMPS0001::QDBA0153::1")
    assay_ids = {r["id"] for r in vir_rows["phage_host_assays"]}
    assert expected_assay_id in assay_ids
    assert len(vir_rows["phage_assay_curves"]) == 1
    assert vir_rows["phage_assay_curves"][0]["assay_id"] == expected_assay_id
    assert len(vir_rows["sample_analysis_links"]) == 1
    assert len(vir_rows["biobank_attachments"]) == 1

    # 确认每张表无非同步注册表列、无虚拟生成列
    for target, rows_map in (("bacterial", bac_rows), ("viral", vir_rows)):
        for tbl_name, rows in rows_map.items():
            assert (target, tbl_name) in SYNC_TABLE_REGISTRY
            for r in rows:
                assert "active_sample_code" not in r
                assert "active_slot_key" not in r
                assert "active_external_row_key" not in r
                assert "active_link_key" not in r


def test_outbox_state_and_folding(tmp_path: Path) -> None:
    assert not DEFAULT_STRAIN_DB_PATH.is_symlink()
    assert DEFAULT_STRAIN_DB_PATH.name == "strain.db"
    assert DEFAULT_SEQUENCES_DB_PATH.name == "sequences.db"

    outbox_db = tmp_path / "outbox.db"
    ensure_outbox_schema(outbox_db)
    ensure_outbox_schema(outbox_db)  # 幂等

    dev_id_1 = get_device_id(outbox_db)
    dev_id_2 = get_device_id(outbox_db)
    assert dev_id_1 == dev_id_2
    assert len(dev_id_1) >= 8

    assert get_sync_enabled(outbox_db) is False
    res = set_sync_enabled(True, outbox_db)
    assert res["success"] is True
    assert res["ok"] is True
    assert res["sync_enabled"] is True
    assert res["device_id"] == dev_id_1
    assert get_sync_enabled(outbox_db) is True

    # 连续变更同一实体应折叠为 1 条，保留最早 base_sync_version 与最新 operation/payload
    cid1 = enqueue_outbox_event(
        "bacterial",
        "bacterial_samples",
        "bac_1",
        "upsert",
        base_sync_version=3,
        payload={"id": "bac_1", "sample_code": "QDBA0153", "notes": "v1"},
        db_path=outbox_db,
    )
    cid2 = enqueue_outbox_event(
        "bacterial",
        "bacterial_samples",
        "bac_1",
        "upsert",
        base_sync_version=4,
        payload={"id": "bac_1", "sample_code": "QDBA0153", "notes": "v2"},
        db_path=outbox_db,
    )
    cid3 = enqueue_outbox_event(
        "bacterial",
        "bacterial_samples",
        "bac_1",
        "delete",
        base_sync_version=5,
        payload={"id": "bac_1", "sample_code": "QDBA0153", "deleted_at": "2026-12-07T00:00:00Z"},
        db_path=outbox_db,
    )

    folded = fold_pending_outbox("bacterial", db_path=outbox_db)
    assert len(folded) == 1
    item = folded[0]
    assert item["entity_id"] == "bac_1"
    assert item["base_sync_version"] == 3
    assert item["operation"] == "delete"
    assert item["payload"]["deleted_at"] == "2026-12-07T00:00:00Z"
    assert item["change_ids"] == [cid1, cid2, cid3]

    # 标记部分 pushed
    updated = mark_outbox_items([cid1, cid2, cid3], "pushed", db_path=outbox_db)
    assert updated == 3
    assert fold_pending_outbox("bacterial", db_path=outbox_db) == []


def test_enqueue_sample_move_or_delete_with_slots_transaction(tmp_path: Path) -> None:
    outbox_db = tmp_path / "move.db"
    ensure_outbox_schema(outbox_db)

    with sqlite3.connect(outbox_db) as conn:
        cids = enqueue_sample_move_or_delete_with_slots(
            "bacterial",
            "bac_1",
            "QDBA0153",
            old_slots=[("QDBA-AE", 61), ("QDBA-AE", 62)],
            new_slots=[("QDBA-AF", 1)],
            sample_operation="upsert",
            sample_payload={"id": "bac_1", "sample_code": "QDBA0153", "box_id": "QDBA-AF"},
            base_sync_version=2,
            conn=conn,
        )
        conn.commit()

    assert len(cids) == 4
    folded = fold_pending_outbox("bacterial", db_path=outbox_db)
    assert len(folded) == 4

    by_entity = {(f["table_name"], f["entity_id"]): f for f in folded}
    old_slot_1_id = make_slot_occupancy_id("bac_1", "QDBA-AE", 61)
    new_slot_1_id = make_slot_occupancy_id("bac_1", "QDBA-AF", 1)

    assert by_entity[("bacterial_samples", "bac_1")]["operation"] == "upsert"
    assert by_entity[("sample_slot_occupancies", old_slot_1_id)]["operation"] == "delete"
    assert by_entity[("sample_slot_occupancies", old_slot_1_id)]["payload"]["deleted_at"]
    assert by_entity[("sample_slot_occupancies", new_slot_1_id)]["operation"] == "upsert"
    assert by_entity[("sample_slot_occupancies", new_slot_1_id)]["payload"]["deleted_at"] is None


def test_conflicts_summary_and_idempotent_snapshot(tmp_path: Path) -> None:
    strain_db, seq_db = _create_sample_local_dbs(tmp_path)
    outbox_db = tmp_path / "sync_state.db"
    ensure_outbox_schema(outbox_db)

    # 首次快照入队
    snap1 = enqueue_local_snapshot(
        "bacterial",
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
        db_path=outbox_db,
    )
    assert snap1["db_target"] == "bacterial"
    assert snap1["scanned_count"] > 0
    assert snap1["enqueued_count"] == snap1["scanned_count"]
    assert snap1["skipped_count"] == 0

    # 二次快照：pending 同 hash 幂等跳过
    snap2 = enqueue_local_snapshot(
        "bacterial",
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
        db_path=outbox_db,
    )
    assert snap2["enqueued_count"] == 0
    assert snap2["skipped_count"] == snap1["scanned_count"]

    # 标记一条为 pushed，再二次扫描仍应跳过；若本地变更则只入队变更项
    folded = fold_pending_outbox("bacterial", db_path=outbox_db)
    target_item = next(f for f in folded if f["table_name"] == "bacterial_samples" and f["entity_id"] == "bac_1")
    mark_outbox_items(target_item["change_ids"], "pushed", db_path=outbox_db)

    snap3 = enqueue_local_snapshot(
        "bacterial",
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
        db_path=outbox_db,
    )
    assert snap3["enqueued_count"] == 0

    with sqlite3.connect(strain_db) as conn:
        conn.execute("UPDATE records SET notes_tmp = 'x'" if False else "UPDATE records SET country = '浙江' WHERE id = 'bac_1'")
        conn.commit()

    snap4 = enqueue_local_snapshot(
        "bacterial",
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
        db_path=outbox_db,
    )
    assert snap4["enqueued_count"] == 1
    assert snap4["by_table"]["bacterial_samples"]["enqueued"] == 1

    # 冲突与摘要状态
    cid = record_conflict(
        db_target="viral",
        table_name="viral_samples",
        entity_id="vir_1",
        conflict_type="version_conflict",
        message="远端 sync_version 已更新",
        local_sync_version=1,
        remote_sync_version=3,
        local_summary={"sample_code": "SMPS0001"},
        remote_summary={"sample_code": "SMPS0001", "sync_version": 3},
        db_path=outbox_db,
    )
    conflicts = list_conflicts(db_target="viral", status="open", db_path=outbox_db)
    assert len(conflicts) == 1
    assert conflicts[0]["conflict_id"] == cid
    assert conflicts[0]["local_summary"]["sample_code"] == "SMPS0001"

    save_last_push_summary("bacterial", {"pushed_count": 5, "status": "success"}, db_path=outbox_db)
    status = get_sync_status(db_path=outbox_db)
    assert status["success"] is True
    assert status["ok"] is True
    assert status["open_conflict_count"] == 1
    assert status["outbox_counts"]["pushed"] >= 1
    assert status["outbox_counts"]["pending"] >= 1
    assert status["last_push_summaries"]["bacterial"]["pushed_count"] == 5


def test_edge_cases_readonly_and_viral_snapshot(tmp_path: Path) -> None:
    # 1. 不存在的本地库应安全返回全空表且不创建新文件
    missing_db = tmp_path / "does_not_exist.db"
    empty_rows = extract_local_rows_for_target("bacterial", strain_db_path=missing_db)
    assert not missing_db.exists()
    assert len(empty_rows) == 10
    assert all(rows == [] for rows in empty_rows.values())

    # 2. viral_samples TMP- 拦截与非法表名拦截
    norm_v_tmp, err_v_tmp = validate_and_normalize_row(
        "viral", "viral_samples", {"id": "v1", "sample_code": "TMP-V01"}
    )
    assert norm_v_tmp is None
    assert err_v_tmp is not None and err_v_tmp["error_code"] == "temp_sample_code_blocked"

    norm_bad, err_bad = validate_and_normalize_row("bacterial", "cloud_sync_runs", {"id": 1})
    assert norm_bad is None
    assert err_bad is not None and err_bad["error_code"] == "invalid_sync_table"

    # 3. viral 快照入队与 fold limit
    strain_db, seq_db = _create_sample_local_dbs(tmp_path)
    outbox_db = tmp_path / "viral_outbox.db"
    snap_v = enqueue_local_snapshot(
        "viral",
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
        db_path=outbox_db,
    )
    assert snap_v["db_target"] == "viral"
    assert snap_v["enqueued_count"] == snap_v["scanned_count"]
    assert snap_v["enqueued_count"] >= 9

    limited = fold_pending_outbox("viral", limit=3, db_path=outbox_db)
    assert len(limited) == 3

    # 4. 只读提取不会修改本地 strain.db 修改时间或写入新表
    with sqlite3.connect(strain_db) as conn:
        tables_before = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
    assert "sync_outbox" not in tables_before


def test_requeue_failed_outbox_only_resets_failed_items(tmp_path: Path) -> None:
    """验证 requeue_failed_outbox 仅复位当前目标库的 failed 行，不误动 pushed/conflict/异库数据。"""
    outbox_db = tmp_path / "requeue.db"
    ensure_outbox_schema(outbox_db)

    c_b_fail = enqueue_outbox_event("bacterial", "freezers", "frz_1", "upsert", payload={"id": "frz_1"}, db_path=outbox_db)
    c_b_pushed = enqueue_outbox_event("bacterial", "bacterial_genus_rules", "QDBA", "upsert", payload={"genus_code": "QDBA"}, db_path=outbox_db)
    c_b_conflict = enqueue_outbox_event("bacterial", "bacterial_samples", "s_cnf", "upsert", payload={"id": "s_cnf"}, db_path=outbox_db)
    c_v_fail = enqueue_outbox_event("viral", "viral_samples", "v_fail", "upsert", payload={"id": "v_fail"}, db_path=outbox_db)

    mark_outbox_items([c_b_fail, c_v_fail], "failed", error_code="batch_push_failed", error_message="timeout", db_path=outbox_db)
    mark_outbox_items([c_b_pushed], "pushed", db_path=outbox_db)
    mark_outbox_items([c_b_conflict], "conflict", error_code="version_conflict", error_message="conflict", db_path=outbox_db)

    reset_count = requeue_failed_outbox("bacterial", db_path=outbox_db)
    assert reset_count == 1

    status = get_sync_status(db_path=outbox_db)
    assert status["by_target"]["bacterial"]["pending"] == 1
    assert status["by_target"]["bacterial"]["failed"] == 0
    assert status["by_target"]["bacterial"]["pushed"] == 1
    assert status["by_target"]["bacterial"]["conflict"] == 1
    assert status["by_target"]["viral"]["failed"] == 1

    folded = fold_pending_outbox("bacterial", db_path=outbox_db)
    assert len(folded) == 1
    assert folded[0]["entity_id"] == "frz_1"
    assert requeue_failed_outbox("bacterial", db_path=outbox_db) == 0


def test_extract_freezers_compacts_structure_json(tmp_path: Path) -> None:
    """验证提取 freezers 时会将带缩进空白的 structure JSON 无损压缩，降低单行网络传输体积。"""
    strain_db = tmp_path / "compact_strain.db"
    seq_db = tmp_path / "compact_seq.db"
    pretty_structure = json.dumps(
        [{"id": "shelf_1", "name": "1层", "cabinets": [{"id": "cab_1", "boxes": list(range(100))}]}],
        ensure_ascii=False,
        indent=4,
    )
    with sqlite3.connect(strain_db) as conn:
        conn.execute(
            "CREATE TABLE freezers (id TEXT PRIMARY KEY, name TEXT, model TEXT, location TEXT, structure TEXT, created_at TEXT, updated_at TEXT)"
        )
        conn.execute(
            "INSERT INTO freezers VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("frz_pretty", "A1", "M1", "Room1", pretty_structure, "2026-12-01T00:00:00Z", "2026-12-01T00:00:00Z"),
        )
        conn.commit()
    with sqlite3.connect(seq_db) as conn:
        conn.execute("CREATE TABLE sequences (id TEXT PRIMARY KEY)")
        conn.commit()

    rows = extract_local_rows_for_target("bacterial", strain_db_path=strain_db, sequences_db_path=seq_db)
    freezers = rows["freezers"]
    assert len(freezers) == 1
    compact_json = freezers[0]["structure_json"]
    assert isinstance(compact_json, str)
    assert len(compact_json.encode("utf-8")) < len(pretty_structure.encode("utf-8"))
    assert "\n" not in compact_json
    assert json.loads(compact_json) == json.loads(pretty_structure)


def test_compact_and_expand_freezer_structure_roundtrip() -> None:
    """验证冰箱结构稀疏化仅保留占用孔位并显著减重，且可通过 expand 函数无损还原 100 孔。"""
    positions = []
    for idx in range(1, 101):
        row = (idx - 1) // 10
        col = ((idx - 1) % 10) + 1
        pos: Dict[str, Any] = {
            "row": row,
            "col": col,
            "label": f"{idx:02d}",
            "occupied": idx in (5, 42),
        }
        if idx in (5, 42):
            pos["sampleId"] = f"rec_{idx}"
        positions.append(pos)

    full_structure = [
        {
            "id": "shelf_1",
            "cabinets": [
                {
                    "id": "cab_1",
                    "drawers": [
                        {
                            "id": "drw_1",
                            "boxes": [
                                {
                                    "id": "box_1",
                                    "name": "AA",
                                    "rows": 10,
                                    "cols": 10,
                                    "positions": positions,
                                }
                            ],
                        }
                    ],
                }
            ],
        }
    ]
    raw_json = json.dumps(full_structure, ensure_ascii=False)
    compacted_json = compact_freezer_structure_json(raw_json)
    assert len(compacted_json.encode("utf-8")) < len(raw_json.encode("utf-8")) * 0.35

    compacted_obj = json.loads(compacted_json)
    cbox = compacted_obj[0]["cabinets"][0]["drawers"][0]["boxes"][0]
    assert cbox["positions_sparse"] is True
    assert len(cbox["positions"]) == 2
    assert {p["label"] for p in cbox["positions"]} == {"05", "42"}

    restored_json = expand_freezer_structure_json(compacted_json)
    restored_obj = json.loads(restored_json)
    rbox = restored_obj[0]["cabinets"][0]["drawers"][0]["boxes"][0]
    assert "positions_sparse" not in rbox
    assert len(rbox["positions"]) == 100
    assert rbox["positions"][4]["occupied"] is True
    assert rbox["positions"][4]["sampleId"] == "rec_5"
    assert rbox["positions"][41]["occupied"] is True
    assert rbox["positions"][41]["sampleId"] == "rec_42"
    assert rbox["positions"][0] == {"row": 0, "col": 1, "label": "01", "occupied": False}


def test_viral_host_strain_code_only_accepts_formal_bacterial_codes(tmp_path: Path) -> None:
    """验证病毒样本仅命中细菌正式 sample_code 或 id 时写入 host_strain_code，非标准原编号落入 initial_host_code。"""
    strain_db = tmp_path / "host_strain.db"
    seq_db = tmp_path / "host_seq.db"
    with sqlite3.connect(strain_db) as conn:
        conn.execute(
            """
            CREATE TABLE records (
                id TEXT PRIMARY KEY,
                name TEXT,
                sample_type TEXT,
                sample_code TEXT,
                code_category TEXT,
                code_genus TEXT,
                code_serial INTEGER,
                strain TEXT,
                metadata TEXT,
                added_at TEXT
            )
            """
        )
        conn.execute(
            "INSERT INTO records VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("bac_ok", "正式细菌", "Bacteria", "QDBA0153", "B", "QDBA", 153, "QB27", "{}", "2026-12-01T00:00:00Z"),
        )
        # 噬菌体 1：填写了非标准宿主名 "QB27"（未命中标准 sample_code）
        conn.execute(
            "INSERT INTO records VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "vir_ext",
                "外部宿主噬菌体",
                "Phage",
                "QDPA0001",
                "P",
                "QDPA",
                1,
                "P1",
                json.dumps({"hostStrain": "QB27"}),
                "2026-12-01T00:00:00Z",
            ),
        )
        # 噬菌体 2：通过 hostStrainId 关联正式细菌，自动同步标准 host_strain_code
        conn.execute(
            "INSERT INTO records VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "vir_formal",
                "正式宿主噬菌体",
                "Phage",
                "QDPA0002",
                "P",
                "QDPA",
                2,
                "P2",
                json.dumps({"hostStrainId": "bac_ok", "optimalHostCode": "QB27"}),
                "2026-12-01T00:00:00Z",
            ),
        )
        conn.commit()
    with sqlite3.connect(seq_db) as conn:
        conn.execute("CREATE TABLE sequences (id TEXT PRIMARY KEY)")
        conn.commit()

    rows = extract_local_rows_for_target("viral", strain_db_path=strain_db, sequences_db_path=seq_db)
    v_map = {r["id"]: r for r in rows["viral_samples"]}

    assert v_map["vir_ext"]["host_strain_code"] == ""
    assert v_map["vir_ext"]["host_strain_id"] is None
    assert v_map["vir_ext"]["initial_host_code"] == "QB27"

    assert v_map["vir_formal"]["host_strain_code"] == "QDBA0153"
    assert v_map["vir_formal"]["host_strain_id"] == "bac_ok"


def test_row_mapper_filters_orphan_plates_and_purge_cleans_local_and_outbox(tmp_path: Path) -> None:
    """孤儿实验板/孔禁止被快照映射提取；purge_orphan_plates_and_wells 清理本地孤儿并按推送状态精准处理 Outbox。"""
    from src.backend.services.biobank.matching_plates import generate_plates
    from src.backend.services.biobank.matching_store import MatchingStore
    from src.backend.services.cloud_db import outbox_store
    from src.backend.services.cloud_db.row_mapper import extract_local_rows_for_target

    strain_db = tmp_path / "strain.db"
    seq_db = tmp_path / "seq.db"
    with sqlite3.connect(seq_db) as conn:
        conn.execute("CREATE TABLE sequences (id TEXT PRIMARY KEY)")
        conn.commit()

    store = MatchingStore(db_path=strain_db)
    valid_panel = store.upsert_panel({"name": "有效面板"})
    orphan_panel = store.upsert_panel({"name": "将被直接抹除的旧面板"})
    layout = {
        "shape": "square",
        "points": [
            {"label": "A1", "index": 0, "row": 0, "col": 0, "x": 0.25, "y": 0.25},
            {"label": "A2", "index": 1, "row": 0, "col": 1, "x": 0.75, "y": 0.25},
        ],
    }
    valid_gen = generate_plates(
        store,
        valid_panel["id"],
        {"hosts": [{"id": "h1", "name": "H1"}], "phages": [{"id": "p1", "name": "P1"}], "layout": layout},
    )
    orphan_gen = generate_plates(
        store,
        orphan_panel["id"],
        {"hosts": [{"id": "h2", "name": "H2"}], "phages": [{"id": "p2", "name": "P2"}], "layout": layout},
    )
    valid_plate_id = valid_gen["plates"][0]["id"]
    orphan_plate_id = orphan_gen["plates"][0]["id"]

    # 模拟旧版遗留：直接删掉 orphan_panel 但留下孤儿板/孔；其中孤儿板与第 1 个孔模拟已推送，第 2 个孔仍 pending
    with sqlite3.connect(strain_db) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("DELETE FROM matching_panels WHERE id = ?", (orphan_panel["id"],))
        orphan_wells = [
            str(r["id"])
            for r in conn.execute(
                "SELECT id FROM matching_plate_wells WHERE plate_id = ? ORDER BY well_index ASC",
                (orphan_plate_id,),
            ).fetchall()
        ]
        assert len(orphan_wells) == 2
        conn.execute(
            "UPDATE sync_outbox SET status = 'pushed' WHERE table_name = 'matching_plates' AND entity_id = ?",
            (orphan_plate_id,),
        )
        conn.execute(
            "UPDATE sync_outbox SET status = 'pushed' WHERE table_name = 'matching_plate_wells' AND entity_id = ?",
            (orphan_wells[0],),
        )
        conn.execute(
            "UPDATE sync_outbox SET status = 'pending' WHERE table_name = 'matching_plate_wells' AND entity_id = ?",
            (orphan_wells[1],),
        )
        conn.commit()

    # 1. row_mapper 源头防呆：只提取有效面板名下的板与孔，彻底忽略孤儿
    extracted = extract_local_rows_for_target("viral", strain_db_path=strain_db, sequences_db_path=seq_db)
    assert [p["id"] for p in extracted["matching_plates"]] == [valid_plate_id]
    assert all(w["plate_id"] == valid_plate_id for w in extracted["matching_plate_wells"])
    assert len(extracted["matching_plate_wells"]) == 2

    # 2. purge_orphan_plates_and_wells：删除孤儿、撤单未推 pending、仅为已推上云端的孤儿写 delete 墓碑
    summary = store.purge_orphan_plates_and_wells()
    assert summary["deleted_plates"] == 1
    assert summary["deleted_wells"] == 2
    assert summary["cancelled_outbox_rows"] >= 1
    assert summary["cloud_delete_plates"] == 1
    assert summary["cloud_delete_wells"] == 1

    with sqlite3.connect(strain_db) as conn:
        conn.row_factory = sqlite3.Row
        rem_plates = [r["id"] for r in conn.execute("SELECT id FROM matching_plates").fetchall()]
        assert rem_plates == [valid_plate_id]
        pending_rows = conn.execute(
            "SELECT table_name, entity_id, operation FROM sync_outbox WHERE db_target = 'viral' AND status = 'pending'"
        ).fetchall()
        # 未曾推过的第 2 个孤儿孔不再留在 pending 中
        assert not any(r["entity_id"] == orphan_wells[1] for r in pending_rows)
        # 曾推过的孤儿板和第 1 个孤儿孔均生成了 delete 墓碑
        assert any(
            r["table_name"] == "matching_plates" and r["entity_id"] == orphan_plate_id and r["operation"] == "delete"
            for r in pending_rows
        )
        assert any(
            r["table_name"] == "matching_plate_wells"
            and r["entity_id"] == orphan_wells[0]
            and r["operation"] == "delete"
            for r in pending_rows
        )
    assert outbox_store.count_pending_outbox("viral", db_path=strain_db) >= 2


def test_get_sync_status_counts_unique_active_entities_never_exceeding_actual_data(tmp_path: Path) -> None:
    """get_sync_status 按去重实际业务实体计数：多次修改同一记录不累加，软删不计入已推送，裁剪流水不影响已同步数。"""
    from src.backend.services.cloud_db import outbox_store

    db_path = tmp_path / "strain.db"
    outbox_store.ensure_outbox_schema(db_path)

    # 1. 实体 v-1 连续推送 3 次（同一条记录反复修改推送）
    for ver in (1, 2, 3):
        cid = outbox_store.enqueue_outbox_event(
            "viral",
            "viral_samples",
            "v-1",
            "upsert",
            payload={"id": "v-1", "name": f"Phage-rev-{ver}"},
            db_path=db_path,
        )
        outbox_store.mark_outbox_items([cid], "pushed", db_path=db_path)
        outbox_store.upsert_entity_versions_batch(
            "viral",
            "viral_samples",
            [{"entity_id": "v-1", "remote_sync_version": ver, "is_deleted": False}],
            db_path=db_path,
        )

    # 2. 实体 v-2 先推送后软删（不应再计入在库已推送条目）
    cid_ins = outbox_store.enqueue_outbox_event(
        "viral", "viral_samples", "v-2", "upsert", payload={"id": "v-2"}, db_path=db_path
    )
    cid_del = outbox_store.enqueue_outbox_event(
        "viral", "viral_samples", "v-2", "delete", payload={"id": "v-2", "deleted_at": "2026-12-14"}, db_path=db_path
    )
    outbox_store.mark_outbox_items([cid_ins, cid_del], "pushed", db_path=db_path)
    outbox_store.upsert_entity_versions_batch(
        "viral",
        "viral_samples",
        [{"entity_id": "v-2", "remote_sync_version": 2, "is_deleted": True}],
        db_path=db_path,
    )

    # 3. 实体 v-3 连续修改 4 次未推（待推送按实体去重只计 1 条）
    for step in range(4):
        outbox_store.enqueue_outbox_event(
            "viral",
            "viral_samples",
            "v-3",
            "upsert",
            payload={"id": "v-3", "notes": f"edit-{step}"},
            db_path=db_path,
        )

    status_before = outbox_store.get_sync_status(db_path=db_path)
    assert status_before["by_target"]["viral"]["pushed"] == 1
    assert status_before["by_target"]["viral"]["pending"] == 1
    assert status_before["outbox_counts"]["pushed"] == 1
    assert status_before["outbox_counts"]["pending"] == 1

    # 4. 清空全部历史已推送流水后，实际已同步条目数仍保持 1（不丢失）
    outbox_store.prune_pushed_outbox("viral", retain_days=0, max_keep=0, db_path=db_path)
    status_after = outbox_store.get_sync_status(db_path=db_path)
    assert status_after["by_target"]["viral"]["pushed"] == 1
    assert status_after["by_target"]["viral"]["pending"] == 1


def test_viral_sample_storage_titer_roundtrip_mapper_and_applier() -> None:
    """校验云库 viral_samples 的 storage_titer 与 max_titer 双向映射独立无损。"""
    from src.backend.services.cloud_db import local_applier, row_mapper

    rec = {
        "id": "vir-titer-1",
        "sample_code": "QDPA0001",
        "name": "QDPA0001",
        "sample_type": "Phage",
        "code_category": "P",
        "code_genus": "QDPA",
        "code_serial": 1,
        "added_at": "2026-12-18T00:00:00Z",
    }
    meta = {
        "phageOriginalCode": "QP04",
        "initialHostCode": "QB27",
        "maxTiter": "3.40E+11",
        "storageTiter": "1.20E+11",
        "growthTemp": "28",
        "optimalMedium": "TSB",
    }
    cloud_row = row_mapper._map_sample_row("viral", rec, meta, "QDPA-AA", [1, 2, 3])
    assert cloud_row["max_titer"] == "3.40E+11"
    assert cloud_row["storage_titer"] == "1.20E+11"

    # 模拟云端直接修改了结构化列 storage_titer 与 max_titer（extra_meta_json 仍是旧值）
    cloud_row["storage_titer"] = "2.50E+11"
    cloud_row["max_titer"] = "5.00E+11"
    synced_meta = json.loads(local_applier._sync_sample_meta("viral", cloud_row))
    assert synced_meta["storageTiter"] == "2.50E+11"
    assert synced_meta["maxTiter"] == "5.00E+11"


def test_sample_mapper_supports_remote_excel_row_and_passage_number_aliases() -> None:
    """本地只写 remoteExcelRow/passageNumber 时，上云映射仍须输出行号与传代标签。"""
    from src.backend.services.cloud_db import local_applier, row_mapper

    rec = {
        "id": "bac-alias-1",
        "sample_code": "QDBA0009",
        "name": "QDBA0009",
        "sample_type": "Bacteria",
        "code_category": "B",
        "code_genus": "QDBA",
        "code_serial": 9,
        "code_passage": 2,
        "added_at": "2026-12-20T00:00:00Z",
    }
    meta = {
        "remoteExcelRow": 18,
        "passageNumber": "P2",
        "virulenceGenes": "aerA",
        "growthTemp": "37",
        "isVerified": "是",
    }
    cloud_row = row_mapper._map_sample_row("bacterial", rec, meta, "QDBA-AA", [1, 2, 3])
    assert cloud_row["remote_excel_row"] == 18
    assert cloud_row["passage_label"] == "P2"
    assert cloud_row["virulence_genes"] == "aerA"
    assert cloud_row["growth_temp"] == "37"
    assert cloud_row["is_verified_flag"] == "是"

    cloud_row["remote_excel_row"] = 21
    cloud_row["passage_label"] = "P3"
    cloud_row["virulence_genes"] = "hlyA"
    cloud_row["growth_temp"] = "28"
    cloud_row["is_verified_flag"] = "否"
    synced_meta = json.loads(local_applier._sync_sample_meta("bacterial", cloud_row))
    assert synced_meta["remoteExcelRow"] == 21
    assert synced_meta["remoteRow"] == 21
    assert synced_meta["passageNumber"] == "P3"
    assert synced_meta["virulenceGenes"] == "hlyA"
    assert synced_meta["growthTemp"] == "28"
    assert synced_meta["isVerified"] == "否"


