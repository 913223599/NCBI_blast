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
            created_at TEXT,
            updated_at TEXT
        )
        """
    )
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
    cursor.execute("DELETE FROM matching_panels")
    cursor.execute("DELETE FROM biobank_sync_runs")
