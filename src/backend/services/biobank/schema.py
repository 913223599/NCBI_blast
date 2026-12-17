# -*- coding: utf-8 -*-
"""
菌毒种库配型谱、本地附件归档与在线文档连接器的幂等数据库 Schema 管理。

在保持既有 strain.db 表结构与 5 个既有索引完全兼容的前提下：
- 幂等扩展 phage_host_assays 列及二级索引；
- 幂等创建 matching_panels、biobank_attachments、biobank_connectors、biobank_sync_runs 表；
- 提供与 StrainDBManager 复用的级联清理辅助函数。
"""
from __future__ import annotations

import logging
import sqlite3
from typing import Iterable, List, Tuple

logger = logging.getLogger(__name__)

_PHAGE_HOST_ASSAYS_EXTRA_COLUMNS: Tuple[Tuple[str, str], ...] = (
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
    ("cloud_sync_id", "TEXT"),
)

_MATCHING_PANELS_EXTRA_COLUMNS: Tuple[Tuple[str, str], ...] = (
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
)

_BIOBANK_CONNECTORS_EXTRA_COLUMNS: Tuple[Tuple[str, str], ...] = (
    ("auto_sync_enabled", "INTEGER DEFAULT 0"),
    ("sync_interval_minutes", "INTEGER DEFAULT 30"),
    ("auto_sync_sheet_id", "TEXT"),
    ("last_checked_at", "TEXT"),
    ("last_fingerprint", "TEXT"),
    ("last_change_status", "TEXT DEFAULT 'never'"),
    ("last_changed_at", "TEXT"),
)

_PRESERVATION_BATCH_ITEMS_EXTRA_COLUMNS: Tuple[Tuple[str, str], ...] = (
    ("country", "TEXT"),
)

_MATCHING_PLATE_WELLS_EXTRA_COLUMNS: Tuple[Tuple[str, str], ...] = (
    ("well_status", "TEXT DEFAULT 'normal'"),
    ("notes", "TEXT"),
)


def ensure_biobank_schema(cursor: sqlite3.Cursor) -> None:
    """幂等初始化或升级配型谱、附件与在线连接器相关表结构及索引。"""
    cursor.execute("PRAGMA table_info(phage_host_assays)")
    existing_cols = {row[1] for row in cursor.fetchall()}

    for col_name, col_def in _PHAGE_HOST_ASSAYS_EXTRA_COLUMNS:
        if col_name not in existing_cols:
            logger.info("Biobank Schema Migration: 为 phage_host_assays 追加列 %s", col_name)
            cursor.execute(f"ALTER TABLE phage_host_assays ADD COLUMN {col_name} {col_def}")

    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_pha_host_strain ON phage_host_assays(host_strain_id)"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_pha_panel ON phage_host_assays(panel_id)"
    )

    cursor.execute(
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
    cursor.execute("PRAGMA table_info(matching_panels)")
    existing_panel_cols = {row[1] for row in cursor.fetchall()}
    for col_name, col_def in _MATCHING_PANELS_EXTRA_COLUMNS:
        if col_name not in existing_panel_cols:
            logger.info("Biobank Schema Migration: 为 matching_panels 追加列 %s", col_name)
            cursor.execute(f"ALTER TABLE matching_panels ADD COLUMN {col_name} {col_def}")

    _ensure_matching_plate_schema(cursor)

    cursor.execute(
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
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_ba_entity ON biobank_attachments(entity_type, entity_id)"
    )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS biobank_connectors (
            id TEXT PRIMARY KEY,
            plugin_id TEXT NOT NULL,
            name TEXT NOT NULL,
            enabled INTEGER DEFAULT 1,
            config_json TEXT,
            mapping_profile_json TEXT,
            target_type TEXT DEFAULT 'matching_assays',
            last_sync_status TEXT,
            last_sync_at TEXT,
            last_error TEXT,
            auto_sync_enabled INTEGER DEFAULT 0,
            sync_interval_minutes INTEGER DEFAULT 30,
            auto_sync_sheet_id TEXT,
            last_checked_at TEXT,
            last_fingerprint TEXT,
            last_change_status TEXT DEFAULT 'never',
            last_changed_at TEXT,
            created_at TEXT,
            updated_at TEXT
        )
        """
    )
    cursor.execute("PRAGMA table_info(biobank_connectors)")
    existing_connector_cols = {row[1] for row in cursor.fetchall()}
    for col_name, col_def in _BIOBANK_CONNECTORS_EXTRA_COLUMNS:
        if col_name not in existing_connector_cols:
            logger.info("Biobank Schema Migration: 为 biobank_connectors 追加列 %s", col_name)
            cursor.execute(f"ALTER TABLE biobank_connectors ADD COLUMN {col_name} {col_def}")
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_bc_plugin ON biobank_connectors(plugin_id)"
    )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS biobank_sync_runs (
            id TEXT PRIMARY KEY,
            connector_id TEXT NOT NULL,
            target_type TEXT NOT NULL,
            panel_id TEXT,
            status TEXT NOT NULL,
            total_rows INTEGER DEFAULT 0,
            inserted_count INTEGER DEFAULT 0,
            updated_count INTEGER DEFAULT 0,
            conflict_count INTEGER DEFAULT 0,
            skipped_count INTEGER DEFAULT 0,
            snapshot_rel_path TEXT,
            diff_summary_json TEXT,
            error_message TEXT,
            started_at TEXT,
            finished_at TEXT
        )
        """
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_bsr_connector ON biobank_sync_runs(connector_id)"
    )

    cursor.execute(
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

    from .strain_sheet_normalizer import BUILTIN_GENUS_RULES, BUILTIN_PHAGE_GENUS_RULES

    cursor.executemany(
        """
        INSERT OR IGNORE INTO biobank_genus_rules (
            genus_code, genus_cn, genus_latin, sheet_name, is_builtin, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, 1, '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z')
        """,
        [
            (code, cn, latin, sheet)
            for code, cn, latin, sheet in (*BUILTIN_GENUS_RULES, *BUILTIN_PHAGE_GENUS_RULES)
        ],
    )

    cursor.execute(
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

    cursor.execute(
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
    cursor.execute("PRAGMA table_info(preservation_batch_items)")
    existing_pbi_cols = {row[1] for row in cursor.fetchall()}
    for col_name, col_def in _PRESERVATION_BATCH_ITEMS_EXTRA_COLUMNS:
        if col_name not in existing_pbi_cols:
            logger.info("Biobank Schema Migration: 为 preservation_batch_items 追加列 %s", col_name)
            cursor.execute(f"ALTER TABLE preservation_batch_items ADD COLUMN {col_name} {col_def}")
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_pbi_batch ON preservation_batch_items(batch_id)"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_pbi_code ON preservation_batch_items(sample_code)"
    )


def _ensure_matching_plate_schema(cursor: sqlite3.Cursor) -> None:
    """幂等创建配型谱「板 / 点位」结构及溯源索引。"""
    cursor.execute(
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
    # 兼容旧库：早期 UNIQUE(panel_id, host_name, ...) 会让重名宿主在生成板时被静默合并，
    # 这里重建表改为按 host_strain_id 唯一（缺失时才退回 host_name）。
    cursor.execute("PRAGMA table_info(matching_plates)")
    existing_plate_cols = {row[1] for row in cursor.fetchall()}
    if "layout_locked" not in existing_plate_cols:
        logger.info("Biobank Schema Migration: 为 matching_plates 追加列 layout_locked")
        cursor.execute("ALTER TABLE matching_plates ADD COLUMN layout_locked INTEGER NOT NULL DEFAULT 0")
    row = cursor.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='matching_plates'"
    ).fetchone()
    if row and "UNIQUE(panel_id, host_name" in " ".join((row[0] or "").split()):
        logger.info("Biobank Schema Migration: 重建 matching_plates 以移除 host_name 唯一约束")
        cursor.execute("PRAGMA foreign_keys=OFF")
        cursor.execute("ALTER TABLE matching_plates RENAME TO matching_plates_legacy")
        cursor.execute(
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
                layout_locked INTEGER NOT NULL DEFAULT 0,
                created_at TEXT,
                updated_at TEXT
            )
            """
        )
        cursor.execute(
            """
            INSERT INTO matching_plates (
                id, panel_id, plate_no, host_strain_id, host_name, host_species,
                block_index, replicate_index, capacity, layout_json, orientation_json,
                status, spotted_at, read_at, notes, layout_locked, created_at, updated_at
            )
            SELECT
                id, panel_id, plate_no, host_strain_id, host_name, host_species,
                block_index, replicate_index, capacity, layout_json, orientation_json,
                status, spotted_at, read_at, notes, layout_locked, created_at, updated_at
            FROM matching_plates_legacy
            """
        )
        cursor.execute("DROP TABLE matching_plates_legacy")
        cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_mp_host_id_unique
        ON matching_plates(panel_id, host_strain_id, block_index, replicate_index)
        WHERE host_strain_id IS NOT NULL AND host_strain_id <> ''
        """
    )
    cursor.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_mp_host_name_unique
        ON matching_plates(panel_id, host_name, block_index, replicate_index)
        WHERE host_strain_id IS NULL OR host_strain_id = ''
        """
    )
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_mp_panel ON matching_plates(panel_id)")

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS matching_plate_wells (
            id TEXT PRIMARY KEY,
            plate_id TEXT NOT NULL,
            well_label TEXT NOT NULL,
            well_index INTEGER NOT NULL,
            row INTEGER,
            col INTEGER,
            pos_x REAL NOT NULL,
            pos_y REAL NOT NULL,
            phage_sample_id TEXT,
            phage_name TEXT,
            created_at TEXT,
            updated_at TEXT,
            UNIQUE(plate_id, well_label)
        )
        """
    )
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_mpw_plate ON matching_plate_wells(plate_id)")
    cursor.execute("PRAGMA table_info(matching_plate_wells)")
    existing_well_cols = {row[1] for row in cursor.fetchall()}
    for col_name, col_def in _MATCHING_PLATE_WELLS_EXTRA_COLUMNS:
        if col_name not in existing_well_cols:
            logger.info("Biobank Schema Migration: 为 matching_plate_wells 追加列 %s", col_name)
            cursor.execute(f"ALTER TABLE matching_plate_wells ADD COLUMN {col_name} {col_def}")
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_pha_plate_well ON phage_host_assays(plate_id, well_label)"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_pha_cloud_sync_id ON phage_host_assays(cloud_sync_id)"
    )
    _ensure_plate_well_unique_index(cursor)
    _ensure_matching_profiles_and_curves_schema(cursor)


def _ensure_plate_well_unique_index(cursor: sqlite3.Cursor) -> None:
    """为非空实验板点位创建部分唯一索引；升级前如发现历史重复绑定则保留最新一条并解绑旧副本。"""
    dup_groups = cursor.execute(
        """
        SELECT plate_id, well_label
        FROM phage_host_assays
        WHERE plate_id IS NOT NULL AND well_label IS NOT NULL
        GROUP BY plate_id, well_label
        HAVING COUNT(*) > 1
        """
    ).fetchall()
    for grp in dup_groups:
        rows = cursor.execute(
            """
            SELECT id FROM phage_host_assays
            WHERE plate_id = ? AND well_label = ?
            ORDER BY updated_at DESC, created_at DESC, id DESC
            """,
            (grp[0], grp[1]),
        ).fetchall()
        stale_ids = [str(r[0]) for r in rows[1:]]
        if stale_ids:
            logger.warning(
                "Biobank Schema Migration: 发现重复板点位绑定 (%s, %s)，保留最新记录并解绑 %d 条旧副本",
                grp[0],
                grp[1],
                len(stale_ids),
            )
            placeholders = ", ".join("?" for _ in stale_ids)
            cursor.execute(
                f"UPDATE phage_host_assays SET plate_id = NULL, well_label = NULL WHERE id IN ({placeholders})",
                tuple(stale_ids),
            )
    cursor.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS ux_pha_plate_well_nonnull
        ON phage_host_assays(plate_id, well_label)
        WHERE plate_id IS NOT NULL AND well_label IS NOT NULL
        """
    )


def _ensure_matching_profiles_and_curves_schema(cursor: sqlite3.Cursor) -> None:
    """创建本地独立 OD600 生长曲线表与配对物化共识画像表。"""
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS phage_assay_curves (
            assay_id TEXT PRIMARY KEY,
            od_curve_json TEXT,
            auc_ratio REAL,
            growth_inhibition_pct REAL,
            created_at TEXT,
            updated_at TEXT
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS phage_host_profiles (
            phage_key TEXT NOT NULL,
            host_key TEXT NOT NULL,
            phage_sample_id TEXT,
            phage_name TEXT,
            host_strain_id TEXT,
            host_name TEXT,
            host_species TEXT,
            spot_grade TEXT,
            lysis_score INTEGER,
            eop REAL,
            is_positive INTEGER NOT NULL DEFAULT 0,
            has_halo INTEGER NOT NULL DEFAULT 0,
            is_turbid INTEGER NOT NULL DEFAULT 0,
            has_conflict INTEGER NOT NULL DEFAULT 0,
            assay_count INTEGER NOT NULL DEFAULT 1,
            latest_assay_id TEXT,
            latest_assay_date TEXT,
            latest_panel_id TEXT,
            max_lysis_score INTEGER,
            updated_at TEXT,
            PRIMARY KEY (phage_key, host_key)
        )
        """
    )
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_php_phage ON phage_host_profiles(phage_key)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_php_host ON phage_host_profiles(host_key)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_php_latest_assay ON phage_host_profiles(latest_assay_id)")
    _ensure_genomic_feature_cache_schema(cursor)


def _ensure_genomic_feature_cache_schema(cursor: sqlite3.Cursor) -> None:
    """幂等创建样本基因组特征（RBP 尾丝蛋白与防御/抗防御）及 RBP 同源比对增量缓存表。"""
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS biobank_sample_genomic_features (
            sample_id TEXT PRIMARY KEY,
            sample_type TEXT NOT NULL DEFAULT '',
            source_signature TEXT NOT NULL DEFAULT '',
            annotation_task_id TEXT,
            structure_task_id TEXT,
            lifestyle TEXT,
            defense_scan_status TEXT NOT NULL DEFAULT 'unavailable',
            rbp_proteins_json TEXT NOT NULL DEFAULT '[]',
            defense_systems_json TEXT NOT NULL DEFAULT '[]',
            anti_defense_json TEXT NOT NULL DEFAULT '[]',
            updated_at TEXT
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS biobank_rbp_homology_cache (
            phage_a_id TEXT NOT NULL,
            phage_b_id TEXT NOT NULL,
            engine TEXT NOT NULL,
            signature_pair TEXT NOT NULL,
            rbp_score REAL NOT NULL DEFAULT 0.0,
            best_pident REAL NOT NULL DEFAULT 0.0,
            c_term_cov REAL NOT NULL DEFAULT 0.0,
            c_term_matched INTEGER NOT NULL DEFAULT 0,
            n_term_only INTEGER NOT NULL DEFAULT 0,
            matched_pairs_json TEXT NOT NULL DEFAULT '[]',
            updated_at TEXT,
            PRIMARY KEY (phage_a_id, phage_b_id, engine)
        )
        """
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_rbp_cache_a ON biobank_rbp_homology_cache(phage_a_id)"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_rbp_cache_b ON biobank_rbp_homology_cache(phage_b_id)"
    )


def cascade_delete_biobank_attachments(cursor: sqlite3.Cursor, record_ids: Iterable[str]) -> None:
    """删除样本关联的本地附件索引（供 StrainDBManager 级联删除调用）。"""
    ids: List[str] = [str(rid) for rid in record_ids if rid]
    if not ids:
        return
    cursor.executemany(
        "DELETE FROM biobank_attachments WHERE entity_type = 'sample' AND entity_id = ?",
        [(rid,) for rid in ids],
    )


def clear_biobank_tables(cursor: sqlite3.Cursor) -> None:
    """清空配型谱、附件索引与同步审计表（保留连接器配置由用户自主管理或另行清理）。"""
    cursor.execute("DELETE FROM biobank_attachments")
    cursor.execute("DELETE FROM matching_plate_wells")
    cursor.execute("DELETE FROM matching_plates")
    cursor.execute("DELETE FROM matching_panels")
    cursor.execute("DELETE FROM biobank_sync_runs")
