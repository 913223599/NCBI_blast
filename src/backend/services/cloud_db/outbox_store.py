# -*- coding: utf-8 -*-
"""
Phase 2A 本地云端同步 Outbox 队列、同步状态与冲突台账持久化存储。

职责边界：
- 在本地 SQLite 中幂等创建 sync_outbox、cloud_sync_state、cloud_sync_conflicts 表；
- 支持同事务原子写入样本变更与孔位软删/新增事件（保证孔位生命周期闭环）；
- 按 (db_target, table_name, entity_id) 折叠 pending 变更队列；
- 扫描存量本地库并基于 payload_hash 幂等去重入队。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import threading
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple, Union

from src.backend.services.cloud_db.row_mapper import (
    extract_local_rows_for_target,
    make_slot_occupancy_id,
)
from src.backend.services.cloud_db.schema_registry import SYNC_TABLE_REGISTRY

logger = logging.getLogger(__name__)

_PROJECT_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_STRAIN_DB_PATH = _PROJECT_ROOT / "database" / "strain.db"
DEFAULT_SEQUENCES_DB_PATH = _PROJECT_ROOT / "database" / "sequences.db"

_VALID_TARGETS: frozenset[str] = frozenset({"bacterial", "viral"})
_OUTBOX_STATUSES: Tuple[str, ...] = ("pending", "pushed", "conflict", "failed")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _resolve_db_path(db_path: Optional[Union[str, Path]]) -> Path:
    if db_path is not None:
        return Path(db_path)
    from src.backend.db_paths import resolve_default_db_path

    return resolve_default_db_path()


def _open_conn(db_path: Optional[Union[str, Path]]) -> sqlite3.Connection:
    target_path = _resolve_db_path(db_path)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def _compute_payload_hash(operation: str, payload: Optional[Dict[str, Any]]) -> Tuple[Optional[str], str]:
    payload_json = (
        json.dumps(payload, ensure_ascii=False, sort_keys=True)
        if payload is not None
        else None
    )
    material = f"{operation}:{payload_json if payload_json is not None else ''}"
    payload_hash = hashlib.sha256(material.encode("utf-8")).hexdigest()
    return payload_json, payload_hash


def _create_tables_on_conn(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sync_outbox (
            change_id TEXT PRIMARY KEY,
            db_target TEXT NOT NULL,
            table_name TEXT NOT NULL,
            entity_id TEXT NOT NULL,
            operation TEXT NOT NULL,
            base_sync_version INTEGER NOT NULL DEFAULT 1,
            payload_hash TEXT NOT NULL DEFAULT '',
            payload_json TEXT,
            status TEXT NOT NULL DEFAULT 'pending',
            error_code TEXT NOT NULL DEFAULT '',
            error_message TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_so_target_status
        ON sync_outbox(db_target, status, created_at)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_so_entity
        ON sync_outbox(db_target, table_name, entity_id, status)
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS cloud_sync_state (
            state_key TEXT PRIMARY KEY,
            state_value TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS cloud_sync_conflicts (
            conflict_id TEXT PRIMARY KEY,
            db_target TEXT NOT NULL,
            table_name TEXT NOT NULL,
            entity_id TEXT NOT NULL,
            conflict_type TEXT NOT NULL,
            message TEXT NOT NULL,
            local_sync_version INTEGER,
            remote_sync_version INTEGER,
            local_summary_json TEXT,
            remote_summary_json TEXT,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL,
            resolved_at TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_csc_status
        ON cloud_sync_conflicts(db_target, status, created_at)
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS cloud_sync_cursors (
            device_id TEXT NOT NULL,
            db_target TEXT NOT NULL,
            table_name TEXT NOT NULL,
            last_cursor_ts TEXT NOT NULL DEFAULT '',
            last_cursor_pk TEXT NOT NULL DEFAULT '',
            in_flight_upper_bound_ts TEXT NOT NULL DEFAULT '',
            in_flight_page_ts TEXT NOT NULL DEFAULT '',
            in_flight_page_pk TEXT NOT NULL DEFAULT '',
            last_pulled_rows INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (device_id, db_target, table_name)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS cloud_sync_entity_versions (
            db_target TEXT NOT NULL,
            table_name TEXT NOT NULL,
            entity_id TEXT NOT NULL,
            remote_sync_version INTEGER NOT NULL DEFAULT 1,
            remote_updated_at TEXT NOT NULL DEFAULT '',
            payload_hash TEXT NOT NULL DEFAULT '',
            is_deleted INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (db_target, table_name, entity_id)
        )
        """
    )


_INITIALIZED_SCHEMA_KEYS: Set[Tuple[str, int]] = set()
_INITIALIZED_SCHEMA_LOCK = threading.Lock()


def _resolve_conn_schema_cache_key(conn: sqlite3.Connection) -> Optional[Tuple[str, int]]:
    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
        main_file = ""
        for row in rows:
            if str(row[1]) == "main":
                main_file = str(row[2] or "").strip()
                break
        if not main_file or main_file == ":memory:":
            return None
        resolved = str(Path(main_file).resolve())
        stat = os.stat(resolved)
        return (resolved, int(getattr(stat, "st_ino", 0)))
    except Exception:
        return None


def ensure_outbox_schema(
    conn_or_path: Optional[Union[sqlite3.Connection, str, Path]] = None,
) -> None:
    """幂等创建 sync_outbox、cloud_sync_state 与 cloud_sync_conflicts 表结构（按文件 inode 进程级缓存跳过重复 DDL）。"""
    if isinstance(conn_or_path, sqlite3.Connection):
        cache_key = _resolve_conn_schema_cache_key(conn_or_path)
        if cache_key is not None:
            with _INITIALIZED_SCHEMA_LOCK:
                if cache_key in _INITIALIZED_SCHEMA_KEYS:
                    return
        _create_tables_on_conn(conn_or_path)
        if cache_key is not None:
            with _INITIALIZED_SCHEMA_LOCK:
                _INITIALIZED_SCHEMA_KEYS.add(cache_key)
        return
    with closing(_open_conn(conn_or_path)) as conn:
        cache_key = _resolve_conn_schema_cache_key(conn)
        if cache_key is not None:
            with _INITIALIZED_SCHEMA_LOCK:
                if cache_key in _INITIALIZED_SCHEMA_KEYS:
                    return
        _create_tables_on_conn(conn)
        conn.commit()
        if cache_key is not None:
            with _INITIALIZED_SCHEMA_LOCK:
                _INITIALIZED_SCHEMA_KEYS.add(cache_key)


def _get_or_create_device_id(conn: sqlite3.Connection) -> str:
    row = conn.execute(
        "SELECT state_value FROM cloud_sync_state WHERE state_key = 'device_id'"
    ).fetchone()
    if row is not None and str(row[0] or "").strip():
        return str(row[0]).strip()
    dev_id = f"dev_{uuid.uuid4().hex[:16]}"
    now = _utc_now_iso()
    conn.execute(
        """
        INSERT OR REPLACE INTO cloud_sync_state (state_key, state_value, updated_at)
        VALUES ('device_id', ?, ?)
        """,
        (dev_id, now),
    )
    return dev_id


def get_device_id(db_path: Optional[Union[str, Path]] = None) -> str:
    """读取或持久化生成当前设备唯一 device_id。"""
    with closing(_open_conn(db_path)) as conn:
        _create_tables_on_conn(conn)
        dev_id = _get_or_create_device_id(conn)
        conn.commit()
        return dev_id


def get_sync_enabled(db_path: Optional[Union[str, Path]] = None) -> bool:
    """读取本地自动同步总开关状态（默认 False）。"""
    with closing(_open_conn(db_path)) as conn:
        _create_tables_on_conn(conn)
        row = conn.execute(
            "SELECT state_value FROM cloud_sync_state WHERE state_key = 'sync_enabled'"
        ).fetchone()
        conn.commit()
        if row is None:
            return False
        return str(row[0] or "").strip().lower() in ("1", "true", "yes", "on")


def set_sync_enabled(
    enabled: bool,
    db_path: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """设置同步开关并持久化保存。"""
    flag = bool(enabled)
    now = _utc_now_iso()
    with closing(_open_conn(db_path)) as conn:
        _create_tables_on_conn(conn)
        conn.execute(
            """
            INSERT OR REPLACE INTO cloud_sync_state (state_key, state_value, updated_at)
            VALUES ('sync_enabled', ?, ?)
            """,
            ("1" if flag else "0", now),
        )
        dev_id = _get_or_create_device_id(conn)
        conn.commit()
    return {
        "success": True,
        "ok": True,
        "sync_enabled": flag,
        "device_id": dev_id,
    }


def get_auth_enabled(db_path: Optional[Union[str, Path]] = None) -> bool:
    """读取本地账户密码登录门禁开关状态（默认 False）。"""
    with closing(_open_conn(db_path)) as conn:
        _create_tables_on_conn(conn)
        row = conn.execute(
            "SELECT state_value FROM cloud_sync_state WHERE state_key = 'auth_enabled'"
        ).fetchone()
        conn.commit()
        if row is None:
            return False
        return str(row[0] or "").strip().lower() in ("1", "true", "yes", "on")


def set_auth_enabled(
    enabled: bool,
    db_path: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """设置本地账户密码登录门禁开关并持久化保存。"""
    flag = bool(enabled)
    now = _utc_now_iso()
    with closing(_open_conn(db_path)) as conn:
        _create_tables_on_conn(conn)
        conn.execute(
            """
            INSERT OR REPLACE INTO cloud_sync_state (state_key, state_value, updated_at)
            VALUES ('auth_enabled', ?, ?)
            """,
            ("1" if flag else "0", now),
        )
        dev_id = _get_or_create_device_id(conn)
        conn.commit()
    return {
        "success": True,
        "ok": True,
        "auth_enabled": flag,
        "device_id": dev_id,
    }


def _validate_target(db_target: str) -> str:
    target = str(db_target or "").strip().lower()
    if target not in _VALID_TARGETS:
        raise ValueError(f"不支持的云端目标库 db_target: {db_target}")
    return target


def _insert_outbox_row(
    conn: sqlite3.Connection,
    *,
    db_target: str,
    table_name: str,
    entity_id: str,
    operation: str,
    base_sync_version: int,
    payload: Optional[Dict[str, Any]],
) -> str:
    change_id = f"chg_{uuid.uuid4().hex}"
    now = _utc_now_iso()
    payload_json, payload_hash = _compute_payload_hash(operation, payload)
    conn.execute(
        """
        INSERT INTO sync_outbox (
            change_id, db_target, table_name, entity_id, operation,
            base_sync_version, payload_hash, payload_json, status,
            error_code, error_message, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', '', '', ?, ?)
        """,
        (
            change_id,
            db_target,
            table_name,
            entity_id,
            operation,
            int(base_sync_version),
            payload_hash,
            payload_json,
            now,
            now,
        ),
    )
    return change_id


def enqueue_outbox_event(
    db_target: str,
    table_name: str,
    entity_id: str,
    operation: str,
    *,
    base_sync_version: int = 1,
    payload: Optional[Dict[str, Any]] = None,
    conn: Optional[sqlite3.Connection] = None,
    db_path: Optional[Union[str, Path]] = None,
) -> str:
    """将单条变更事件写入 sync_outbox；传入 conn 时由调用方统一提交事务。"""
    target = _validate_target(db_target)
    table = str(table_name or "").strip()
    eid = str(entity_id or "").strip()
    op = str(operation or "").strip().lower()
    if not table or not eid or not op:
        raise ValueError("table_name、entity_id 与 operation 均不能为空")

    if conn is not None:
        _create_tables_on_conn(conn)
        return _insert_outbox_row(
            conn,
            db_target=target,
            table_name=table,
            entity_id=eid,
            operation=op,
            base_sync_version=base_sync_version,
            payload=payload,
        )

    with closing(_open_conn(db_path)) as local_conn:
        _create_tables_on_conn(local_conn)
        cid = _insert_outbox_row(
            local_conn,
            db_target=target,
            table_name=table,
            entity_id=eid,
            operation=op,
            base_sync_version=base_sync_version,
            payload=payload,
        )
        local_conn.commit()
        return cid


def _write_sample_and_slots_in_tx(
    conn: sqlite3.Connection,
    *,
    target: str,
    sample_id: str,
    sample_code: str,
    old_slots: Sequence[Tuple[str, int]],
    new_slots: Sequence[Tuple[str, int]],
    sample_operation: str,
    sample_payload: Optional[Dict[str, Any]],
    base_sync_version: int,
) -> List[str]:
    _create_tables_on_conn(conn)
    now = _utc_now_iso()
    change_ids: List[str] = []
    sample_table = "bacterial_samples" if target == "bacterial" else "viral_samples"
    op = str(sample_operation or "delete").strip().lower()

    payload_copy = dict(sample_payload) if sample_payload is not None else {}
    payload_copy.setdefault("id", sample_id)
    payload_copy.setdefault("sample_code", sample_code)
    if op == "delete" and not payload_copy.get("deleted_at"):
        payload_copy["deleted_at"] = now

    change_ids.append(
        _insert_outbox_row(
            conn,
            db_target=target,
            table_name=sample_table,
            entity_id=sample_id,
            operation=op,
            base_sync_version=base_sync_version,
            payload=payload_copy,
        )
    )

    for box_id, slot_num in old_slots:
        slot_id = make_slot_occupancy_id(sample_id, box_id, int(slot_num))
        slot_payload = {
            "id": slot_id,
            "sample_id": sample_id,
            "sample_code": sample_code,
            "box_id": str(box_id),
            "slot_number": int(slot_num),
            "deleted_at": now,
        }
        change_ids.append(
            _insert_outbox_row(
                conn,
                db_target=target,
                table_name="sample_slot_occupancies",
                entity_id=slot_id,
                operation="delete",
                base_sync_version=base_sync_version,
                payload=slot_payload,
            )
        )

    for box_id, slot_num in new_slots:
        slot_id = make_slot_occupancy_id(sample_id, box_id, int(slot_num))
        slot_payload = {
            "id": slot_id,
            "sample_id": sample_id,
            "sample_code": sample_code,
            "box_id": str(box_id),
            "slot_number": int(slot_num),
            "deleted_at": None,
        }
        change_ids.append(
            _insert_outbox_row(
                conn,
                db_target=target,
                table_name="sample_slot_occupancies",
                entity_id=slot_id,
                operation="upsert",
                base_sync_version=base_sync_version,
                payload=slot_payload,
            )
        )
    return change_ids


def enqueue_sample_move_or_delete_with_slots(
    db_target: str,
    sample_id: str,
    sample_code: str,
    old_slots: Sequence[Tuple[str, int]],
    *,
    new_slots: Sequence[Tuple[str, int]] = (),
    sample_operation: str = "delete",
    sample_payload: Optional[Dict[str, Any]] = None,
    base_sync_version: int = 1,
    conn: Optional[sqlite3.Connection] = None,
    db_path: Optional[Union[str, Path]] = None,
) -> List[str]:
    """在同一事务中写出样本变更事件、旧孔位软删 delete 事件与新孔位 upsert 事件。"""
    target = _validate_target(db_target)
    if conn is not None:
        return _write_sample_and_slots_in_tx(
            conn,
            target=target,
            sample_id=sample_id,
            sample_code=sample_code,
            old_slots=old_slots,
            new_slots=new_slots,
            sample_operation=sample_operation,
            sample_payload=sample_payload,
            base_sync_version=base_sync_version,
        )

    with closing(_open_conn(db_path)) as local_conn:
        with local_conn:
            return _write_sample_and_slots_in_tx(
                local_conn,
                target=target,
                sample_id=sample_id,
                sample_code=sample_code,
                old_slots=old_slots,
                new_slots=new_slots,
                sample_operation=sample_operation,
                sample_payload=sample_payload,
                base_sync_version=base_sync_version,
            )


def _decode_json_dict(raw: Optional[str]) -> Optional[Dict[str, Any]]:
    if not raw:
        return None
    try:
        loaded = json.loads(raw)
        return loaded if isinstance(loaded, dict) else None
    except json.JSONDecodeError as exc:
        logger.debug("解析 outbox payload_json 失败: %s", exc)
        return None


def fold_pending_outbox(
    db_target: str,
    *,
    limit: int = 1000,
    db_path: Optional[Union[str, Path]] = None,
) -> List[Dict[str, Any]]:
    """按 (db_target, table_name, entity_id) 折叠全部 pending 事件。"""
    target = _validate_target(db_target)
    with closing(_open_conn(db_path)) as conn:
        _create_tables_on_conn(conn)
        rows = conn.execute(
            """
            SELECT change_id, db_target, table_name, entity_id, operation,
                   base_sync_version, payload_hash, payload_json, created_at, updated_at
            FROM sync_outbox
            WHERE db_target = ? AND status = 'pending'
            ORDER BY created_at ASC, rowid ASC
            """,
            (target,),
        ).fetchall()

    grouped: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    ordered_keys: List[Tuple[str, str, str]] = []

    for row in rows:
        key = (str(row["db_target"]), str(row["table_name"]), str(row["entity_id"]))
        if key not in grouped:
            ordered_keys.append(key)
            grouped[key] = {
                "db_target": key[0],
                "table_name": key[1],
                "entity_id": key[2],
                "base_sync_version": int(row["base_sync_version"]),
                "operation": str(row["operation"]),
                "payload_json": row["payload_json"],
                "payload": _decode_json_dict(row["payload_json"]),
                "payload_hash": str(row["payload_hash"] or ""),
                "change_ids": [str(row["change_id"])],
                "created_at": str(row["created_at"]),
                "updated_at": str(row["updated_at"]),
            }
        else:
            entry = grouped[key]
            entry["operation"] = str(row["operation"])
            entry["payload_json"] = row["payload_json"]
            entry["payload"] = _decode_json_dict(row["payload_json"])
            entry["payload_hash"] = str(row["payload_hash"] or "")
            entry["updated_at"] = str(row["updated_at"])
            entry["change_ids"].append(str(row["change_id"]))

    max_items = max(0, int(limit))
    return [grouped[k] for k in ordered_keys[:max_items]]


def count_pending_outbox(
    db_target: str,
    *,
    db_path: Optional[Union[str, Path]] = None,
) -> int:
    """统计指定目标库当前仍处于 pending 状态的唯一实体变更数。"""
    target = _validate_target(db_target)
    with closing(_open_conn(db_path)) as conn:
        _create_tables_on_conn(conn)
        row = conn.execute(
            """
            SELECT COUNT(*) FROM (
                SELECT 1
                FROM sync_outbox
                WHERE db_target = ? AND status = 'pending'
                GROUP BY table_name, entity_id
            )
            """,
            (target,),
        ).fetchone()
    return int(row[0] or 0) if row is not None else 0


def prune_pushed_outbox(
    db_target: str,
    *,
    retain_days: int = 7,
    max_keep: int = 2000,
    db_path: Optional[Union[str, Path]] = None,
) -> int:
    """清理指定目标库过期或超量的历史已推送 (pushed) 流水，避免 sync_outbox 无限累加。"""
    target = _validate_target(db_target)
    cutoff = (datetime.now(timezone.utc) - timedelta(days=max(0, int(retain_days)))).strftime(
        "%Y-%m-%dT%H:%M:%S.%fZ"
    )
    keep_limit = max(0, int(max_keep))
    removed = 0
    with closing(_open_conn(db_path)) as conn:
        _create_tables_on_conn(conn)
        cur_old = conn.execute(
            """
            DELETE FROM sync_outbox
            WHERE db_target = ? AND status = 'pushed' AND updated_at < ?
            """,
            (target, cutoff),
        )
        removed += int(cur_old.rowcount or 0)
        cur_excess = conn.execute(
            """
            DELETE FROM sync_outbox
            WHERE db_target = ? AND status = 'pushed'
              AND rowid NOT IN (
                  SELECT rowid FROM sync_outbox
                  WHERE db_target = ? AND status = 'pushed'
                  ORDER BY updated_at DESC, rowid DESC
                  LIMIT ?
              )
            """,
            (target, target, keep_limit),
        )
        removed += int(cur_excess.rowcount or 0)
        conn.commit()
    return removed


def mark_outbox_items(
    change_ids: Sequence[str],
    status: str,
    *,
    error_code: str = "",
    error_message: str = "",
    db_path: Optional[Union[str, Path]] = None,
) -> int:
    """批量更新指定 change_id 集合的同步状态与错误信息。"""
    ids = [str(cid).strip() for cid in change_ids if str(cid or "").strip()]
    if not ids:
        return 0
    norm_status = str(status or "").strip().lower()
    if norm_status not in _OUTBOX_STATUSES:
        raise ValueError(f"非法的 outbox 状态: {status}")

    now = _utc_now_iso()
    affected = 0
    chunk_size = 500
    with closing(_open_conn(db_path)) as conn:
        _create_tables_on_conn(conn)
        for idx in range(0, len(ids), chunk_size):
            batch = ids[idx : idx + chunk_size]
            placeholders = ", ".join("?" for _ in batch)
            cur = conn.execute(
                f"""
                UPDATE sync_outbox
                SET status = ?, error_code = ?, error_message = ?, updated_at = ?
                WHERE change_id IN ({placeholders})
                """,
                (norm_status, str(error_code or ""), str(error_message or ""), now, *batch),
            )
            affected += int(cur.rowcount or 0)
        conn.commit()
    return affected


def requeue_failed_outbox(
    db_target: str,
    *,
    db_path: Optional[Union[str, Path]] = None,
) -> int:
    """将指定目标库上次失败的 failed Outbox 行复位为 pending 以便断点续传。"""
    target = _validate_target(db_target)
    now = _utc_now_iso()
    with closing(_open_conn(db_path)) as conn:
        _create_tables_on_conn(conn)
        cur = conn.execute(
            """
            UPDATE sync_outbox
            SET status = 'pending', error_code = '', error_message = '', updated_at = ?
            WHERE db_target = ? AND status = 'failed'
            """,
            (now, target),
        )
        conn.commit()
        return int(cur.rowcount or 0)


def record_conflict(
    *,
    db_target: str,
    table_name: str,
    entity_id: str,
    conflict_type: str,
    message: str,
    local_sync_version: Optional[int] = None,
    remote_sync_version: Optional[int] = None,
    local_summary: Optional[Dict[str, Any]] = None,
    remote_summary: Optional[Dict[str, Any]] = None,
    db_path: Optional[Union[str, Path]] = None,
) -> str:
    """记录同步冲突到 cloud_sync_conflicts，返回 conflict_id。"""
    target = _validate_target(db_target)
    conflict_id = f"cnf_{uuid.uuid4().hex[:16]}"
    now = _utc_now_iso()
    local_json = (
        json.dumps(local_summary, ensure_ascii=False)
        if local_summary is not None
        else None
    )
    remote_json = (
        json.dumps(remote_summary, ensure_ascii=False)
        if remote_summary is not None
        else None
    )
    with closing(_open_conn(db_path)) as conn:
        _create_tables_on_conn(conn)
        conn.execute(
            """
            INSERT INTO cloud_sync_conflicts (
                conflict_id, db_target, table_name, entity_id, conflict_type,
                message, local_sync_version, remote_sync_version,
                local_summary_json, remote_summary_json, status, created_at, resolved_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, NULL)
            """,
            (
                conflict_id,
                target,
                str(table_name),
                str(entity_id),
                str(conflict_type),
                str(message),
                local_sync_version,
                remote_sync_version,
                local_json,
                remote_json,
                now,
            ),
        )
        conn.commit()
    return conflict_id


def list_conflicts(
    *,
    db_target: Optional[str] = None,
    status: Optional[str] = "open",
    limit: int = 50,
    db_path: Optional[Union[str, Path]] = None,
) -> List[Dict[str, Any]]:
    """查询冲突列表并解析本地/远端摘要 JSON。"""
    clauses: List[str] = []
    params: List[Any] = []
    if db_target is not None:
        clauses.append("db_target = ?")
        params.append(_validate_target(db_target))
    if status is not None:
        clauses.append("status = ?")
        params.append(str(status).strip().lower())

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(max(1, int(limit)))

    with closing(_open_conn(db_path)) as conn:
        _create_tables_on_conn(conn)
        rows = conn.execute(
            f"""
            SELECT * FROM cloud_sync_conflicts
            {where_sql}
            ORDER BY created_at DESC, rowid DESC
            LIMIT ?
            """,
            tuple(params),
        ).fetchall()

    result: List[Dict[str, Any]] = []
    for row in rows:
        result.append(
            {
                "conflict_id": row["conflict_id"],
                "db_target": row["db_target"],
                "table_name": row["table_name"],
                "entity_id": row["entity_id"],
                "conflict_type": row["conflict_type"],
                "message": row["message"],
                "local_sync_version": row["local_sync_version"],
                "remote_sync_version": row["remote_sync_version"],
                "local_summary_json": row["local_summary_json"],
                "remote_summary_json": row["remote_summary_json"],
                "local_summary": _decode_json_dict(row["local_summary_json"]),
                "remote_summary": _decode_json_dict(row["remote_summary_json"]),
                "status": row["status"],
                "created_at": row["created_at"],
                "resolved_at": row["resolved_at"],
            }
        )
    return result


def save_last_push_summary(
    db_target: str,
    summary: Dict[str, Any],
    *,
    db_path: Optional[Union[str, Path]] = None,
) -> None:
    """保存目标库最近一次推送结果摘要到 cloud_sync_state。"""
    target = _validate_target(db_target)
    now = _utc_now_iso()
    state_key = f"last_push_summary_json:{target}"
    state_val = json.dumps(summary, ensure_ascii=False)
    with closing(_open_conn(db_path)) as conn:
        _create_tables_on_conn(conn)
        conn.execute(
            """
            INSERT OR REPLACE INTO cloud_sync_state (state_key, state_value, updated_at)
            VALUES (?, ?, ?)
            """,
            (state_key, state_val, now),
        )
        conn.commit()


def _empty_counts() -> Dict[str, int]:
    return {"pending": 0, "pushed": 0, "conflict": 0, "failed": 0, "total": 0}


def get_sync_status(
    *,
    db_path: Optional[Union[str, Path]] = None,
    conflict_limit: int = 50,
) -> Dict[str, Any]:
    """汇总设备同步开关、队列计数、待处理冲突与最近推送摘要。"""
    by_target: Dict[str, Dict[str, int]] = {
        "bacterial": _empty_counts(),
        "viral": _empty_counts(),
    }
    totals = _empty_counts()

    with closing(_open_conn(db_path)) as conn:
        _create_tables_on_conn(conn)
        device_id = _get_or_create_device_id(conn)

        state_rows = conn.execute(
            "SELECT state_key, state_value FROM cloud_sync_state"
        ).fetchall()
        states = {str(r["state_key"]): str(r["state_value"]) for r in state_rows}

        # 1. 待推送 / 冲突 / 失败：按去重业务实体 (table_name, entity_id) 统计，同一记录多次修改不重复累加
        active_queue_rows = conn.execute(
            """
            SELECT db_target, status, COUNT(*) AS cnt
            FROM (
                SELECT DISTINCT db_target, status, table_name, entity_id
                FROM sync_outbox
                WHERE status IN ('pending', 'conflict', 'failed')
            )
            GROUP BY db_target, status
            """
        ).fetchall()
        for r in active_queue_rows:
            t = str(r["db_target"])
            st = str(r["status"])
            cnt = int(r["cnt"] or 0)
            if t in by_target and st in _OUTBOX_STATUSES:
                by_target[t][st] += cnt
                by_target[t]["total"] += cnt
            if st in _OUTBOX_STATUSES:
                totals[st] += cnt
                totals["total"] += cnt

        # 2. 已推送：按云端在库实际去重实体统计（cloud_sync_entity_versions 中 is_deleted=0 为准，
        #    兼容尚未建立版本基线的非删除 pushed 实体），绝不大于实际在库数据条目数
        pushed_entity_rows = conn.execute(
            """
            SELECT db_target, COUNT(*) AS cnt
            FROM (
                SELECT db_target, table_name, entity_id
                FROM cloud_sync_entity_versions
                WHERE is_deleted = 0
                UNION
                SELECT o.db_target, o.table_name, o.entity_id
                FROM sync_outbox o
                WHERE o.status = 'pushed'
                  AND o.operation != 'delete'
                  AND NOT EXISTS (
                      SELECT 1
                      FROM cloud_sync_entity_versions v
                      WHERE v.db_target = o.db_target
                        AND v.table_name = o.table_name
                        AND v.entity_id = o.entity_id
                  )
                  AND NOT EXISTS (
                      SELECT 1
                      FROM sync_outbox o2
                      WHERE o2.db_target = o.db_target
                        AND o2.table_name = o.table_name
                        AND o2.entity_id = o.entity_id
                        AND o2.status = 'pushed'
                        AND o2.operation = 'delete'
                        AND (
                            o2.updated_at > o.updated_at
                            OR (o2.updated_at = o.updated_at AND o2.rowid > o.rowid)
                        )
                  )
            )
            GROUP BY db_target
            """
        ).fetchall()
        for r in pushed_entity_rows:
            t = str(r["db_target"])
            cnt = int(r["cnt"] or 0)
            if t in by_target:
                by_target[t]["pushed"] += cnt
                by_target[t]["total"] += cnt
            totals["pushed"] += cnt
            totals["total"] += cnt

        open_row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM cloud_sync_conflicts WHERE status = 'open'"
        ).fetchone()
        open_conflict_count = int(open_row["cnt"] or 0) if open_row else 0
        conn.commit()

    sync_enabled = states.get("sync_enabled", "0").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    last_push_summaries: Dict[str, Optional[Dict[str, Any]]] = {}
    for target in ("bacterial", "viral"):
        raw_summary = states.get(f"last_push_summary_json:{target}")
        last_push_summaries[target] = _decode_json_dict(raw_summary)

    conflicts = list_conflicts(status="open", limit=conflict_limit, db_path=db_path)

    return {
        "success": True,
        "ok": True,
        "sync_enabled": sync_enabled,
        "device_id": device_id,
        "outbox_counts": totals,
        "by_target": by_target,
        "open_conflict_count": open_conflict_count,
        "conflicts": conflicts,
        "last_push_summaries": last_push_summaries,
    }


def _load_latest_active_hashes(
    conn: sqlite3.Connection,
    db_target: str,
) -> Dict[Tuple[str, str], str]:
    latest: Dict[Tuple[str, str], str] = {}
    ver_rows = conn.execute(
        """
        SELECT table_name, entity_id, payload_hash
        FROM cloud_sync_entity_versions
        WHERE db_target = ? AND is_deleted = 0 AND payload_hash <> ''
        """,
        (db_target,),
    ).fetchall()
    for row in ver_rows:
        key = (str(row["table_name"]), str(row["entity_id"]))
        latest[key] = str(row["payload_hash"] or "")

    rows = conn.execute(
        """
        SELECT table_name, entity_id, payload_hash, status
        FROM sync_outbox
        WHERE db_target = ? AND status IN ('pending', 'pushed')
        ORDER BY created_at ASC, rowid ASC
        """,
        (db_target,),
    ).fetchall()
    for row in rows:
        key = (str(row["table_name"]), str(row["entity_id"]))
        latest[key] = str(row["payload_hash"] or "")
    return latest


def _load_entity_versions_map(
    conn: sqlite3.Connection,
    db_target: str,
) -> Dict[Tuple[str, str], int]:
    rows = conn.execute(
        """
        SELECT table_name, entity_id, remote_sync_version
        FROM cloud_sync_entity_versions
        WHERE db_target = ? AND is_deleted = 0
        """,
        (db_target,),
    ).fetchall()
    return {
        (str(r["table_name"]), str(r["entity_id"])): int(r["remote_sync_version"] or 1)
        for r in rows
    }


def enqueue_local_snapshot(
    db_target: str,
    *,
    strain_db_path: Optional[Union[str, Path]] = None,
    sequences_db_path: Optional[Union[str, Path]] = None,
    db_path: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """扫描本地存量表并以 payload_hash 幂等去重入队到 sync_outbox。"""
    target = _validate_target(db_target)
    actual_strain_db = Path(strain_db_path) if strain_db_path is not None else DEFAULT_STRAIN_DB_PATH
    actual_seq_db = Path(sequences_db_path) if sequences_db_path is not None else DEFAULT_SEQUENCES_DB_PATH
    outbox_db = db_path if db_path is not None else actual_strain_db

    rows_by_table = extract_local_rows_for_target(
        target,
        strain_db_path=actual_strain_db,
        sequences_db_path=actual_seq_db,
    )

    scanned_count = 0
    enqueued_count = 0
    skipped_count = 0
    by_table: Dict[str, Dict[str, int]] = {}

    with closing(_open_conn(outbox_db)) as conn:
        _create_tables_on_conn(conn)
        existing_hashes = _load_latest_active_hashes(conn, target)
        entity_versions = _load_entity_versions_map(conn, target)
        now = _utc_now_iso()
        to_insert: List[Tuple[Any, ...]] = []

        for table_name, rows in rows_by_table.items():
            meta = SYNC_TABLE_REGISTRY.get((target, table_name))
            pk_col = str(meta["pk_col"]) if meta else "id"
            tbl_scanned = 0
            tbl_enqueued = 0
            tbl_skipped = 0

            for row in rows:
                entity_id = str(row.get(pk_col) or "").strip()
                if not entity_id:
                    continue
                tbl_scanned += 1
                scanned_count += 1

                payload_json, payload_hash = _compute_payload_hash("upsert", row)
                key = (table_name, entity_id)
                if existing_hashes.get(key) == payload_hash:
                    tbl_skipped += 1
                    skipped_count += 1
                    continue

                existing_hashes[key] = payload_hash
                tbl_enqueued += 1
                enqueued_count += 1
                base_ver = int(entity_versions.get(key) or row.get("sync_version") or 1)
                to_insert.append(
                    (
                        f"chg_{uuid.uuid4().hex}",
                        target,
                        table_name,
                        entity_id,
                        "upsert",
                        base_ver,
                        payload_hash,
                        payload_json,
                        "pending",
                        "",
                        "",
                        now,
                        now,
                    )
                )

            by_table[table_name] = {
                "scanned": tbl_scanned,
                "enqueued": tbl_enqueued,
                "skipped": tbl_skipped,
            }

        if to_insert:
            conn.executemany(
                """
                INSERT INTO sync_outbox (
                    change_id, db_target, table_name, entity_id, operation,
                    base_sync_version, payload_hash, payload_json, status,
                    error_code, error_message, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                to_insert,
            )
        conn.commit()

    return {
        "db_target": target,
        "scanned_count": scanned_count,
        "enqueued_count": enqueued_count,
        "skipped_count": skipped_count,
        "by_table": by_table,
    }


def _row_to_cursor_dict(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "device_id": str(row["device_id"]),
        "db_target": str(row["db_target"]),
        "table_name": str(row["table_name"]),
        "last_cursor_ts": str(row["last_cursor_ts"] or ""),
        "last_cursor_pk": str(row["last_cursor_pk"] or ""),
        "in_flight_upper_bound_ts": str(row["in_flight_upper_bound_ts"] or ""),
        "in_flight_page_ts": str(row["in_flight_page_ts"] or ""),
        "in_flight_page_pk": str(row["in_flight_page_pk"] or ""),
        "last_pulled_rows": int(row["last_pulled_rows"] or 0),
        "updated_at": str(row["updated_at"] or ""),
    }


def get_table_cursor(
    db_target: str,
    table_name: str,
    *,
    device_id: Optional[str] = None,
    db_path: Optional[Union[str, Path]] = None,
) -> Optional[Dict[str, Any]]:
    """查询指定设备、目标库与表的拉取游标及 in-flight 断点。"""
    target = _validate_target(db_target)
    with closing(_open_conn(db_path)) as conn:
        _create_tables_on_conn(conn)
        dev_id = str(device_id or "").strip() or _get_or_create_device_id(conn)
        row = conn.execute(
            """
            SELECT * FROM cloud_sync_cursors
            WHERE device_id = ? AND db_target = ? AND table_name = ?
            """,
            (dev_id, target, str(table_name)),
        ).fetchone()
        conn.commit()
        return _row_to_cursor_dict(row) if row is not None else None


def clear_table_cursors(
    db_target: str,
    *,
    device_id: Optional[str] = None,
    db_path: Optional[Union[str, Path]] = None,
) -> int:
    """清空指定目标库拉取游标（用于人工重置全量重拉）。"""
    target = _validate_target(db_target)
    with closing(_open_conn(db_path)) as conn:
        _create_tables_on_conn(conn)
        dev_id = str(device_id or "").strip() or _get_or_create_device_id(conn)
        cur = conn.execute(
            "DELETE FROM cloud_sync_cursors WHERE device_id = ? AND db_target = ?",
            (dev_id, target),
        )
        conn.commit()
        return int(cur.rowcount or 0)


def begin_table_pull_in_tx(
    conn: sqlite3.Connection,
    *,
    device_id: str,
    db_target: str,
    table_name: str,
    upper_bound_ts: str,
) -> Dict[str, Any]:
    """在本地事务内初始化或恢复指定表的 in-flight 拉取断点。"""
    _create_tables_on_conn(conn)
    target = _validate_target(db_target)
    row = conn.execute(
        """
        SELECT * FROM cloud_sync_cursors
        WHERE device_id = ? AND db_target = ? AND table_name = ?
        """,
        (device_id, target, str(table_name)),
    ).fetchone()
    now = _utc_now_iso()

    if row is not None:
        cur_dict = _row_to_cursor_dict(row)
        if cur_dict["in_flight_upper_bound_ts"]:
            return cur_dict
        conn.execute(
            """
            UPDATE cloud_sync_cursors
            SET in_flight_upper_bound_ts = ?,
                in_flight_page_ts = '',
                in_flight_page_pk = '',
                updated_at = ?
            WHERE device_id = ? AND db_target = ? AND table_name = ?
            """,
            (upper_bound_ts, now, device_id, target, str(table_name)),
        )
        cur_dict["in_flight_upper_bound_ts"] = upper_bound_ts
        cur_dict["in_flight_page_ts"] = ""
        cur_dict["in_flight_page_pk"] = ""
        cur_dict["updated_at"] = now
        return cur_dict

    conn.execute(
        """
        INSERT INTO cloud_sync_cursors (
            device_id, db_target, table_name,
            last_cursor_ts, last_cursor_pk,
            in_flight_upper_bound_ts, in_flight_page_ts, in_flight_page_pk,
            last_pulled_rows, updated_at
        )
        VALUES (?, ?, ?, '', '', ?, '', '', 0, ?)
        """,
        (device_id, target, str(table_name), upper_bound_ts, now),
    )
    return {
        "device_id": device_id,
        "db_target": target,
        "table_name": str(table_name),
        "last_cursor_ts": "",
        "last_cursor_pk": "",
        "in_flight_upper_bound_ts": upper_bound_ts,
        "in_flight_page_ts": "",
        "in_flight_page_pk": "",
        "last_pulled_rows": 0,
        "updated_at": now,
    }


def save_pull_checkpoint_in_tx(
    conn: sqlite3.Connection,
    *,
    device_id: str,
    db_target: str,
    table_name: str,
    upper_bound_ts: str,
    page_last_ts: str,
    page_last_pk: str,
    page_rows: int = 0,
) -> None:
    """单页落盘后同事务推进 in-flight 分页断点（不提前改动正式游标）。"""
    _create_tables_on_conn(conn)
    target = _validate_target(db_target)
    now = _utc_now_iso()
    conn.execute(
        """
        INSERT INTO cloud_sync_cursors (
            device_id, db_target, table_name,
            last_cursor_ts, last_cursor_pk,
            in_flight_upper_bound_ts, in_flight_page_ts, in_flight_page_pk,
            last_pulled_rows, updated_at
        )
        VALUES (?, ?, ?, '', '', ?, ?, ?, ?, ?)
        ON CONFLICT(device_id, db_target, table_name) DO UPDATE SET
            in_flight_upper_bound_ts = excluded.in_flight_upper_bound_ts,
            in_flight_page_ts = excluded.in_flight_page_ts,
            in_flight_page_pk = excluded.in_flight_page_pk,
            last_pulled_rows = cloud_sync_cursors.last_pulled_rows + excluded.last_pulled_rows,
            updated_at = excluded.updated_at
        """,
        (device_id, target, str(table_name), upper_bound_ts, page_last_ts, page_last_pk, int(page_rows), now),
    )


def commit_table_cursor_in_tx(
    conn: sqlite3.Connection,
    *,
    device_id: str,
    db_target: str,
    table_name: str,
    final_cursor_ts: str,
    final_cursor_pk: str,
    pulled_rows: int,
) -> None:
    """整表全部分页拉取完结后，推进正式游标并清空 in-flight 断点。"""
    _create_tables_on_conn(conn)
    target = _validate_target(db_target)
    now = _utc_now_iso()
    conn.execute(
        """
        INSERT INTO cloud_sync_cursors (
            device_id, db_target, table_name,
            last_cursor_ts, last_cursor_pk,
            in_flight_upper_bound_ts, in_flight_page_ts, in_flight_page_pk,
            last_pulled_rows, updated_at
        )
        VALUES (?, ?, ?, ?, ?, '', '', '', ?, ?)
        ON CONFLICT(device_id, db_target, table_name) DO UPDATE SET
            last_cursor_ts = excluded.last_cursor_ts,
            last_cursor_pk = excluded.last_cursor_pk,
            in_flight_upper_bound_ts = '',
            in_flight_page_ts = '',
            in_flight_page_pk = '',
            last_pulled_rows = excluded.last_pulled_rows,
            updated_at = excluded.updated_at
        """,
        (device_id, target, str(table_name), final_cursor_ts, final_cursor_pk, int(pulled_rows), now),
    )


def upsert_entity_versions_in_tx(
    conn: sqlite3.Connection,
    *,
    db_target: str,
    table_name: str,
    entries: Sequence[Dict[str, Any]],
) -> None:
    """在本地事务内写入或刷新云端实体 sync_version 与删除标记基线。"""
    if not entries:
        return
    _create_tables_on_conn(conn)
    target = _validate_target(db_target)
    now = _utc_now_iso()
    rows = [
        (
            target,
            str(table_name),
            str(item["entity_id"]),
            int(item.get("remote_sync_version") or 1),
            str(item.get("remote_updated_at") or ""),
            str(item.get("payload_hash") or ""),
            1 if item.get("is_deleted") else 0,
            now,
        )
        for item in entries
        if str(item.get("entity_id") or "").strip()
    ]
    if not rows:
        return
    conn.executemany(
        """
        INSERT INTO cloud_sync_entity_versions (
            db_target, table_name, entity_id,
            remote_sync_version, remote_updated_at, payload_hash, is_deleted, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(db_target, table_name, entity_id) DO UPDATE SET
            remote_sync_version = excluded.remote_sync_version,
            remote_updated_at = excluded.remote_updated_at,
            payload_hash = CASE
                WHEN excluded.payload_hash <> '' THEN excluded.payload_hash
                ELSE cloud_sync_entity_versions.payload_hash
            END,
            is_deleted = excluded.is_deleted,
            updated_at = excluded.updated_at
        """,
        rows,
    )


def upsert_entity_versions_batch(
    db_target: str,
    table_name: str,
    entries: Sequence[Dict[str, Any]],
    *,
    db_path: Optional[Union[str, Path]] = None,
) -> int:
    """在独立本地事务中批量刷新推送成功后的云端实体 sync_version 基线。"""
    if not entries:
        return 0
    target = _validate_target(db_target)
    with closing(_open_conn(db_path)) as conn:
        upsert_entity_versions_in_tx(
            conn,
            db_target=target,
            table_name=table_name,
            entries=entries,
        )
        conn.commit()
    return len(entries)


def update_entity_hashes_in_tx(
    conn: sqlite3.Connection,
    *,
    db_target: str,
    entries: Sequence[Tuple[str, str, str]],
) -> int:
    """按 (table_name, entity_id, payload_hash) 更新云端实体本地镜像哈希以防止 0 乒乓。"""
    if not entries:
        return 0
    _create_tables_on_conn(conn)
    target = _validate_target(db_target)
    now = _utc_now_iso()
    params = [
        (str(phash), now, target, str(tbl), str(eid))
        for tbl, eid, phash in entries
        if tbl and eid and phash
    ]
    if not params:
        return 0
    conn.executemany(
        """
        UPDATE cloud_sync_entity_versions
        SET payload_hash = ?, updated_at = ?
        WHERE db_target = ? AND table_name = ? AND entity_id = ?
        """,
        params,
    )
    return len(params)


def list_pull_cursors(
    *,
    db_target: Optional[str] = None,
    device_id: Optional[str] = None,
    db_path: Optional[Union[str, Path]] = None,
) -> List[Dict[str, Any]]:
    """列出本地保存的云端拉取游标。"""
    with closing(_open_conn(db_path)) as conn:
        _create_tables_on_conn(conn)
        dev_id = str(device_id or "").strip() or _get_or_create_device_id(conn)
        if db_target is not None:
            target = _validate_target(db_target)
            rows = conn.execute(
                """
                SELECT * FROM cloud_sync_cursors
                WHERE device_id = ? AND db_target = ?
                ORDER BY table_name ASC
                """,
                (dev_id, target),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM cloud_sync_cursors
                WHERE device_id = ?
                ORDER BY db_target ASC, table_name ASC
                """,
                (dev_id,),
            ).fetchall()
        conn.commit()
    return [_row_to_cursor_dict(r) for r in rows]


def save_last_pull_summary(
    db_target: str,
    summary: Dict[str, Any],
    *,
    db_path: Optional[Union[str, Path]] = None,
) -> None:
    """保存最近一次云->本地拉取摘要到 cloud_sync_state。"""
    target = _validate_target(db_target)
    now = _utc_now_iso()
    state_key = f"last_pull_summary_json:{target}"
    state_val = json.dumps(summary, ensure_ascii=False)
    with closing(_open_conn(db_path)) as conn:
        _create_tables_on_conn(conn)
        conn.execute(
            """
            INSERT OR REPLACE INTO cloud_sync_state (state_key, state_value, updated_at)
            VALUES (?, ?, ?)
            """,
            (state_key, state_val, now),
        )
        conn.commit()


def get_pull_status(*, db_path: Optional[Union[str, Path]] = None) -> Dict[str, Any]:
    """查询当前设备拉取游标与双库最近一次拉取摘要。"""
    with closing(_open_conn(db_path)) as conn:
        _create_tables_on_conn(conn)
        device_id = _get_or_create_device_id(conn)
        cursor_rows = conn.execute(
            """
            SELECT * FROM cloud_sync_cursors
            WHERE device_id = ?
            ORDER BY db_target ASC, table_name ASC
            """,
            (device_id,),
        ).fetchall()
        state_rows = conn.execute(
            "SELECT state_key, state_value FROM cloud_sync_state WHERE state_key LIKE 'last_pull_summary_json:%'"
        ).fetchall()
        conn.commit()

    states = {str(r["state_key"]): str(r["state_value"]) for r in state_rows}
    last_pull_summaries: Dict[str, Optional[Dict[str, Any]]] = {
        target: _decode_json_dict(states.get(f"last_pull_summary_json:{target}"))
        for target in ("bacterial", "viral")
    }
    return {
        "success": True,
        "ok": True,
        "device_id": device_id,
        "cursors": [_row_to_cursor_dict(r) for r in cursor_rows],
        "last_pull_summaries": last_pull_summaries,
    }


_DEFAULT_AUTO_SYNC_POLICY: Dict[str, Any] = {
    "auto_sync_enabled": False,
    "push_debounce_sec": 3.0,
    "pull_min_interval_sec": 60,
    "pull_max_interval_sec": 300,
    "target_mode": "shadow",
    "daily_reconcile_enabled": False,
}


def _read_state_value(
    key: str,
    *,
    db_path: Optional[Union[str, Path]] = None,
) -> Optional[str]:
    with closing(_open_conn(db_path)) as conn:
        _create_tables_on_conn(conn)
        row = conn.execute(
            "SELECT state_value FROM cloud_sync_state WHERE state_key = ?",
            (key,),
        ).fetchone()
        conn.commit()
        return str(row["state_value"]) if row is not None else None


def _write_state_value(
    key: str,
    value: str,
    *,
    db_path: Optional[Union[str, Path]] = None,
) -> None:
    now = _utc_now_iso()
    with closing(_open_conn(db_path)) as conn:
        _create_tables_on_conn(conn)
        conn.execute(
            """
            INSERT OR REPLACE INTO cloud_sync_state (state_key, state_value, updated_at)
            VALUES (?, ?, ?)
            """,
            (key, value, now),
        )
        conn.commit()


def get_operator_name(db_path: Optional[Union[str, Path]] = None) -> str:
    """读取当前工作站配置的操作员名称（用于写入 cloud.updated_by 审计追踪）。"""
    val = _read_state_value("operator_name", db_path=db_path)
    return str(val or "").strip()


def set_operator_name(
    name: str,
    db_path: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """持久化保存当前工作站操作员名称。"""
    cleaned = str(name or "").strip()[:120]
    _write_state_value("operator_name", cleaned, db_path=db_path)
    return {"success": True, "ok": True, "operator_name": cleaned}


def get_read_only_mode(db_path: Optional[Union[str, Path]] = None) -> bool:
    """读取一键只读模式开关状态（默认 False；开启后禁止执行任何云端写入推送）。"""
    val = _read_state_value("read_only_mode", db_path=db_path)
    return str(val or "0").strip().lower() in ("1", "true", "yes", "on")


def set_read_only_mode(
    enabled: bool,
    db_path: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """设置云端同步只读保护模式开关。"""
    flag = bool(enabled)
    _write_state_value("read_only_mode", "1" if flag else "0", db_path=db_path)
    return {"success": True, "ok": True, "read_only_mode": flag}


def _normalize_auto_sync_policy(raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    merged = dict(_DEFAULT_AUTO_SYNC_POLICY)
    if isinstance(raw, dict):
        if "auto_sync_enabled" in raw:
            merged["auto_sync_enabled"] = bool(raw["auto_sync_enabled"])
        if "push_debounce_sec" in raw:
            try:
                merged["push_debounce_sec"] = max(0.2, min(60.0, float(raw["push_debounce_sec"])))
            except (TypeError, ValueError):
                pass
        if "pull_min_interval_sec" in raw:
            try:
                merged["pull_min_interval_sec"] = max(5, min(3600, int(raw["pull_min_interval_sec"])))
            except (TypeError, ValueError):
                pass
        if "pull_max_interval_sec" in raw:
            try:
                merged["pull_max_interval_sec"] = max(10, min(86400, int(raw["pull_max_interval_sec"])))
            except (TypeError, ValueError):
                pass
        if merged["pull_max_interval_sec"] < merged["pull_min_interval_sec"]:
            merged["pull_max_interval_sec"] = merged["pull_min_interval_sec"]
        if "target_mode" in raw:
            mode = str(raw["target_mode"] or "shadow").strip().lower()
            if mode in ("shadow", "production"):
                merged["target_mode"] = mode
        if "daily_reconcile_enabled" in raw:
            merged["daily_reconcile_enabled"] = bool(raw["daily_reconcile_enabled"])
    return merged


def get_auto_sync_policy(db_path: Optional[Union[str, Path]] = None) -> Dict[str, Any]:
    """读取自动同步与防抖退避策略配置（含规范化默认值）。"""
    raw_json = _read_state_value("auto_sync_policy_json", db_path=db_path)
    decoded = _decode_json_dict(raw_json)
    return _normalize_auto_sync_policy(decoded)


def set_auto_sync_policy(
    policy: Dict[str, Any],
    db_path: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """校验并保存自动同步与退避策略配置。"""
    current = get_auto_sync_policy(db_path=db_path)
    if isinstance(policy, dict):
        current.update(policy)
    normalized = _normalize_auto_sync_policy(current)
    _write_state_value(
        "auto_sync_policy_json",
        json.dumps(normalized, ensure_ascii=False),
        db_path=db_path,
    )
    return {"success": True, "ok": True, "policy": normalized}


def get_conflict_by_id(
    conflict_id: str,
    db_path: Optional[Union[str, Path]] = None,
) -> Optional[Dict[str, Any]]:
    """按 conflict_id 查询单条冲突详情。"""
    cid = str(conflict_id or "").strip()
    if not cid:
        return None
    with closing(_open_conn(db_path)) as conn:
        _create_tables_on_conn(conn)
        row = conn.execute(
            "SELECT * FROM cloud_sync_conflicts WHERE conflict_id = ?",
            (cid,),
        ).fetchone()
        conn.commit()
    if row is None:
        return None
    return {
        "conflict_id": row["conflict_id"],
        "db_target": row["db_target"],
        "table_name": row["table_name"],
        "entity_id": row["entity_id"],
        "conflict_type": row["conflict_type"],
        "message": row["message"],
        "local_sync_version": row["local_sync_version"],
        "remote_sync_version": row["remote_sync_version"],
        "local_summary_json": row["local_summary_json"],
        "remote_summary_json": row["remote_summary_json"],
        "local_summary": _decode_json_dict(row["local_summary_json"]),
        "remote_summary": _decode_json_dict(row["remote_summary_json"]),
        "status": row["status"],
        "created_at": row["created_at"],
        "resolved_at": row["resolved_at"],
    }


def mark_conflict_resolved(
    conflict_id: str,
    *,
    status: str = "resolved",
    resolution_note: str = "",
    db_path: Optional[Union[str, Path]] = None,
) -> bool:
    """将指定冲突台账条目更新为 resolved 或 dismissed，并记录解决时间戳。"""
    norm_status = str(status or "resolved").strip().lower()
    if norm_status not in ("resolved", "dismissed"):
        raise ValueError(f"非法的冲突处置状态: {status}")
    cid = str(conflict_id or "").strip()
    if not cid:
        return False
    now = _utc_now_iso()
    note = str(resolution_note or "").strip()
    with closing(_open_conn(db_path)) as conn:
        _create_tables_on_conn(conn)
        if note:
            cur = conn.execute(
                """
                UPDATE cloud_sync_conflicts
                SET status = ?,
                    resolved_at = ?,
                    message = message || ' [处置: ' || ? || ']'
                WHERE conflict_id = ?
                """,
                (norm_status, now, note, cid),
            )
        else:
            cur = conn.execute(
                """
                UPDATE cloud_sync_conflicts
                SET status = ?, resolved_at = ?
                WHERE conflict_id = ?
                """,
                (norm_status, now, cid),
            )
        conn.commit()
        return int(cur.rowcount or 0) > 0


def clear_entity_outbox_conflicts(
    db_target: str,
    table_name: str,
    entity_id: str,
    *,
    new_status: str = "pushed",
    db_path: Optional[Union[str, Path]] = None,
) -> int:
    """将指定实体的 conflict 状态 outbox 条目批量更新为目标状态（默认 pushed）。"""
    target = _validate_target(db_target)
    norm_status = str(new_status or "pushed").strip().lower()
    if norm_status not in _OUTBOX_STATUSES:
        raise ValueError(f"非法的 outbox 目标状态: {new_status}")
    now = _utc_now_iso()
    with closing(_open_conn(db_path)) as conn:
        _create_tables_on_conn(conn)
        cur = conn.execute(
            """
            UPDATE sync_outbox
            SET status = ?, error_code = '', error_message = '', updated_at = ?
            WHERE db_target = ? AND table_name = ? AND entity_id = ? AND status = 'conflict'
            """,
            (norm_status, now, target, str(table_name), str(entity_id)),
        )
        conn.commit()
        return int(cur.rowcount or 0)


def save_last_reconcile_summary(
    db_target: str,
    summary: Dict[str, Any],
    *,
    db_path: Optional[Union[str, Path]] = None,
) -> None:
    """保存最近一次全量哈希对账摘要到 cloud_sync_state。"""
    target = _validate_target(db_target)
    _write_state_value(
        f"last_reconcile_summary_json:{target}",
        json.dumps(summary, ensure_ascii=False),
        db_path=db_path,
    )


def get_reconcile_status(db_path: Optional[Union[str, Path]] = None) -> Dict[str, Any]:
    """查询双库最近一次哈希对账摘要与策略配置。"""
    with closing(_open_conn(db_path)) as conn:
        _create_tables_on_conn(conn)
        state_rows = conn.execute(
            "SELECT state_key, state_value FROM cloud_sync_state"
        ).fetchall()
        conn.commit()
    states = {str(r["state_key"]): str(r["state_value"]) for r in state_rows}
    summaries: Dict[str, Optional[Dict[str, Any]]] = {
        target: _decode_json_dict(states.get(f"last_reconcile_summary_json:{target}"))
        for target in ("bacterial", "viral")
    }
    policy = _normalize_auto_sync_policy(_decode_json_dict(states.get("auto_sync_policy_json")))
    return {
        "success": True,
        "ok": True,
        "read_only_mode": str(states.get("read_only_mode", "0")).strip().lower()
        in ("1", "true", "yes", "on"),
        "operator_name": str(states.get("operator_name") or "").strip(),
        "policy": policy,
        "last_reconcile_summaries": summaries,
    }


def get_entity_remote_version(
    conn: sqlite3.Connection,
    db_target: str,
    table_name: str,
    entity_id: str,
) -> int:
    """在同一连接内查询实体当前记录的云端 sync_version 基线（不存在时返回 1）。"""
    _create_tables_on_conn(conn)
    target = _validate_target(db_target)
    row = conn.execute(
        """
        SELECT remote_sync_version
        FROM cloud_sync_entity_versions
        WHERE db_target = ? AND table_name = ? AND entity_id = ?
        """,
        (target, str(table_name), str(entity_id)),
    ).fetchone()
    if row is None:
        return 1
    return max(1, int(row[0] or 1))


def load_hash_watermarks(
    db_target: str,
    *,
    db_path: Optional[Union[str, Path]] = None,
) -> Dict[str, Dict[str, Any]]:
    """读取指定目标库各表上次哈希核验通过的水位与指纹快照。"""
    target = _validate_target(db_target)
    state_key = f"hash_verified_watermarks_json:{target}"
    with closing(_open_conn(db_path)) as conn:
        _create_tables_on_conn(conn)
        row = conn.execute(
            "SELECT state_value FROM cloud_sync_state WHERE state_key = ?",
            (state_key,),
        ).fetchone()
    if row is None or not row[0]:
        return {}
    parsed = _decode_json_dict(row[0])
    if not isinstance(parsed, dict):
        return {}
    return {str(k): dict(v) for k, v in parsed.items() if isinstance(v, dict)}


def save_hash_watermarks(
    db_target: str,
    watermarks: Dict[str, Dict[str, Any]],
    *,
    db_path: Optional[Union[str, Path]] = None,
) -> None:
    """持久化指定目标库各表已核验一致的索引水位与指纹快照。"""
    target = _validate_target(db_target)
    state_key = f"hash_verified_watermarks_json:{target}"
    now = _utc_now_iso()
    with closing(_open_conn(db_path)) as conn:
        _create_tables_on_conn(conn)
        conn.execute(
            """
            INSERT OR REPLACE INTO cloud_sync_state (state_key, state_value, updated_at)
            VALUES (?, ?, ?)
            """,
            (state_key, json.dumps(watermarks, ensure_ascii=False), now),
        )
        conn.commit()
