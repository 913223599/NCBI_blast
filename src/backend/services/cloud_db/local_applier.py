# -*- coding: utf-8 -*-
"""
Phase 2B 云端拉取记录无损反向落库、镜像基线回填与影子库对比模块。

职责边界：
- 幂等初始化目标库（生产或隔离 shadow 目录）的 SQLite 业务表结构与镜像表；
- 将从云端 TiDB 拉回的 23 张同步表行（细菌 10 表 + 病毒 13 表）无损反向写入本地 SQLite，
  绝不触碰 sync_outbox（保障 0 乒乓）；
- 处理 freezers.structure_json 稀疏展开、序列正文保留、软删除墓碑传播与 3 张非 id 主键表；
- 刷新 cloud_sync_entity_versions 本地镜像 payload_hash 并支持只读影子对账对比。
"""

from __future__ import annotations

import datetime
import json
import logging
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple, Union

from src.backend.services.cloud_db import outbox_store, row_mapper
from src.backend.services.cloud_db.schema_registry import SYNC_TABLE_REGISTRY

logger = logging.getLogger(__name__)

_PROJECT_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_SHADOW_DIR = _PROJECT_ROOT / "storage" / "cloud_db" / "shadow_pull"
DEFAULT_SHADOW_STRAIN_DB = DEFAULT_SHADOW_DIR / "strain_shadow.db"
DEFAULT_SHADOW_SEQUENCES_DB = DEFAULT_SHADOW_DIR / "sequences_shadow.db"

_COMPARE_IGNORE_FIELDS: frozenset[str] = frozenset(
    {
        "sync_version",
        "created_at",
        "updated_at",
        "deleted_at",
        "added_at",
        "synced_at",
    }
)


def resolve_target_db_paths(
    target_mode: str = "shadow",
    *,
    strain_db_path: Optional[Union[str, Path]] = None,
    sequences_db_path: Optional[Union[str, Path]] = None,
) -> Tuple[Path, Path]:
    """解析落盘目标 SQLite 路径（未显式传入且 mode=shadow 时强制落入隔离 shadow 目录）。"""
    mode = str(target_mode or "shadow").strip().lower()
    if mode not in ("shadow", "production"):
        raise ValueError(f"非法的拉取目标模式: {target_mode}")
    if strain_db_path is not None:
        s_path = Path(strain_db_path)
    else:
        s_path = DEFAULT_SHADOW_STRAIN_DB if mode == "shadow" else outbox_store.DEFAULT_STRAIN_DB_PATH
    if sequences_db_path is not None:
        q_path = Path(sequences_db_path)
    else:
        q_path = DEFAULT_SHADOW_SEQUENCES_DB if mode == "shadow" else outbox_store.DEFAULT_SEQUENCES_DB_PATH
    return s_path, q_path


def _ensure_column(conn: sqlite3.Connection, table_name: str, col_name: str, col_def: str) -> None:
    cols = {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table_name})").fetchall()}
    if col_name not in cols:
        conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_def}")


def _init_strain_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS freezers (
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
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS records (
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
    for col_name, col_type in (
        ("sample_code", "TEXT"),
        ("code_source", "TEXT"),
        ("code_category", "TEXT"),
        ("code_genus", "TEXT"),
        ("code_species", "TEXT"),
        ("code_passage", "INTEGER"),
        ("code_serial", "INTEGER"),
        ("sequence", "TEXT"),
        ("country", "TEXT"),
    ):
        _ensure_column(conn, "records", col_name, col_type)

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS biobank_genus_rules (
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
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS phage_host_assays (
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
    for col_name, col_def in (
        ("panel_id", "TEXT"),
        ("phage_name", "TEXT"),
        ("condition_json", "TEXT"),
        ("replicate_index", "INTEGER DEFAULT 1"),
        ("growth_inhibition_pct", "REAL"),
        ("auc_ratio", "REAL"),
        ("od_curve_json", "TEXT"),
        ("source_type", "TEXT DEFAULT 'manual'"),
        ("source_connector_id", "TEXT"),
        ("external_row_key", "TEXT"),
        ("synced_at", "TEXT"),
        ("is_verified", "INTEGER DEFAULT 1"),
        ("plate_id", "TEXT"),
        ("well_label", "TEXT"),
    ):
        _ensure_column(conn, "phage_host_assays", col_name, col_def)

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS matching_panels (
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
    for col_name, col_def in (
        ("experiment_code", "TEXT"),
        ("dish_shape", "TEXT DEFAULT 'square'"),
        ("plate_capacity", "INTEGER DEFAULT 36"),
        ("layout_json", "TEXT"),
        ("fill_order", "TEXT DEFAULT 'row'"),
        ("axis", "TEXT DEFAULT 'host_per_plate'"),
        ("replicate_count", "INTEGER DEFAULT 1"),
        ("status", "TEXT DEFAULT 'draft'"),
        ("operator", "TEXT"),
        ("assay_date", "TEXT"),
    ):
        _ensure_column(conn, "matching_panels", col_name, col_def)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS matching_plates (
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
            layout_locked INTEGER NOT NULL DEFAULT 0,
            created_at TEXT,
            updated_at TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS matching_plate_wells (
            id TEXT PRIMARY KEY,
            plate_id TEXT NOT NULL,
            well_label TEXT NOT NULL,
            well_index INTEGER NOT NULL,
            row INTEGER,
            col INTEGER,
            pos_x REAL NOT NULL DEFAULT 0,
            pos_y REAL NOT NULL DEFAULT 0,
            phage_sample_id TEXT,
            phage_name TEXT,
            well_status TEXT NOT NULL DEFAULT 'normal',
            notes TEXT,
            created_at TEXT,
            updated_at TEXT,
            UNIQUE(plate_id, well_label)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sample_analysis_links (
            id TEXT PRIMARY KEY,
            sample_id TEXT NOT NULL,
            module TEXT NOT NULL,
            task_id TEXT NOT NULL,
            task_name TEXT,
            status TEXT DEFAULT 'completed',
            summary_json TEXT,
            result_path TEXT,
            created_at TEXT,
            updated_at TEXT,
            UNIQUE(sample_id, module, task_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sample_batches (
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
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS biobank_attachments (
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
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS preservation_batches (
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
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS preservation_batch_items (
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
    _ensure_column(conn, "preservation_batch_items", "country", "TEXT")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS cloud_slot_occupancies_mirror (
            id TEXT PRIMARY KEY,
            db_target TEXT NOT NULL,
            sample_id TEXT NOT NULL,
            sample_code TEXT NOT NULL,
            box_id TEXT NOT NULL,
            slot_number INTEGER NOT NULL,
            sync_version INTEGER NOT NULL DEFAULT 1,
            created_at TEXT,
            updated_at TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS cloud_assay_curves_mirror (
            assay_id TEXT PRIMARY KEY,
            od_curve_json TEXT NOT NULL,
            sync_version INTEGER NOT NULL DEFAULT 1,
            created_at TEXT,
            updated_at TEXT
        )
        """
    )
    outbox_store.ensure_outbox_schema(conn)


def _init_sequences_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sequences (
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
    _ensure_column(conn, "sequences", "gc_content", "REAL")
    _ensure_column(conn, "sequences", "created_at", "TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_sample_id ON sequences(sample_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_sample_code ON sequences(sample_code)")


def ensure_local_biobank_schema(
    strain_db_path: Union[str, Path],
    sequences_db_path: Union[str, Path],
) -> None:
    """幂等初始化本地 strain.db 与 sequences.db 全部业务表及镜像表（无任何种子行副作用）。"""
    s_path = Path(strain_db_path)
    q_path = Path(sequences_db_path)
    s_path.parent.mkdir(parents=True, exist_ok=True)
    q_path.parent.mkdir(parents=True, exist_ok=True)

    with closing(sqlite3.connect(s_path)) as s_conn:
        s_conn.execute("PRAGMA busy_timeout=5000")
        _init_strain_tables(s_conn)
        s_conn.commit()

    with closing(sqlite3.connect(q_path)) as q_conn:
        q_conn.execute("PRAGMA busy_timeout=5000")
        _init_sequences_tables(q_conn)
        q_conn.commit()


def format_remote_ts(val: Any) -> str:
    """将 MySQL/TiDB 时间值标准化为精确到毫秒的 YYYY-MM-DD HH:MM:SS.fff 字符串。"""
    if val is None:
        return ""
    if isinstance(val, datetime.datetime):
        return val.strftime("%Y-%m-%d %H:%M:%S.%f")[:23]
    text = str(val).strip()
    if not text:
        return ""
    norm = text.replace("T", " ").rstrip("Z")
    if len(norm) == 19:
        return f"{norm}.000"
    if len(norm) > 23:
        return norm[:23]
    return norm


def _ts_text(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, datetime.datetime):
        return val.isoformat(timespec="seconds") if val.microsecond == 0 else val.isoformat()
    if isinstance(val, datetime.date):
        return val.isoformat()
    return str(val)


def _json_str_or_none(val: Any) -> Optional[str]:
    if val is None:
        return None
    if isinstance(val, str):
        return val
    return json.dumps(val, ensure_ascii=False, separators=(",", ":"))


def _parse_json_dict(val: Any) -> Dict[str, Any]:
    if isinstance(val, dict):
        return dict(val)
    if isinstance(val, str) and val.strip():
        try:
            loaded = json.loads(val)
            if isinstance(loaded, dict):
                return loaded
        except json.JSONDecodeError as exc:
            logger.debug("解析云端 JSON 字典失败: %s", exc)
    return {}


def _is_row_deleted(row: Dict[str, Any]) -> bool:
    deleted_at = row.get("deleted_at")
    return deleted_at is not None and str(deleted_at).strip() != ""


def _apply_genus_rule_row(
    s_conn: sqlite3.Connection, _q_conn: sqlite3.Connection, _target: str, row: Dict[str, Any], deleted: bool
) -> None:
    code = str(row["genus_code"])
    if deleted:
        s_conn.execute("DELETE FROM biobank_genus_rules WHERE genus_code = ?", (code,))
        return
    s_conn.execute(
        """
        INSERT OR REPLACE INTO biobank_genus_rules (
            genus_code, genus_cn, genus_latin, sheet_name, is_builtin, notes, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            code,
            str(row.get("genus_cn") or ""),
            str(row.get("genus_latin") or ""),
            str(row.get("sheet_name") or ""),
            row_mapper._to_int_flag(row.get("is_builtin"), 1),
            str(row.get("notes") or ""),
            _ts_text(row.get("created_at")),
            _ts_text(row.get("updated_at")),
        ),
    )


def _apply_freezer_row(
    s_conn: sqlite3.Connection, _q_conn: sqlite3.Connection, _target: str, row: Dict[str, Any], deleted: bool
) -> None:
    fid = str(row["id"])
    if deleted:
        s_conn.execute("DELETE FROM freezers WHERE id = ?", (fid,))
        return
    expanded = row_mapper.expand_freezer_structure_json(row.get("structure_json"))
    s_conn.execute(
        """
        INSERT OR REPLACE INTO freezers (id, name, model, location, structure, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            fid,
            str(row.get("name") or ""),
            str(row.get("model") or ""),
            str(row.get("location") or ""),
            expanded,
            _ts_text(row.get("created_at")),
            _ts_text(row.get("updated_at")),
        ),
    )


def _sync_sample_meta(target: str, row: Dict[str, Any]) -> str:
    meta = _parse_json_dict(row.get("extra_meta_json"))
    for cloud_col, meta_key in (
        ("remote_record_id", "remoteRecordId"),
        ("source_sheet", "sourceSheet"),
    ):
        val = str(row.get(cloud_col) or "").strip()
        if val or meta_key in meta:
            meta[meta_key] = val
    remote_sheet = str(row.get("remote_sheet") or "").strip()
    source_sheet = str(meta.get("sourceSheet") or "").strip()
    if "remoteSheet" in meta or (remote_sheet and remote_sheet != source_sheet):
        meta["remoteSheet"] = remote_sheet
    if row.get("remote_excel_row") is not None or "remoteRow" in meta:
        meta["remoteRow"] = row.get("remote_excel_row")
    if target == "viral":
        for cloud_col, meta_key in (
            ("phage_original_code", "phageOriginalCode"),
            ("initial_host_code", "initialHostCode"),
            ("optimal_host_code", "optimalHostCode"),
        ):
            raw_v = row.get(cloud_col)
            if raw_v not in (None, ""):
                meta[meta_key] = str(raw_v)
        h_code = str(row.get("host_strain_code") or "").strip()
        opt_code = str(meta.get("optimalHostCode") or "").strip()
        derived_from_opt = bool(h_code and opt_code and h_code == opt_code)
        for cloud_col, meta_key in (
            ("host_strain_code", "hostStrainCode"),
            ("host_strain_id", "hostStrainId"),
        ):
            raw_v = row.get(cloud_col)
            if raw_v not in (None, "") and (meta_key in meta or not derived_from_opt):
                meta[meta_key] = str(raw_v)
    return json.dumps(meta, ensure_ascii=False, separators=(",", ":"))


def _apply_sample_row(
    s_conn: sqlite3.Connection, _q_conn: sqlite3.Connection, target: str, row: Dict[str, Any], deleted: bool
) -> None:
    sid = str(row["id"])
    if deleted:
        s_conn.execute("DELETE FROM records WHERE id = ?", (sid,))
        return
    existing = s_conn.execute("SELECT sequence FROM records WHERE id = ?", (sid,)).fetchone()
    existing_seq = existing[0] if existing is not None else None
    meta_json = _sync_sample_meta(target, row)
    s_conn.execute(
        """
        INSERT OR REPLACE INTO records (
            id, name, accession, species, strain, sample_type, sequence_type,
            source, host, collection_date, freezer_id, shelf_id, cabinet_id,
            drawer_id, box_id, position, metadata, added_at,
            sample_code, code_source, code_category, code_genus, code_species,
            code_passage, code_serial, sequence, country
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            sid,
            str(row.get("name") or ""),
            str(row.get("accession") or ""),
            str(row.get("species") or ""),
            str(row.get("original_code") or ""),
            str(row.get("sample_type") or ("Bacteria" if target == "bacterial" else "Phage")),
            str(row.get("sequence_type") or ""),
            str(row.get("source") or ""),
            str(row.get("host") or ""),
            str(row.get("collection_date") or ""),
            row.get("freezer_id"),
            row.get("shelf_id"),
            row.get("cabinet_id"),
            row.get("drawer_id"),
            str(row.get("box_id") or ""),
            str(row.get("position") or ""),
            meta_json,
            _ts_text(row.get("added_at") or row.get("created_at")),
            str(row.get("sample_code") or ""),
            str(row.get("code_source") or "-"),
            str(row.get("code_category") or ("B" if target == "bacterial" else "P")),
            str(row.get("code_genus") or ""),
            str(row.get("code_species") or ""),
            row.get("code_passage"),
            row.get("code_serial"),
            existing_seq,
            str(row.get("country") or ""),
        ),
    )


def _apply_slot_occupancy_row(
    s_conn: sqlite3.Connection, _q_conn: sqlite3.Connection, target: str, row: Dict[str, Any], deleted: bool
) -> None:
    slot_id = str(row["id"])
    if deleted:
        s_conn.execute("DELETE FROM cloud_slot_occupancies_mirror WHERE id = ?", (slot_id,))
        return
    s_conn.execute(
        """
        INSERT OR REPLACE INTO cloud_slot_occupancies_mirror (
            id, db_target, sample_id, sample_code, box_id, slot_number,
            sync_version, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            slot_id,
            target,
            str(row.get("sample_id") or ""),
            str(row.get("sample_code") or ""),
            str(row.get("box_id") or ""),
            int(row.get("slot_number") or 0),
            int(row.get("sync_version") or 1),
            _ts_text(row.get("created_at")),
            _ts_text(row.get("updated_at")),
        ),
    )


def _apply_sequence_row(
    _s_conn: sqlite3.Connection, q_conn: sqlite3.Connection, _target: str, row: Dict[str, Any], deleted: bool
) -> None:
    seq_id = str(row["id"])
    if deleted:
        q_conn.execute("DELETE FROM sequences WHERE id = ?", (seq_id,))
        return
    existing = q_conn.execute("SELECT sequence, metadata FROM sequences WHERE id = ?", (seq_id,)).fetchone()
    local_seq = existing[0] if existing is not None else None
    cloud_seq = row.get("sequence_text")
    final_seq = cloud_seq if cloud_seq is not None else local_seq

    meta = _parse_json_dict(row.get("metadata_json"))
    if not meta and existing is not None and existing[1]:
        meta = _parse_json_dict(existing[1])
    if row.get("storage_uri"):
        meta["storage_uri"] = str(row["storage_uri"])
    if row.get("seq_sha256") and (
        cloud_seq is None or row.get("storage_uri") or "seq_sha256" in meta or "seqSha256" in meta
    ):
        meta["seq_sha256"] = str(row["seq_sha256"])
    meta_text = json.dumps(meta, ensure_ascii=False, separators=(",", ":")) if meta else "{}"

    q_conn.execute(
        """
        INSERT OR REPLACE INTO sequences (
            id, sample_id, sample_code, seq_type, title, sequence,
            seq_len, gc_content, metadata, added_at, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            seq_id,
            str(row.get("sample_id") or ""),
            str(row.get("sample_code") or ""),
            str(row.get("seq_type") or ""),
            str(row.get("title") or ""),
            final_seq,
            int(row.get("seq_len") or 0),
            float(row["gc_content"]) if row.get("gc_content") is not None else None,
            meta_text,
            _ts_text(row.get("added_at")),
            _ts_text(row.get("created_at") or row.get("added_at")),
        ),
    )


def _apply_sample_batch_row(
    s_conn: sqlite3.Connection, _q_conn: sqlite3.Connection, _target: str, row: Dict[str, Any], deleted: bool
) -> None:
    bid = str(row["id"])
    if deleted:
        s_conn.execute("DELETE FROM sample_batches WHERE id = ?", (bid,))
        return
    s_conn.execute(
        """
        INSERT OR REPLACE INTO sample_batches (
            id, sample_id, batch_code, passage_number, initial_titer, current_titer,
            titer_unit, volume_ul, storage_temp, measured_at, expires_at,
            notes, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            bid,
            str(row.get("sample_id") or ""),
            str(row.get("batch_code") or ""),
            int(row.get("passage_number") or 0),
            row.get("initial_titer"),
            row.get("current_titer"),
            str(row.get("titer_unit") or "PFU/mL"),
            row.get("volume_ul"),
            str(row.get("storage_temp") or ""),
            str(row.get("measured_at") or ""),
            str(row.get("expires_at") or ""),
            row.get("notes"),
            _ts_text(row.get("created_at")),
            _ts_text(row.get("updated_at")),
        ),
    )


def _apply_matching_panel_row(
    s_conn: sqlite3.Connection, _q_conn: sqlite3.Connection, _target: str, row: Dict[str, Any], deleted: bool
) -> None:
    pid = str(row["id"])
    if deleted:
        s_conn.execute("DELETE FROM matching_panels WHERE id = ?", (pid,))
        return
    s_conn.execute(
        """
        INSERT OR REPLACE INTO matching_panels (
            id, name, description, assay_method, default_metric,
            default_conditions_json, connector_id, last_synced_at,
            is_local_archived, created_at, updated_at,
            experiment_code, dish_shape, plate_capacity, layout_json,
            fill_order, axis, replicate_count, status, operator, assay_date
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            pid,
            str(row.get("name") or ""),
            row.get("description"),
            str(row.get("assay_method") or "spot"),
            str(row.get("default_metric") or "lysis_score"),
            _json_str_or_none(row.get("default_conditions_json")),
            row.get("connector_id"),
            _ts_text(row.get("last_synced_at")) if row.get("last_synced_at") else None,
            row_mapper._to_int_flag(row.get("is_local_archived"), 1),
            _ts_text(row.get("created_at")),
            _ts_text(row.get("updated_at")),
            row.get("experiment_code"),
            str(row.get("dish_shape") or "square"),
            int(row.get("plate_capacity") or 36),
            _json_str_or_none(row.get("layout_json")),
            str(row.get("fill_order") or "row"),
            str(row.get("axis") or "host_per_plate"),
            int(row.get("replicate_count") or 1),
            str(row.get("status") or "draft"),
            row.get("operator"),
            row.get("assay_date"),
        ),
    )


def _apply_matching_plate_row(
    s_conn: sqlite3.Connection, _q_conn: sqlite3.Connection, _target: str, row: Dict[str, Any], deleted: bool
) -> None:
    plate_id = str(row["id"])
    if deleted:
        s_conn.execute("DELETE FROM matching_plate_wells WHERE plate_id = ?", (plate_id,))
        s_conn.execute("DELETE FROM matching_plates WHERE id = ?", (plate_id,))
        return
    s_conn.execute(
        """
        INSERT OR REPLACE INTO matching_plates (
            id, panel_id, plate_no, host_strain_id, host_name, host_species,
            block_index, replicate_index, capacity, layout_json, orientation_json,
            status, spotted_at, read_at, notes, layout_locked, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            plate_id,
            str(row.get("panel_id") or ""),
            str(row.get("plate_no") or ""),
            row.get("host_strain_id"),
            str(row.get("host_name") or ""),
            row.get("host_species"),
            int(row.get("block_index") or 1),
            int(row.get("replicate_index") or 1),
            int(row.get("capacity") or 36),
            _json_str_or_none(row.get("layout_json")),
            _json_str_or_none(row.get("orientation_json")),
            str(row.get("status") or "designed"),
            _ts_text(row.get("spotted_at")) if row.get("spotted_at") else None,
            _ts_text(row.get("read_at")) if row.get("read_at") else None,
            row.get("notes"),
            row_mapper._to_int_flag(row.get("layout_locked"), 0),
            _ts_text(row.get("created_at")),
            _ts_text(row.get("updated_at")),
        ),
    )


def _apply_matching_plate_well_row(
    s_conn: sqlite3.Connection, _q_conn: sqlite3.Connection, _target: str, row: Dict[str, Any], deleted: bool
) -> None:
    well_id = str(row["id"])
    if deleted:
        s_conn.execute("DELETE FROM matching_plate_wells WHERE id = ?", (well_id,))
        return
    s_conn.execute(
        """
        INSERT OR REPLACE INTO matching_plate_wells (
            id, plate_id, well_label, well_index, row, col,
            pos_x, pos_y, phage_sample_id, phage_name,
            well_status, notes, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            well_id,
            str(row.get("plate_id") or ""),
            str(row.get("well_label") or ""),
            int(row.get("well_index") or 0),
            row.get("row"),
            row.get("col"),
            float(row.get("pos_x") or 0.0),
            float(row.get("pos_y") or 0.0),
            row.get("phage_sample_id"),
            row.get("phage_name"),
            str(row.get("well_status") or "normal"),
            row.get("notes"),
            _ts_text(row.get("created_at")),
            _ts_text(row.get("updated_at")),
        ),
    )


def _apply_phage_assay_row(
    s_conn: sqlite3.Connection, _q_conn: sqlite3.Connection, _target: str, row: Dict[str, Any], deleted: bool
) -> None:
    aid = str(row["id"])
    if deleted:
        s_conn.execute("DELETE FROM phage_host_assays WHERE id = ?", (aid,))
        return
    existing = s_conn.execute(
        "SELECT od_curve_json FROM phage_host_assays WHERE id = ?", (aid,)
    ).fetchone()
    mirror = s_conn.execute(
        "SELECT od_curve_json FROM cloud_assay_curves_mirror WHERE assay_id = ?", (aid,)
    ).fetchone()
    od_curve = (
        mirror[0]
        if (mirror is not None and mirror[0])
        else (existing[0] if existing is not None else None)
    )
    s_conn.execute(
        """
        INSERT OR REPLACE INTO phage_host_assays (
            id, phage_sample_id, host_strain_id, host_name, host_species,
            assay_type, lysis_score, eop, spot_grade, plaque_diameter_mm,
            halo_diameter_mm, moi, assay_date, operator, notes,
            created_at, updated_at, panel_id, phage_name, condition_json,
            replicate_index, growth_inhibition_pct, auc_ratio, od_curve_json,
            source_type, source_connector_id, external_row_key, synced_at, is_verified,
            plate_id, well_label
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            aid,
            str(row.get("phage_sample_id") or ""),
            row.get("host_strain_id"),
            str(row.get("host_name") or ""),
            str(row.get("host_species") or ""),
            str(row.get("assay_type") or "spot"),
            int(row.get("lysis_score") or 0),
            row.get("eop"),
            str(row.get("spot_grade") or ""),
            row.get("plaque_diameter_mm"),
            row.get("halo_diameter_mm"),
            row.get("moi"),
            str(row.get("assay_date") or ""),
            str(row.get("operator") or ""),
            row.get("notes"),
            _ts_text(row.get("created_at")),
            _ts_text(row.get("updated_at")),
            row.get("panel_id"),
            str(row.get("phage_name") or ""),
            _json_str_or_none(row.get("condition_json")),
            int(row.get("replicate_index") or 1),
            row.get("growth_inhibition_pct"),
            row.get("auc_ratio"),
            od_curve,
            str(row.get("source_type") or "manual"),
            row.get("source_connector_id"),
            row.get("external_row_key"),
            _ts_text(row.get("synced_at")) if row.get("synced_at") else None,
            row_mapper._to_int_flag(row.get("is_verified"), 1),
            row.get("plate_id"),
            row.get("well_label"),
        ),
    )


def _apply_assay_curve_row(
    s_conn: sqlite3.Connection, _q_conn: sqlite3.Connection, _target: str, row: Dict[str, Any], deleted: bool
) -> None:
    aid = str(row["assay_id"])
    if deleted:
        s_conn.execute("DELETE FROM cloud_assay_curves_mirror WHERE assay_id = ?", (aid,))
        s_conn.execute("UPDATE phage_host_assays SET od_curve_json = NULL WHERE id = ?", (aid,))
        return
    curve_json = str(row.get("od_curve_json") or "")
    s_conn.execute(
        """
        INSERT OR REPLACE INTO cloud_assay_curves_mirror (
            assay_id, od_curve_json, sync_version, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?)
        """,
        (
            aid,
            curve_json,
            int(row.get("sync_version") or 1),
            _ts_text(row.get("created_at")),
            _ts_text(row.get("updated_at")),
        ),
    )
    s_conn.execute("UPDATE phage_host_assays SET od_curve_json = ? WHERE id = ?", (curve_json, aid))


def _apply_preservation_batch_row(
    s_conn: sqlite3.Connection, _q_conn: sqlite3.Connection, _target: str, row: Dict[str, Any], deleted: bool
) -> None:
    bid = str(row["id"])
    if deleted:
        s_conn.execute("DELETE FROM preservation_batches WHERE id = ?", (bid,))
        return
    s_conn.execute(
        """
        INSERT OR REPLACE INTO preservation_batches (
            id, connector_id, source_module, status, total_items, synced_items,
            failed_items, print_status, remote_error, tsv_by_sheet_json,
            created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            bid,
            row.get("connector_id"),
            str(row.get("source_module") or ""),
            str(row.get("status") or ""),
            int(row.get("total_items") or 0),
            int(row.get("synced_items") or 0),
            int(row.get("failed_items") or 0),
            str(row.get("print_status") or "pending"),
            row.get("remote_error"),
            row.get("tsv_by_sheet_json"),
            _ts_text(row.get("created_at")),
            _ts_text(row.get("updated_at")),
        ),
    )


def _apply_preservation_item_row(
    s_conn: sqlite3.Connection, _q_conn: sqlite3.Connection, _target: str, row: Dict[str, Any], deleted: bool
) -> None:
    iid = str(row["id"])
    if deleted:
        s_conn.execute("DELETE FROM preservation_batch_items WHERE id = ?", (iid,))
        return
    existing = s_conn.execute(
        "SELECT sequence FROM preservation_batch_items WHERE id = ?", (iid,)
    ).fetchone()
    s_conn.execute(
        """
        INSERT OR REPLACE INTO preservation_batch_items (
            id, batch_id, record_id, sample_code, source_flag, genus_code,
            sheet_name, serial_number, species_cn, species_latin,
            box_id, position, target_excel_row, is_gap_fill, storage_date,
            original_code, country, source, host, sequence, metadata_json,
            local_status, remote_status, print_status, error_message,
            created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            iid,
            str(row.get("batch_id") or ""),
            row.get("record_id"),
            str(row.get("sample_code") or ""),
            str(row.get("source_flag") or "-"),
            str(row.get("genus_code") or ""),
            str(row.get("sheet_name") or ""),
            int(row.get("serial_number") or 0),
            str(row.get("species_cn") or ""),
            str(row.get("species_latin") or ""),
            str(row.get("box_id") or ""),
            str(row.get("position") or ""),
            row.get("target_excel_row"),
            int(row.get("is_gap_fill") or 0),
            str(row.get("storage_date") or ""),
            str(row.get("original_code") or ""),
            str(row.get("country") or ""),
            str(row.get("source") or ""),
            str(row.get("host") or ""),
            existing[0] if existing is not None else None,
            _json_str_or_none(row.get("metadata_json")),
            str(row.get("local_status") or "pending"),
            str(row.get("remote_status") or "pending"),
            str(row.get("print_status") or "pending"),
            row.get("error_message"),
            _ts_text(row.get("created_at")),
            _ts_text(row.get("updated_at")),
        ),
    )


def _apply_analysis_link_row(
    s_conn: sqlite3.Connection, _q_conn: sqlite3.Connection, _target: str, row: Dict[str, Any], deleted: bool
) -> None:
    lid = str(row["id"])
    sid = str(row.get("sample_id") or "")
    mod = str(row.get("module") or "")
    tid = str(row.get("task_id") or "")
    if deleted:
        s_conn.execute(
            "DELETE FROM sample_analysis_links WHERE id = ? OR (sample_id = ? AND module = ? AND task_id = ?)",
            (lid, sid, mod, tid),
        )
        return
    s_conn.execute(
        "DELETE FROM sample_analysis_links WHERE sample_id = ? AND module = ? AND task_id = ? AND id <> ?",
        (sid, mod, tid, lid),
    )
    s_conn.execute(
        """
        INSERT OR REPLACE INTO sample_analysis_links (
            id, sample_id, module, task_id, task_name, status,
            summary_json, result_path, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            lid,
            sid,
            mod,
            tid,
            str(row.get("task_name") or ""),
            str(row.get("status") or ""),
            _json_str_or_none(row.get("summary_json")),
            str(row.get("result_rel_path") or ""),
            _ts_text(row.get("created_at")),
            _ts_text(row.get("updated_at")),
        ),
    )


def _apply_attachment_row(
    s_conn: sqlite3.Connection, _q_conn: sqlite3.Connection, _target: str, row: Dict[str, Any], deleted: bool
) -> None:
    aid = str(row["id"])
    if deleted:
        s_conn.execute("DELETE FROM biobank_attachments WHERE id = ?", (aid,))
        return
    s_conn.execute(
        """
        INSERT OR REPLACE INTO biobank_attachments (
            id, entity_type, entity_id, file_name, file_ext, mime_type,
            size_bytes, sha256, relative_path, notes, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            aid,
            str(row.get("entity_type") or "sample"),
            str(row.get("entity_id") or ""),
            str(row.get("file_name") or ""),
            str(row.get("file_ext") or ""),
            str(row.get("mime_type") or ""),
            int(row.get("size_bytes") or 0),
            str(row.get("sha256") or ""),
            str(row.get("relative_path") or ""),
            row.get("notes"),
            _ts_text(row.get("created_at")),
        ),
    )


_RowApplier = Callable[[sqlite3.Connection, sqlite3.Connection, str, Dict[str, Any], bool], None]

_TABLE_APPLIERS: Dict[str, _RowApplier] = {
    "bacterial_genus_rules": _apply_genus_rule_row,
    "viral_genus_rules": _apply_genus_rule_row,
    "freezers": _apply_freezer_row,
    "bacterial_samples": _apply_sample_row,
    "viral_samples": _apply_sample_row,
    "sample_slot_occupancies": _apply_slot_occupancy_row,
    "bacterial_sequences": _apply_sequence_row,
    "viral_sequences": _apply_sequence_row,
    "bacterial_sample_batches": _apply_sample_batch_row,
    "viral_sample_batches": _apply_sample_batch_row,
    "matching_panels": _apply_matching_panel_row,
    "matching_plates": _apply_matching_plate_row,
    "matching_plate_wells": _apply_matching_plate_well_row,
    "phage_host_assays": _apply_phage_assay_row,
    "phage_assay_curves": _apply_assay_curve_row,
    "preservation_batches": _apply_preservation_batch_row,
    "preservation_batch_items": _apply_preservation_item_row,
    "sample_analysis_links": _apply_analysis_link_row,
    "biobank_attachments": _apply_attachment_row,
}


def apply_pulled_page_in_tx(
    strain_conn: sqlite3.Connection,
    seq_conn: sqlite3.Connection,
    *,
    db_target: str,
    table_name: str,
    rows: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    """将单页云端拉取记录在调用方事务内无损写入本地表并生成实体版本基线条目。"""
    spec = SYNC_TABLE_REGISTRY[(db_target, table_name)]
    pk_col = str(spec["pk_col"])
    applier = _TABLE_APPLIERS[table_name]

    applied = 0
    deleted = 0
    version_entries: List[Dict[str, Any]] = []
    for row in rows:
        entity_id = str(row.get(pk_col) or "").strip()
        if not entity_id:
            continue
        is_del = _is_row_deleted(row)
        applier(strain_conn, seq_conn, db_target, row, is_del)
        if is_del:
            deleted += 1
        else:
            applied += 1
        version_entries.append(
            {
                "entity_id": entity_id,
                "remote_sync_version": int(row.get("sync_version") or 1),
                "remote_updated_at": format_remote_ts(row.get("updated_at")),
                "is_deleted": is_del,
            }
        )

    outbox_store.upsert_entity_versions_in_tx(
        strain_conn,
        db_target=db_target,
        table_name=table_name,
        entries=version_entries,
    )
    return {
        "applied": applied,
        "deleted": deleted,
        "total": len(version_entries),
    }


def refresh_pulled_entity_hashes(
    db_target: str,
    *,
    strain_db_path: Union[str, Path],
    sequences_db_path: Union[str, Path],
    outbox_db_path: Optional[Union[str, Path]] = None,
    only_tables: Optional[Sequence[str]] = None,
) -> int:
    """在拉取全部表落地后按本地提取结果回填 cloud_sync_entity_versions.payload_hash 以防 0 乒乓。"""
    target = str(db_target or "").strip().lower()
    table_filter: Optional[Set[str]] = None
    if only_tables is not None:
        table_filter = {str(t).strip() for t in only_tables if str(t).strip()}
        if not table_filter:
            return 0
    rows_by_table = row_mapper.extract_local_rows_for_target(
        target,
        strain_db_path=strain_db_path,
        sequences_db_path=sequences_db_path,
    )
    entries: List[Tuple[str, str, str]] = []
    for tbl, tbl_rows in rows_by_table.items():
        if table_filter is not None and tbl not in table_filter:
            continue
        spec = SYNC_TABLE_REGISTRY.get((target, tbl))
        pk_col = str(spec["pk_col"]) if spec else "id"
        for item in tbl_rows:
            eid = str(item.get(pk_col) or "").strip()
            if not eid:
                continue
            _, phash = outbox_store._compute_payload_hash("upsert", item)
            entries.append((tbl, eid, phash))

    if not entries:
        return 0
    target_outbox = Path(outbox_db_path) if outbox_db_path is not None else Path(strain_db_path)
    with closing(sqlite3.connect(target_outbox)) as conn:
        conn.execute("PRAGMA busy_timeout=5000")
        updated = outbox_store.update_entity_hashes_in_tx(conn, db_target=target, entries=entries)
        conn.commit()
    return updated


def _semantic_normalize_row(table_name: str, row: Dict[str, Any]) -> Dict[str, Any]:
    norm: Dict[str, Any] = {}
    for k, v in row.items():
        if k in _COMPARE_IGNORE_FIELDS:
            continue
        if table_name == "freezers" and k == "structure_json":
            expanded = row_mapper.expand_freezer_structure_json(v)
            try:
                norm[k] = json.loads(expanded)
            except json.JSONDecodeError:
                norm[k] = expanded
        elif isinstance(v, str) and k.endswith("_json"):
            try:
                norm[k] = json.loads(v)
            except json.JSONDecodeError:
                norm[k] = v
        else:
            norm[k] = v
    return norm


def _safe_extract_rows(
    db_target: str,
    strain_path: Path,
    seq_path: Path,
) -> Dict[str, List[Dict[str, Any]]]:
    if not strain_path.exists():
        return {}
    actual_seq = seq_path if seq_path.exists() else None
    return row_mapper.extract_local_rows_for_target(
        db_target,
        strain_db_path=strain_path,
        sequences_db_path=actual_seq,
    )


def compare_shadow_with_local(
    db_target: str,
    *,
    shadow_strain_db: Optional[Union[str, Path]] = None,
    shadow_sequences_db: Optional[Union[str, Path]] = None,
    prod_strain_db: Optional[Union[str, Path]] = None,
    prod_sequences_db: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """纯只读对比影子库与生产库各同步表的行数、主键差集与业务语义等价性。"""
    target = str(db_target or "").strip().lower()
    s_strain = Path(shadow_strain_db) if shadow_strain_db is not None else DEFAULT_SHADOW_STRAIN_DB
    s_seq = Path(shadow_sequences_db) if shadow_sequences_db is not None else DEFAULT_SHADOW_SEQUENCES_DB
    p_strain = Path(prod_strain_db) if prod_strain_db is not None else outbox_store.DEFAULT_STRAIN_DB_PATH
    p_seq = Path(prod_sequences_db) if prod_sequences_db is not None else outbox_store.DEFAULT_SEQUENCES_DB_PATH

    shadow_data = _safe_extract_rows(target, s_strain, s_seq)
    prod_data = _safe_extract_rows(target, p_strain, p_seq)

    table_names = sorted(tbl for (prof, tbl) in SYNC_TABLE_REGISTRY if prof == target)
    all_matched = True
    tables_report: Dict[str, Dict[str, Any]] = {}

    for tbl in table_names:
        pk_col = str(SYNC_TABLE_REGISTRY[(target, tbl)]["pk_col"])
        s_map = {str(r[pk_col]): r for r in shadow_data.get(tbl, []) if r.get(pk_col)}
        p_map = {str(r[pk_col]): r for r in prod_data.get(tbl, []) if r.get(pk_col)}

        s_keys: Set[str] = set(s_map.keys())
        p_keys: Set[str] = set(p_map.keys())
        only_shadow = sorted(s_keys - p_keys)
        only_prod = sorted(p_keys - s_keys)

        mismatched: List[str] = []
        for eid in sorted(s_keys & p_keys):
            if _semantic_normalize_row(tbl, s_map[eid]) != _semantic_normalize_row(tbl, p_map[eid]):
                mismatched.append(eid)

        tbl_matched = (not only_shadow) and (not only_prod) and (not mismatched)
        if not tbl_matched:
            all_matched = False

        tables_report[tbl] = {
            "matched": tbl_matched,
            "shadow_count": len(s_map),
            "prod_count": len(p_map),
            "only_in_shadow": only_shadow[:20],
            "only_in_prod": only_prod[:20],
            "mismatched_ids": mismatched[:20],
        }

    return {
        "success": True,
        "ok": True,
        "profile_id": target,
        "matched": all_matched,
        "tables": tables_report,
    }
